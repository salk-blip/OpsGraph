from langgraph.graph import END

from app.schemas.state import AIOpsState


def next_check(state: AIOpsState) -> str:
    return {"continue": "executor", "replan": "planner"}.get(state["critic_verdict"], "rca_report")


def after_report(state: AIOpsState) -> str:
    return "remediation_approval" if state["rca_report"].remediation else END


def after_approval(state: AIOpsState) -> str:
    return "post_fix_verify" if (state["approval_decision"] or {}).get("approved") is True else END


def after_verification(state: AIOpsState) -> str:
    if state["post_fix_verification"].status == "recovered":
        return "memory_commit"
    return "planner" if state["critic_verdict"] == "replan" else END
