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

router = APIRouter()
POCS = {"maintenance":"Maintenance shift lead", "quality":"Quality lead", "safety":"EHS duty officer", "production":"Production supervisor", "inventory":"Stores lead"}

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
    role="supervisor" if uid in supervisors else "operator" if uid in operators else None
    if not role:
        raise HTTPException(403,"Account not provisioned")
    return {"uid":uid,"role":role}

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
    if user["role"]!="supervisor":
        raise HTTPException(403,"Supervisor access required")
    return [dict(d.to_dict(),id=d.id) for d in db().collection("decisions").limit(100).stream()]

def draft_escalation(asset_id,category,summary):
    asset=asset_status(asset_id)
    if category not in POCS or not isinstance(summary,str) or not summary.strip() or len(summary)>1000:
        raise ValueError("Invalid escalation")
    return {"asset_id":asset["id"],"category":category,"summary":summary.strip(),"poc":POCS[category],"status":"open","synthetic":True}

def save_escalation(key,draft,user):
    record=dict(draft,reported_by=user["uid"],created_at=firestore.SERVER_TIMESTAMP)
    db().collection("decisions").document(key).create(record)
    return dict(draft,id=key)
