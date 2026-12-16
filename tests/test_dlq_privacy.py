
import json

from src.data_ingestion.utils.retry_handler import DeadLetterQueue


def test_dlq_does_not_persist_raw_payload_or_pii(tmp_path):
    dlq = DeadLetterQueue(tmp_path)

    email = "employee@example.com"
    phone = "9876543210"

    raw_payload = (
        f"Employee contact details: {email}, phone: {phone}"
    )

    dlq.push(
        run_id="RUN-PRIVACY-001",
        dataset_version="v2.0.0",
        source_type="DS05",
        source_uri="data/raw_sources/feedback.json",
        error_type="PermanentIngestionError",
        error_message=f"Failed to parse employee data: {email}",
        attempts=1,
        raw_snippet=raw_payload,
    )

    persisted_content = dlq.dlq_file.read_text(encoding="utf-8")

    # Sensitive values must not appear in persisted DLQ content.
    assert email not in persisted_content
    assert phone not in persisted_content
    assert raw_payload not in persisted_content

    # Raw payload field must not be persisted.
    entry = json.loads(persisted_content.splitlines()[0])
    assert "raw_snippet" not in entry

    # Safe diagnostic metadata must remain available.
    assert entry["run_id"] == "RUN-PRIVACY-001"
    assert entry["dataset_version"] == "v2.0.0"
    assert entry["source_type"] == "DS05"
    assert entry["error_type"] == "PermanentIngestionError"
    assert entry["attempts"] == 1

    # Original exception text must not be persisted.
    assert "Ingestion failed." in entry["error_message"]


def test_dlq_read_all_returns_privacy_safe_entries(tmp_path):
    dlq = DeadLetterQueue(tmp_path)

    dlq.push(
        run_id="RUN-PRIVACY-002",
        dataset_version="v2.0.0",
        source_type="DS02",
        source_uri="data/raw_sources/interview.json",
        error_type="PermanentIngestionError",
        error_message="Sensitive employee@example.com",
        attempts=1,
        raw_snippet="Phone: 9876543210",
    )

    entries = dlq.read_all()

    assert len(entries) == 1
    assert "raw_snippet" not in entries[0]
    assert "employee@example.com" not in json.dumps(entries)
    assert "9876543210" not in json.dumps(entries)
