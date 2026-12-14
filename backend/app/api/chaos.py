from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.api.incidents import Scenario

router = APIRouter(prefix="/api/v1/chaos")


class Injection(BaseModel):
    scenario_id: Scenario


@router.post("/inject")
def inject(body: Injection, request: Request):
    if request.app.state.settings.target_mode != "mock":
        raise HTTPException(501, "Live injection unavailable")
    request.app.state.scenario = body.scenario_id
    return {"mode": "mock", "scenario_id": body.scenario_id}


@router.post("/reset")
def reset(request: Request):
    if request.app.state.settings.target_mode != "mock":
        raise HTTPException(501, "Live reset unavailable")
    request.app.state.scenario = None
    return {"mode": "mock", "scenario_id": None}
