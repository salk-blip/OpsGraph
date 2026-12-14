from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class SSEEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event: Literal["node_start", "snapshot_ready", "hypotheses_updated", "tool_call",
                   "evidence_added", "interrupt_required", "rca_completed", "error",
                   "memory_recalled", "post_fix_verified", "trace_summary",
                   "topology_analyzed", "agent_delegated", "patch_proposed"]
    thread_id: str
    step: int = Field(ge=0)
    ts: AwareDatetime
    payload: dict[str, Any]
