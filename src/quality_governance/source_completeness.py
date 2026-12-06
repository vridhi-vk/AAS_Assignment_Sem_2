"""Source-feed completeness reporting using an explicit expectation manifest."""
def assess_source_completeness(expected_sources, registered_sources, received_counts, failed_sources=()):
    registered, failed = set(registered_sources), set(failed_sources)
    report = {}
    for source_id, expectation in expected_sources.items():
        count = int(received_counts.get(source_id, 0))
        required = bool(expectation.get("required", False))
        if source_id not in registered:
            status = "NOT_REGISTERED"
        elif source_id in failed:
            status = "INGESTION_FAILED"
        elif count == 0:
            status = "EMPTY"
        else:
            status = "PRESENT"
        report[source_id] = {
            "source_id": source_id, "status": status, "required": required,
            "cadence": expectation.get("cadence", "UNSPECIFIED"),
            "received_records": count, "action_required": required and status != "PRESENT",
        }
    return report
