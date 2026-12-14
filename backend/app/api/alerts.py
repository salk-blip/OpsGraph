from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.api.incidents import Scenario
from app.correlation.storm_correlator import StormCorrelator
from app.mcp_server.client import MCPClient
from app.schemas.state import AlertPayload, IncidentGroup
from app.topology.service_graph import fetch_topology

router = APIRouter(prefix="/api/v1")


class Batch(BaseModel):
    alerts: list[AlertPayload] = Field(min_length=1)
    scenario_id: Scenario | None = None


class Single(AlertPayload):
    scenario_id: Scenario | None = None


class Result(BaseModel):
    groups: list[IncidentGroup]
    raw_count: int
    group_count: int
    noise_reduction_ratio: float


def store(request):
    settings = request.app.state.settings
    return StormCorrelator(settings.correlation_db, settings.target_mode,
                           settings.correlation_window_seconds)


@router.post("/alerts/ingest")
def ingest(body: Batch | Single, request: Request) -> Result:
    alerts = body.alerts if isinstance(body, Batch) else [AlertPayload.model_validate(body.model_dump())]
    settings = request.app.state.settings
    if settings.target_mode == "mock":
        scenario = body.scenario_id or request.app.state.scenario or settings.mock_scenario
        settings = settings.model_copy(update={"mock_scenario": scenario})
    client = MCPClient(settings)
    services = {client.fixture["service"]} if client.fixture else {a.service for a in alerts}
    topology = fetch_topology(client, *services)
    try:
        groups = store(request).ingest(alerts, topology)
    except (ValueError, OverflowError):
        raise HTTPException(422, "Invalid fired_at timestamp")
    total = sum(g.raw_alert_count for g in groups)
    return Result(groups=groups, raw_count=total, group_count=len(groups),
                  noise_reduction_ratio=1 - len(groups)/total)


@router.get("/incidents/groups")
def recent(request: Request, limit: int = Query(50, ge=1, le=100)) -> list[IncidentGroup]:
    return store(request).list_recent(limit)
