"""Run Member 2's ingestion pipeline with the real Member 3 gate."""
from pathlib import Path
import json

from src.ingestion.pipeline import Member2IngestionPipeline
from src.quality_governance import Member3QualityGate


def main():
    root = Path(__file__).resolve().parents[1]
    gate = Member3QualityGate(root / "logs" / "member3_quality_gate.jsonl")
    pipeline = Member2IngestionPipeline(root)
    summary = pipeline.run(dataset_version="v2.0.0", validation_gate=gate)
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
