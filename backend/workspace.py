import os
import json
import urllib.request
import urllib.error
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from functools import lru_cache
from fastapi import APIRouter, HTTPException, Header
import firebase_admin
from firebase_admin import auth
from google.cloud import firestore
from main import db, asset_status
from google.cloud.firestore_v1.base_query import FieldFilter
from typing import Literal

router = APIRouter()
POCS = {"maintenance":"Maintenance shift lead", "quality":"Quality lead", "safety":"EHS duty officer", "production":"Production supervisor", "inventory":"Stores lead"}

def resolver_uids(category):
    return [x.strip() for x in os.getenv("KRIYAVAANI_RESOLVER_"+category.upper()+"_UIDS","").split(",") if x.strip()]

@lru_cache
def firebase_app():
    return firebase_admin.initialize_app(options={"projectId":os.getenv("GOOGLE_CLOUD_PROJECT","kriyavaani-ai")})

def identity(token):
    if not token:
        raise HTTPException(401,"Login required")
    try:
        claims=auth.verify_id_token(token, app=firebase_app())
    except Exception:
        raise HTTPException(401,"Invalid or expired login")
    uid=claims["uid"]
    operators=set(os.getenv("KRIYAVAANI_OPERATOR_UIDS","").split(","))
    supervisors=set(os.getenv("KRIYAVAANI_SUPERVISOR_UIDS","").split(","))
    resolver_category=next((category for category in POCS if uid in resolver_uids(category)),None)
    role="supervisor" if uid in supervisors else "resolver" if resolver_category else "operator" if uid in operators else None
    if not role:
        raise HTTPException(403,"Account not provisioned")
    return {"uid":uid,"role":role,"category":resolver_category if role=="resolver" else None}

@router.get("/config")
def config():
    return {"apiKey":os.getenv("FIREBASE_WEB_API_KEY","")}

class LoginRequest(BaseModel):
    email: str = Field(min_length=3,max_length=254)
    password: str = Field(min_length=1,max_length=1024)

@router.post("/login")
def login(body: LoginRequest):
    key=os.getenv("FIREBASE_WEB_API_KEY","")
    if not key:
        raise HTTPException(503,"Firebase configuration missing")
    request=urllib.request.Request(
        "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key="+key,
        data=json.dumps({"email":body.email,"password":body.password,"returnSecureToken":True}).encode(),
        headers={"Content-Type":"application/json"},method="POST")
    try:
        with urllib.request.urlopen(request,timeout=15) as response:
            result=json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code==429:
            raise HTTPException(429,"Too many login attempts. Try again later.")
        if exc.code==400:
            raise HTTPException(401,"Invalid email or password, or account disabled")
        raise HTTPException(502,"Firebase authentication rejected the request")
    except (OSError,ValueError):
        raise HTTPException(502,"Firebase authentication unavailable")
    token=result.get("idToken","")
    user=identity(token)
    return JSONResponse({"idToken":token,"user":user},headers={"Cache-Control":"no-store"})

def bearer(value):
    return identity(value.removeprefix("Bearer ") if value.startswith("Bearer ") else "")

@router.get("/me")
def me(authorization: str=Header(default="")):
    return bearer(authorization)

@router.get("/decisions")
def decisions(authorization: str=Header(default="")):
    user=bearer(authorization)
    query=db().collection("decisions")
    if user["role"]=="operator":
        query=query.where(filter=FieldFilter("reported_by","==",user["uid"]))
    elif user["role"]=="resolver":
        query=query.where(filter=FieldFilter("category","==",user["category"]))
    rows=[]
    for doc in query.limit(100).stream():
        row=doc.to_dict()
        rows.append({k:row.get(k) for k in ("asset_id","category","summary","poc","status","created_at","updated_at","resolution_note","assigned_uid")} | {"id":doc.id})
    return rows

class DecisionUpdate(BaseModel):
    status: Literal["acknowledged","in_progress","resolved","closed"]
    note: str = Field(default="",max_length=1000)

@router.patch("/decisions/{decision_id}")
def update_decision(decision_id: str, body: DecisionUpdate, authorization: str=Header(default="")):
    user=bearer(authorization)
    if user["role"]=="operator":
        raise HTTPException(403,"Read-only incident tracking")
    client=db()
    ref=client.collection("decisions").document(decision_id)
    audit=client.collection("decision_audit").document()
    transitions={"open":"acknowledged","acknowledged":"in_progress","in_progress":"resolved","resolved":"closed"}
    @firestore.transactional
    def apply(tx):
        snap=ref.get(transaction=tx)
        if not snap.exists:
            raise HTTPException(404,"Incident not found")
        row=snap.to_dict()
        if user["role"]=="resolver" and row.get("category")!=user["category"]:
            raise HTTPException(403,"Not assigned to your team")
        if body.status=="closed" and user["role"]!="supervisor":
            raise HTTPException(403,"Only supervisors can close incidents")
        if transitions.get(row.get("status"))!=body.status:
            raise HTTPException(409,"Invalid status transition")
        if body.status=="resolved" and not body.note.strip():
            raise HTTPException(400,"Resolution note required")
        changes={"status":body.status,"updated_at":firestore.SERVER_TIMESTAMP}
        if body.status=="acknowledged" and user["role"]=="resolver":
            changes["assigned_uid"]=user["uid"]
        if body.status=="resolved":
            changes["resolution_note"]=body.note.strip()
        tx.update(ref,changes)
        tx.create(audit,{"decision_id":decision_id,"actor_uid":user["uid"],"from_status":row.get("status"),"to_status":body.status,"note":body.note.strip(),"created_at":firestore.SERVER_TIMESTAMP})
        return {"id":decision_id,"status":body.status}
    return apply(client.transaction())

def draft_escalation(asset_id,category,summary):
    asset=asset_status(asset_id)
    if category not in POCS or not isinstance(summary,str) or not summary.strip() or len(summary)>1000:
        raise ValueError("Invalid escalation")
    return {"asset_id":asset["id"],"category":category,"summary":summary.strip(),"poc":POCS[category],"status":"open","synthetic":True}

def save_escalation(key,draft,user):
    record=dict(draft,reported_by=user["uid"],created_at=firestore.SERVER_TIMESTAMP)
    db().collection("decisions").document(key).create(record)
    return dict(draft,id=key)


# Same-origin POST alternatives for development proxies that intercept
# Authorization headers. Tokens are never included in URLs or logs.
class BoardRequest(BaseModel):
    token: str = Field(min_length=1,max_length=8192)

class BoardUpdate(DecisionUpdate):
    token: str = Field(min_length=1,max_length=8192)

@router.post("/decisions/query")
def board_query(body: BoardRequest):
    try:
        return decisions("Bearer "+body.token)
    except HTTPException:
        raise
    except Exception:
        import logging
        logging.exception("Decision board query failed")
        raise HTTPException(503,"Incident database unavailable; check server logs")

@router.post("/decisions/{decision_id}/update")
def board_update(decision_id: str, body: BoardUpdate):
    try:
        return update_decision(decision_id, DecisionUpdate(status=body.status,note=body.note), "Bearer "+body.token)
    except HTTPException:
        raise
    except Exception:
        import logging
        logging.exception("Decision update failed")
        raise HTTPException(503,"Incident update unavailable; check server logs")
