import os
import re
from functools import lru_cache
from time import perf_counter
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from google.cloud import firestore

app = FastAPI(title="KriyaVaani", version="0.2.0")

@lru_cache
def db():
    return firestore.Client(project=os.environ.get("GOOGLE_CLOUD_PROJECT", "kriyavaani-ai"))

class Order(BaseModel):
    asset_id: str = Field(pattern=r"^[A-Z]+-[0-9]{2}$")
    technician: str = Field(pattern=r"^[A-Za-z]{1,40}$")
    spare_id: str = Field(pattern=r"^[A-Z0-9-]{1,40}$")
    confirmed: bool = False
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,80}$")

def records(collection):
    return [dict(doc.to_dict(), id=doc.id) for doc in db().collection(collection).stream()]

@app.get("/health")
def health():
    return {"status": "ok", "mode": "firestore-synthetic-demo"}

@app.get("/assets")
def assets():
    return records("assets")

def normalize_asset_id(value: str) -> str:
    match = re.fullmatch(r"([A-Za-z]+)[\s_-]*([0-9]{1,2})", value.strip())
    if not match:
        raise HTTPException(400, "Invalid asset ID format")
    return f"{match.group(1).upper()}-{int(match.group(2)):02d}"

@app.get("/assets/{asset_id}")
def asset_status(asset_id: str):
    asset_id = normalize_asset_id(asset_id)
    ref = db().collection("assets").document(asset_id)
    doc = ref.get()
    if not doc.exists:
        raise HTTPException(404, "Asset not found")
    return dict(doc.to_dict(), id=doc.id)

@app.get("/assets/{asset_id}/context")
def asset_context(asset_id: str):
    asset = asset_status(asset_id)
    asset_id = asset["id"]
    return {"asset": asset,
            "history": [x for x in records("maintenance_history") if x["asset_id"] == asset_id],
            "sops": [x for x in records("sop_documents") if x["asset_type"] == asset["asset_type"]],
            "technicians": [x for x in records("technicians") if asset["asset_type"] in x["qualified_asset_types"]],
            "spares": [x for x in records("spare_parts") if x["id"] in asset["compatible_spare_ids"]]}

@app.get("/resources")
def resources():
    return {"stock": records("spare_parts"), "technicians": records("technicians")}

@app.get("/work-orders")
def work_orders():
    return records("work_orders")

@app.post("/work-orders")
def create_order(order: Order):
    # Local synthetic demo only. This client-supplied flag is not an authentication
    # or independently verified voice approval mechanism. Never expose publicly.
    if not order.confirmed:
        raise HTTPException(400, "Explicit confirmation required")
    start = perf_counter()
    client = db()
    request = order.model_dump()
    request["technician"] = order.technician.upper()
    key = order.request_id
    wo = client.collection("work_orders").document(key)
    asset = client.collection("assets").document(order.asset_id)
    tech = client.collection("technicians").document(request["technician"])
    spare = client.collection("spare_parts").document(order.spare_id)
    reservation = client.collection("inventory_reservations").document(key)
    audit = client.collection("agent_action_logs").document(key)

    @firestore.transactional
    def execute(tx):
        old = wo.get(transaction=tx)
        if old.exists:
            data = old.to_dict()
            if data["request"] != request:
                raise HTTPException(409, "Request ID conflict")
            return {"id": old.id, "status": data["status"], "remaining_stock": data["remaining_stock"], "replayed": True}
        a, t, s = [ref.get(transaction=tx) for ref in (asset, tech, spare)]
        if not all(x.exists for x in (a,t,s)):
            raise HTTPException(404, "Asset, technician or spare not found")
        a, t, s = [x.to_dict() for x in (a,t,s)]
        if order.spare_id not in a["compatible_spare_ids"] or a["asset_type"] not in s["compatible_asset_types"]:
            raise HTTPException(400, "Incompatible spare")
        if a["asset_type"] not in t["qualified_asset_types"] or not t["available"]:
            raise HTTPException(409, "Technician unavailable or unqualified")
        if s["available_quantity"] < 1:
            raise HTTPException(409, "Spare unavailable")
        remaining = s["available_quantity"] - 1
        result = {"id": key, "status": "assigned", "remaining_stock": remaining}
        stamp = firestore.SERVER_TIMESTAMP
        tx.create(wo, dict(result, request=request, created_at=stamp, synthetic=True))
        tx.create(reservation, {"work_order_id": key, "spare_id": order.spare_id, "quantity": 1, "status": "reserved", "created_at": stamp, "synthetic": True})
        tx.update(spare, {"available_quantity": remaining})
        tx.update(tech, {"available": False})
        tx.create(audit, {"action": "create_order_and_reserve", "work_order_id": key, "request": request, "created_at": stamp, "synthetic": True})
        return dict(result, replayed=False)

    result = execute(client.transaction())
    return dict(result, backend_latency_ms=round((perf_counter()-start)*1000, 2))
