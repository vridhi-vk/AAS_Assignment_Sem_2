"""Run Member 2's ingestion pipeline with the real Member 3 gate, assembled via the secured composition root."""
from pathlib import Path
import json

from src.data_governance.composition import build_secured_application


def main():
    root = Path(__file__).resolve().parents[2]
    app = build_secured_application(root)
    summary = app.run(dataset_version="v2.0.0")
    print(json.dumps(summary, indent=2))
    print("\nMember 3 gate decisions:")
    audit_path = root / "logs" / "member3_quality_gate.jsonl"
    events = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
    for event in events:
        if event["ingestion_run_id"] == summary["run_id"]:
            print(
                f"{event['source_id']} | {event['record_id']} | "
                f"{event['employee_id']} | {event['status']} | {event['violations']}"
            )


if __name__ == "__main__":
    main()
