"""Local-only Qiwuji drills. No model commands are executed."""
import argparse
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Timer
from uuid import uuid4

import docker
import httpx
import pymysql
from langgraph.types import Command

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "backend"))
from app.config import Settings
from app.graph.builder import build_graph, initial_state
from app.mcp_server.client import MCPClient
from app.mcp_server.tools.logs import resolve_container
from app.observability.tracer import OpsTracer
from app.schemas.state import AlertPayload

DRILLS = ("redis_pause", "mysql_row_lock", "rabbitmq_pause")
LOCAL = "npipe:////./pipe/docker_engine" if os.name == "nt" else "unix:///var/run/docker.sock"
MAX_SECONDS = 60


def target(engine, service):
    container = resolve_container(engine, service)
    labels = container.labels
    if (labels.get("opsgraph.chaos") != "enabled"
            or labels.get("com.docker.compose.project") != "qiwuji"
            or labels.get("com.docker.compose.service") != service
            or container.status != "running"):
        raise RuntimeError(f"Unsafe or unavailable lab service: {service}")
    return container


def check(engine, client, *, require_git=True):
    engine.ping()
    services = {s: target(engine, s) for s in ("mall", "mysql", "redis", "rabbitmq", "channel")}
    bindings = services["mysql"].ports.get("3306/tcp")
    if bindings != [{"HostIp": "127.0.0.1", "HostPort": str(client.settings.mysql_port)}]:
        raise RuntimeError("Unexpected MySQL port binding")
    caps = client.discover_capabilities("mall")
    print(json.dumps(caps, ensure_ascii=False, indent=2))
    up = client.query_prometheus('{job=~".*mall.*",__name__="up"}')
    if not (caps["mysql_available"] and (caps["git_available"] or not require_git)
            and caps["metric_names"] and any(float(row["value"][1]) == 1 for row in up)):
        raise RuntimeError("Check MySQL, Git and Prometheus")
    return services


@contextmanager
def paused(container):
    try:
        container.pause()
        yield
    finally:
        # Re-read state even when the pause response was lost.
        try:
            container.reload()
            needs_restore = container.attrs["State"]["Paused"]
        except Exception:
            needs_restore = True
        if needs_restore:
            container.unpause()


@contextmanager
def row_lock(settings, product_id, *, waiter=False):
    if not product_id or product_id < 1:
        raise ValueError("Supply a disposable lab product ID")
    user = os.environ["OPSGRAPH_LAB_LOCK_USER"]
    if user.lower() in ("root", "opsgraph_ro"):
        raise ValueError("Separate lab lock account required")
    with closing(pymysql.connect(host="127.0.0.1", port=settings.mysql_port, database="qiwuji",
                                 user=user, password=os.environ["OPSGRAPH_LAB_LOCK_PASSWORD"],
                                 connect_timeout=3, read_timeout=65 if waiter else 8, write_timeout=3)) as db:
        try:
            with db.cursor() as cur:
                cur.execute("SET SESSION innodb_lock_wait_timeout=%s", (55 if waiter else 3,))
                cur.execute("SET SESSION wait_timeout=65")
                db.begin()
                cur.execute("SELECT id FROM product WHERE id=%s FOR UPDATE", (product_id,))
                if not cur.fetchone():
                    raise ValueError("Missing test row")
            yield
        finally:
            db.rollback()


@contextmanager
def fault(name, services, client, product_id, observations):
    # The watchdog owns cleanup even if the model or stdin blocks.

    def contend():
        with row_lock(client.settings, product_id, waiter=True):
            pass

    with ThreadPoolExecutor(max_workers=1) as pool, ExitStack() as stack:
        if name == "mysql_row_lock":
            stack.enter_context(row_lock(client.settings, product_id))
        else:
            stack.enter_context(paused(services[name.split("_")[0]]))
        errors = []

        def restore():
            try:
                stack.close()
            except Exception as exc:
                errors.append(exc)

        timer = Timer(MAX_SECONDS, restore)
        timer.start()
        try:
            if name == "mysql_row_lock":
                waiter = pool.submit(contend)
                for _ in range(10):
                    rows = client.inspect_mysql_readonly(
                        "SELECT REQUESTING_THREAD_ID, BLOCKING_THREAD_ID FROM performance_schema.data_lock_waits LIMIT 10")
                    if rows:
                        observations["lock_waits"] = len(rows)
                        observations["processes"] = len(client.inspect_mysql_readonly("SHOW PROCESSLIST"))
                        break
                    if waiter.done():
                        waiter.result()
                    time.sleep(.1)
                else:
                    raise RuntimeError("No observed lock contention")
            else:
                probe(observations)
            yield
        finally:
            timer.cancel()
            timer.join()
            if errors:
                raise RuntimeError("Watchdog recovery failed") from errors[0]


