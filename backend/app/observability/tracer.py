"""Local append-only diagnostic spans. Export metadata only, never incident contents."""
import asyncio
import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
from uuid import uuid4

from langgraph.errors import GraphInterrupt

from app.config import Settings

_current = ContextVar("ops_node", default=None)
logger = logging.getLogger(__name__)


@contextmanager
def span(kind, name, **fields):
    active = _current.get()
    if active is None:
        yield fields
        return
    parent, entries = active
    start = time.perf_counter()
    fields.update(span_id=uuid4().hex[:16], parent_id=parent, kind=kind, name=name,
                  started_at=datetime.now(timezone.utc).isoformat(), status="ok")
    entries.append(fields)
    token = _current.set((fields["span_id"], entries))
    try:
        yield fields
    except GraphInterrupt:
        fields["status"] = "interrupted"
        raise
    except BaseException:
        fields["status"] = "error"
        raise
    finally:
        fields["latency_ms"] = round((time.perf_counter()-start)*1000, 3)
        _current.reset(token)


def traced_tool(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        with span("tool_call", fn.__name__) as fields:
            result = fn(*args, **kwargs)
            if not result or (fn.__name__ == "fetch_container_logs" and not result.get("line_count")):
                fields["status"] = "empty"
            return result
    return run


def export_langfuse(settings, trace_id, thread_id, scenario, spans):
    from langfuse import Langfuse

    client = Langfuse(public_key=settings.langfuse_public_key,
                      secret_key=settings.langfuse_secret_key.get_secret_value(),
                      base_url=settings.langfuse_host, timeout=1)
    if not client.auth_check():
        return None
    root = client.start_observation(name="OpsGraph", as_type="span",
                                    trace_context={"trace_id": trace_id})
    parents = {}
    try:
        root.update_trace(name="OpsGraph", session_id=thread_id,
                          metadata={"thread_id": thread_id, "scenario_id": scenario})
        for item in spans:
            args = dict(name=item["name"], as_type="span", metadata=item,
                        level="ERROR" if item["status"] == "error" else "DEFAULT")
            if item["kind"] == "llm_generation":
                usage = {"total": item["tokens"]}
                if item["prompt_tokens"] is not None:
                    usage.update(input=item["prompt_tokens"], output=item["completion_tokens"])
                args.update(as_type="generation", model=item["model_name"], usage_details=usage,
                            cost_details={"total": item["estimated_cost_usd"]})
            parent = parents.get(item["parent_id"], root)
            parents[item["span_id"]] = parent.start_observation(**args)
    finally:
        for observation in reversed(list(parents.values())):
            observation.end()
        root.end()
    client.flush()
    url = client.get_trace_url(trace_id=trace_id)
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else None


class OpsTracer:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.path = settings.trace_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS traces(
                    trace_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, scenario_id TEXT,
                    trace_url TEXT, fast_tokens INTEGER DEFAULT 0, reasoning_tokens INTEGER DEFAULT 0,
                    total_cost_usd REAL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS trace_threads ON traces(thread_id);
                CREATE TABLE IF NOT EXISTS spans(
                    trace_id TEXT, span_id TEXT PRIMARY KEY, parent_id TEXT, kind TEXT, name TEXT,
                    started_at TEXT, latency_ms REAL, status TEXT, model_tier TEXT, model_name TEXT,
                    prompt_tokens INTEGER, completion_tokens INTEGER, tokens INTEGER DEFAULT 0,
                    estimated_cost_usd REAL DEFAULT 0, usage_source TEXT);
                CREATE INDEX IF NOT EXISTS span_traces ON spans(trace_id);
            """)
            # Upgrade V2 databases without discarding existing traces.
            db.execute("BEGIN IMMEDIATE")
            if "agent_name" not in {row[1] for row in db.execute("PRAGMA table_info(spans)")}:
                db.execute("ALTER TABLE spans ADD COLUMN agent_name TEXT")
            db.commit()

    @contextmanager
    def node(self, name, state, update, *, agent_name=None):
        entries = []
        token = _current.set((None, entries))
        try:
            with span("node", name):
                yield
        finally:
            _current.reset(token)
            if agent_name:
                for entry in entries:
                    entry["agent_name"] = agent_name
            trace_id = state.get("trace_id") or uuid4().hex
            update["trace_id"] = trace_id
            try:
                self._persist(trace_id, state, entries, update)
            except sqlite3.Error:
                logger.exception("Could not persist local trace %s", trace_id)

    def _persist(self, trace_id, state, entries, update):
        totals = {"fast": 0, "reasoning": 0}
        cost = 0.0
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR IGNORE INTO traces(trace_id,thread_id,scenario_id) VALUES (?,?,?)",
                       (trace_id, state["thread_id"], state.get("scenario_id")))
            for item in entries:
                item["trace_id"] = trace_id
                if item["kind"] == "llm_generation":
                    tier = item["model_tier"]
                    totals[tier] += item["tokens"]
                    rate = (self.settings.fast_model_cost_per_1k if tier == "fast"
                            else self.settings.reasoning_model_cost_per_1k)
                    item["estimated_cost_usd"] = rate * item["tokens"] / 1000
                    cost += item["estimated_cost_usd"]
                columns = ",".join(item)
                values = ",".join("?" for _ in item)
                db.execute(f"INSERT INTO spans({columns}) VALUES({values})", tuple(item.values()))
            db.execute("""UPDATE traces SET fast_tokens=fast_tokens+?,
                       reasoning_tokens=reasoning_tokens+?, total_cost_usd=total_cost_usd+?
                       WHERE trace_id=?""", (totals["fast"], totals["reasoning"], cost, trace_id))
        update["cost_usd"] = state.get("cost_usd", 0.0) + cost

    def read(self, thread_id: str):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM traces WHERE thread_id=? ORDER BY rowid DESC LIMIT 1",
                             (thread_id,)).fetchone()
            if not row:
                return None
            items = [dict(s) for s in db.execute("SELECT * FROM spans WHERE trace_id=? ORDER BY rowid",
                                                (row["trace_id"],))]
            tier_costs = {tier: sum(s["estimated_cost_usd"] for s in items if s["model_tier"] == tier)
                          for tier in ("fast", "reasoning")}
            agents = {}
            for item in items:
                if item["agent_name"]:
                    stats = agents.setdefault(item["agent_name"], dict(latency_ms=0.0, tokens=0,
                                                                       estimated_cost_usd=0.0))
                    # Node wall time already includes child tool and generation latency.
                    if item["kind"] == "node":
                        stats["latency_ms"] += item["latency_ms"]
                    stats["tokens"] += item["tokens"]
                    stats["estimated_cost_usd"] += item["estimated_cost_usd"]
            return dict(row, spans=items, cost_by_tier_usd=tier_costs, by_agent=agents,
                        langfuse_enabled=bool(row["trace_url"]))

    async def finish(self, thread_id, offset):
        trace = await asyncio.to_thread(self.read, thread_id)
        if not trace:
            return None
        url = None
        if self.settings.langfuse_public_key and self.settings.langfuse_secret_key.get_secret_value():
            try:
                url = await asyncio.wait_for(asyncio.to_thread(
                    export_langfuse, self.settings, trace["trace_id"], thread_id,
                    trace["scenario_id"], trace["spans"][offset:]), timeout=3)
            except Exception as exc:
                logger.warning("Langfuse unavailable (%s), retaining local spans", type(exc).__name__)
        if trace["trace_url"] != url:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE traces SET trace_url=? WHERE trace_id=?", (url, trace["trace_id"]))
        return dict(trace_id=trace["trace_id"], trace_url=url, fast_tokens=trace["fast_tokens"],
                    reasoning_tokens=trace["reasoning_tokens"], total_cost_usd=trace["total_cost_usd"],
                    langfuse_enabled=bool(url))
