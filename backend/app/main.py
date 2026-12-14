from contextlib import asynccontextmanager

import aiosqlite
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from app.api import alerts, chaos, evals, incidents, memories, traces
from app.config import Settings
from app.observability.tracer import OpsTracer
from app.graph.builder import checkpoint_serializer
from app.context.artifact_store import ArtifactStore


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        async with aiosqlite.connect(settings.checkpoint_db) as conn:
            app.state.saver = AsyncSqliteSaver(conn, serde=checkpoint_serializer())
            app.state.settings = settings
            app.state.tracer = OpsTracer(settings)
            app.state.store = ArtifactStore(settings.artifact_dir)
            app.state.active = set()
            app.state.scenario = None
            yield

    app = FastAPI(lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                       allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type", "Accept"])
    for module in (incidents, chaos, evals, memories, traces, alerts):
        app.include_router(module.router)
    return app


app = create_app()
