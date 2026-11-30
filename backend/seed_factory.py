"""Seed fictional industrial records. Existing documents are never overwritten."""
import argparse
from datetime import datetime, timezone, timedelta
from google.cloud import firestore

def build_records():
    records = {
        "plants": {"PLANT-01": {"name": "AutoMotion Industries (fictional)", "synthetic": True}},
        "production_lines": {},
        "assets": {},
        "technicians": {
            "RAVI": {"name": "Ravi", "available": False, "qualified_asset_types": ["CNC"]},
            "SURESH": {"name": "Suresh", "available": True, "qualified_asset_types": ["CNC"]},
            "MEERA": {"name": "Meera", "available": True, "qualified_asset_types": ["CNC", "PRESS"]},
        },
        "spare_parts": {"BRG-6205": {"name": "Demo bearing", "available_quantity": 3, "compatible_asset_types": ["CNC"]}},
        "maintenance_history": {"MH-CNC03-001": {"asset_id": "CNC-03", "reported_fault": "Abnormal vibration", "confirmed_cause": "Bearing wear", "resolved_at": datetime.now(timezone.utc) - timedelta(days=42), "synthetic": True}},
        "sop_documents": {"SOP-CNC-001": {"title": "Simulated vibration incident reporting", "asset_type": "CNC", "text": "Record abnormal vibration and temperature. Escalate to qualified maintenance staff and follow the plant's approved safety procedure. Do not operate or modify equipment based on this demo.", "synthetic": True}},
    }
    for index, kind in enumerate(["CNC", "PRESS", "ROBOT", "CONVEYOR", "COMPRESSOR"], 1):
        line = f"LINE-{index:02}"
        records["production_lines"][line] = {"plant_id": "PLANT-01", "name": f"Demo line {index}"}
        for n in range(1, 6):
            asset_id = f"{kind}-{n:02}"
            alert = asset_id == "CNC-03"
            records["assets"][asset_id] = {
                "plant_id": "PLANT-01", "line_id": line, "asset_type": kind,
                "status": "alert" if alert else "normal",
                "temperature_c": 85 if alert else 45 + n,
                "vibration_mm_s": 8.2 if alert else round(1.0 + n * .2, 1),
                "compatible_spare_ids": ["BRG-6205"] if kind == "CNC" else [],
                "synthetic": True,
            }
    return records

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--apply", action="store_true", help="Create missing synthetic documents")
    args = parser.parse_args()
    records = build_records()
    for collection, docs in records.items():
        print(f"{collection}: {len(docs)} planned documents")
    if not args.apply:
        print("Dry run only. Pass --apply to write.")
        return
    db = firestore.Client(project=args.project)
    batch = db.batch()
    added = 0
    for collection, docs in records.items():
        for key, data in docs.items():
            ref = db.collection(collection).document(key)
            if not ref.get().exists:
                batch.create(ref, dict(data, synthetic=True))
                added += 1
    if added:
        batch.commit()
    print(f"Created {added} new synthetic documents; existing records preserved.")

if __name__ == "__main__":
    main()
