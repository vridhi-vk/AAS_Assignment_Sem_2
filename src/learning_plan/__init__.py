from src.common.contracts import CleanBundle, FeatureRecord, Plan
from src.learning_plan.plan_generator import generate_plan, generate_rubrics
from src.scheduling.scheduler import generate_schedule


def build_draft_plan(features: FeatureRecord, clean: CleanBundle) -> Plan:
    """Plan -> rubrics -> schedule. The result is always a draft awaiting human review."""
    plan = generate_rubrics(generate_plan(features, clean), clean)
    return generate_schedule(plan, clean.availability, clean.reviewers)


__all__ = ["build_draft_plan", "generate_plan", "generate_rubrics"]
