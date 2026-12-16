from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

router = APIRouter()
REPORT = Path(__file__).resolve().parents[3] / "chaos" / "eval_report.json"
Level = Literal["L1", "L2", "L3"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class EvalGroupResult(Contract):
    name: str
    shortName: str
    top1_accuracy: float = Field(ge=0, le=100)
    avg_input_tokens: float
    avg_steps: float
    avg_mttr_sec: float
    sandbox_repair_rate: float = Field(ge=0, le=100)
    write_interception_rate: float = Field(ge=0, le=100)


class EvalCaseRow(Contract):
    id: str
    level: Level
    title: str
    category: str
    single_llm: bool
    naive_react: bool
    opsgraph_v1: bool
    steps: int
    mttr_sec: float
    tokens: int
    note: str


class LevelResult(Contract):
    level: Level
    label: str
    total: int
    passed: int


class EvalBenchmarkReport(Contract):
    generated_at: str
    total_scenarios: int
    source: Literal["demo_preview", "backend_live"]
    groups: list[EvalGroupResult] = Field(min_length=3, max_length=3)
    by_level: list[LevelResult]
    cases: list[EvalCaseRow]
    matrix_comparison: dict | None = None
    v3_comparison: dict | None = None
    memory_comparison: dict | None = None
    llm_replay: dict | None = None


@router.get("/api/v1/evals/latest", response_model_exclude_none=True)
def latest() -> EvalBenchmarkReport:
    try:
        return EvalBenchmarkReport.model_validate_json(REPORT.read_bytes())
    except FileNotFoundError:
        raise HTTPException(404, "No evaluation report")
    except ValidationError:
        raise HTTPException(503, "Invalid evaluation report")
