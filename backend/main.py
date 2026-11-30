from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from threading import Lock
from uuid import uuid4

app = FastAPI(title="KriyaVaani", version="0.1.0")
lock = Lock()
asset = {"id": "CNC-03", "temperature_c": 85, "vibration_mm_s": 8.2, "status": "alert", "compatible_spare": "BRG-6205"}
stock = {"BRG-6205": 3}
technicians = {"Ravi": False, "Suresh": True}
orders = {}

class Order(BaseModel):
    asset_id: str
    technician: str
    spare_id: str
    confirmed: bool = False
    request_id: str

@app.get("/health")
def health():
    return {"status": "ok", "mode": "synthetic-local-demo"}

@app.get("/assets")
def assets():
    return [asset]

@app.get("/resources")
def resources():
    with lock:
        return {"stock": dict(stock), "technicians": dict(technicians)}

@app.get("/work-orders")
def work_orders():
    with lock:
        return list(orders.values())

@app.post("/work-orders")
def create_order(order: Order):
    if not order.confirmed:
        raise HTTPException(400, "Explicit confirmation required")
    with lock:
        if order.request_id in orders:
            existing = orders[order.request_id]
            if existing["request"] != order.model_dump():
                raise HTTPException(409, "Request ID conflict")
            return existing
        if order.asset_id != asset["id"] or order.spare_id != asset["compatible_spare"]:
            raise HTTPException(400, "Invalid asset or incompatible spare")
        if not technicians.get(order.technician):
            raise HTTPException(409, "Technician unavailable")
        if stock.get(order.spare_id, 0) < 1:
            raise HTTPException(409, "Spare unavailable")
        stock[order.spare_id] -= 1
        technicians[order.technician] = False
        record = {"id": "WO-" + uuid4().hex[:8], "status": "assigned", "request": order.model_dump(), "remaining_stock": stock[order.spare_id]}
        orders[order.request_id] = record
        return record