def probe(observations):
    for path in ("/api/catalog", "/actuator/health"):
        try:
            observations[path] = httpx.get("http://127.0.0.1:18091" + path,
                                           timeout=6, trust_env=False).status_code
        except httpx.RequestError:
            observations[path] = "unreachable"


def drill(name, services, client, product_id):
    thread = uuid4().hex
    tracer = OpsTracer(client.settings)
    graph = build_graph(client.settings, client=client, tracer=tracer)
    config = {"configurable": {"thread_id": thread}, "recursion_limit": 128}
    observations = {}
    archive = {"drill": name, "thread_id": thread, "observations": observations}
    try:
        with fault(name, services, client, product_id, observations):
            alert = AlertPayload(alert_id=thread, title="Mall dependency health anomaly", service="mall",
                                 fired_at=datetime.now(timezone.utc).isoformat(),
                                 description=json.dumps(observations))
            state = graph.invoke(initial_state(alert, thread, client.settings), config)
            report = state["rca_report"]
            archive["rca"] = report.model_dump(include={"status", "root_cause_category", "confidence",
                                                         "impact_type", "root_cause_domain"})
            archive["rca"]["citations"] = len(report.cited_evidence_ids)
            print(json.dumps(archive["rca"]))
            pending = bool(state.get("__interrupt__"))
            if pending:
                print(report.remediation.model_dump_json())
                approved = input("Approve verification after lab cleanup? [y/N] ").strip().lower() == "y"
                archive["approved"] = approved
        if pending:
            if approved:
                probe(archive.setdefault("after", {}))
            state = graph.invoke(Command(resume={"approved": approved, "comment": "lab review"}), config)
            verification = state.get("post_fix_verification")
            if verification:
                archive["verification"] = verification.model_dump(exclude={"summary"})
                print(verification.summary)
        else:
            print("No remediation proposed. Cleanup complete, verification skipped.")
        archive["completed"] = True
    finally:
        directory = HERE / "reports"
        directory.mkdir(exist_ok=True)
        trace = tracer.read(thread) or {}
        # Omit free text, raw tools, model names, connection data and prompts.
        archive["trace"] = {k: trace.get(k) for k in ("trace_id", "fast_tokens", "reasoning_tokens", "total_cost_usd")}
        archive["trace"]["spans"] = [
            {k: span[k] for k in ("span_id", "parent_id", "kind", "status", "latency_ms", "tokens")}
            for span in trace.get("spans", [])]
        path = directory / f"{thread}.json"
        path.write_text(json.dumps(archive, indent=2), encoding="utf8")
        print(path)


def main():
    parser = argparse.ArgumentParser(description="Local Qiwuji lab. Drills use the configured paid LLM.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-only", action="store_true", help="Read-only checks, no LLM or faults")
    mode.add_argument("--drill", choices=DRILLS, help="Run one reversible lab fault (60s maximum)")
    parser.add_argument("--product-id", type=int, help="Disposable product row for mysql_row_lock")
    args = parser.parse_args()
    if args.drill == "mysql_row_lock" and (not args.product_id or args.product_id < 1):
        parser.error("mysql_row_lock requires a positive --product-id")
    with tempfile.TemporaryDirectory() as tmp, closing(docker.DockerClient(base_url=LOCAL, timeout=5)) as engine:
        settings = Settings(target_mode="live", docker_host=LOCAL, mysql_host="127.0.0.1",
                            mysql_port=int(os.getenv("OPSGRAPH_LAB_MYSQL_PORT", "13306")),
                            mysql_user="opsgraph_ro", mysql_password=os.environ["OPSGRAPH_LAB_RO_PASSWORD"],
                            git_repo=Path(os.getenv("OPSGRAPH_LAB_GIT_REPO", r"D:\Qiwuji\project")),
                            prometheus_url="http://127.0.0.1:19090",
                            jaeger_url="http://127.0.0.1:16686", langfuse_public_key="",
                            artifact_dir=Path(tmp)/"artifacts", memory_db=Path(tmp)/"memory.sqlite",
                            trace_db=Path(tmp)/"trace.sqlite", max_reverify_reentries=0, post_fix_wait_seconds=30)
        client = MCPClient(settings)
        services = check(engine, client, require_git=args.check_only)
        if args.drill:
            if not settings.llm_api_key.get_secret_value():
                parser.error("Missing LLM configuration")
            drill(args.drill, services, client, args.product_id)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"Lab failed ({type(exc).__name__}). Check local services, labels, credentials and recovery.")
