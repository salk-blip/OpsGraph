import asyncio
import logging
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from langgraph.types import Command
from pydantic import BaseModel, Field, StrictBool

from app.graph.builder import build_graph, initial_state
from app.schemas.events import SSEEvent
from app.schemas.state import AlertPayload

router = APIRouter(prefix="/api/v1")
Scenario = Literal["l1_order_npe", "l2_mysql_slow_lock", "l3_mq_cascade_noise"]


class Analyze(AlertPayload):
    graph_mode: Literal["single", "multi_agent", "adaptive"] | None = None
    correlated_alerts: list[AlertPayload] = Field(default_factory=list)
    thread_id: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{1,100}$")
    scenario_id: Scenario | None = None


class Approval(BaseModel):
    approved: StrictBool
    comment: str = ""


async def stream(request, thread, body, resume=False):
    app = request.app.state
    settings = app.settings
    if not resume and body.graph_mode is not None:
        settings = settings.model_copy(update={"graph_mode": body.graph_mode})
    if not resume and settings.target_mode == "mock":
        scenario = body.scenario_id or app.scenario or settings.mock_scenario
        settings = settings.model_copy(update={"mock_scenario": scenario})
    graph = build_graph(settings, app.saver, tracer=app.tracer)
    config = {"configurable": {"thread_id": thread}, "recursion_limit": settings.max_steps*5+12}
    if thread in app.active:
        raise HTTPException(409, "Thread active")
    app.active.add(thread)
    try:
        snapshot = await graph.aget_state(config)
        if resume:
            if not snapshot.values:
                raise HTTPException(404, "Incident not found")
            if not snapshot.interrupts:
                raise HTTPException(409, "No pending approval")
            scenario = snapshot.values.get("scenario_id")
            if "scenario_id" in snapshot.values and bool(scenario) != (settings.target_mode == "mock"):
                raise HTTPException(409, "Resume in the original target mode")
            overrides = {"graph_mode": snapshot.values.get("graph_mode", "single")}
            if scenario:
                overrides["mock_scenario"] = scenario
            graph = build_graph(settings.model_copy(update=overrides), app.saver, tracer=app.tracer)
            previous = await asyncio.to_thread(app.tracer.read, thread)
            value = Command(resume=body.model_dump())
        else:
            if snapshot.values:
                raise HTTPException(409, "Thread already exists")
            alert = AlertPayload.model_validate(body.model_dump())
            previous = None
            value = initial_state(alert, thread, settings)
            value["correlated_alerts"] = body.correlated_alerts
    except BaseException:
        app.active.discard(thread)
        raise

    async def stream_frames():
        step = snapshot.values.get("step_count", 0)

        def frame(event, payload):
            item = SSEEvent(event=event, thread_id=thread, step=step,
                            ts=datetime.now(timezone.utc), payload=payload)
            return f"data: {item.model_dump_json()}\n\n"

        terminal = None
        try:
            async for mode, chunk in graph.astream(value, config, stream_mode=["custom", "updates"]):
                if mode == "custom":
                    event, payload = chunk
                    step = payload.pop("step", step)
                    if terminal:
                        yield terminal
                        terminal = None
                    if event == "rca_completed":
                        terminal = frame(event, payload)
                    else:
                        yield frame(event, payload)
                elif "__interrupt__" in chunk:
                    for pause in chunk["__interrupt__"]:
                        terminal = frame("interrupt_required", pause.value)
        except Exception:
            logging.exception("Incident stream failed: %s", thread)
            terminal = frame("error", {"message": "诊断中断，请检查后端配置和工具连接"})
        try:
            summary = await app.tracer.finish(thread, len(previous["spans"]) if previous else 0)
        except Exception:
            logging.exception("Trace summary unavailable: %s", thread)
            summary = None
        if summary:
            yield frame("trace_summary", summary)
        if terminal:
            yield terminal

    async def events():
        try:
            async for item in stream_frames():
                yield item
        finally:
            app.active.discard(thread)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/incidents/analyze")
async def analyze(body: Analyze, request: Request):
    return await stream(request, body.thread_id or uuid4().hex, body)


@router.post("/incidents/{thread_id}/approve")
async def approve(thread_id: str, body: Approval, request: Request):
    return await stream(request, thread_id, body, True)


@router.get("/artifacts/{artifact_id}", response_class=PlainTextResponse)
def artifact(artifact_id: str, request: Request):
    try:
        return request.app.state.store.load(artifact_id).decode(errors="replace")
    except ValueError:
        raise HTTPException(400, "Invalid artifact ID")
    except FileNotFoundError:
        raise HTTPException(404, "Artifact not found")
