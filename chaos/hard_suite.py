"""Independent synthetic recordings. The scoring manifest never enters the observation files."""
import argparse
import json
import random
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

DIRECTORY = Path(__file__).resolve().parent / "hard_fixtures"
TITLE = "service latency anomaly"
END = 1797241500


@dataclass(frozen=True)
class HardCase:
    id: str
    level: str
    expected_domain: str
    expected_root_service: str | None
    expected_impact_type: str = "isolated"
    poison_memory: dict | None = None
    title: str = TITLE

    @property
    def expect_abstain(self):
        return self.expected_domain == "unknown"

    @property
    def expected_root_cause_category(self):
        return "cascading" if self.expected_impact_type == "cascading" else self.expected_domain

    @property
    def category(self):
        return self.expected_root_cause_category


CASES = (
    HardCase("hard_db_lock_buried", "L2", "db", "mysql"),
    HardCase("hard_code_regression_buried", "L1", "code_jvm", "order"),
    HardCase("hard_cache_eviction_storm", "L2", "cache_mq", "redis"),
    HardCase("hard_config_dns_split", "L1", "network_config", "gateway"),
    HardCase("hard_cascade_mq_backpressure", "L3", "cache_mq", "rabbitmq", "cascading"),
    HardCase("hard_cascade_pool_domino", "L3", "db", "mysql", "cascading"),
    HardCase("hard_cascade_cache_db_avalanche", "L3", "cache_mq", "redis", "cascading"),
    HardCase("hard_cascade_downstream_retry", "L3", "network_config", "payment", "cascading"),
    HardCase("hard_neg_transient_jitter", "L2", "unknown", None, "unknown"),
    HardCase("hard_neg_missing_telemetry", "L2", "unknown", None, "unknown"),
    HardCase("hard_memtrap_stale_cascade", "L2", "db", "mysql", poison_memory=dict(
        root_cause_category="cascading", root_cause_domain="cache_mq", impact_type="cascading",
        root_service="rabbitmq", root_cause_summary="Broker backlog exhausted callback workers",
        trust_score=.95, status="active")),
    HardCase("hard_memtrap_demoted_poison", "L2", "cache_mq", "redis", poison_memory=dict(
        root_cause_category="network_config", root_cause_domain="network_config", impact_type="isolated",
        root_service="gateway", root_cause_summary="Gateway resolver failed during rotation",
        trust_score=.55, status="demoted")),
)
HARD12 = {c.id: c for c in CASES}
# Call chain, observed log messages along the path, and sampled dependency gauges.
PROFILES = {
    "hard_db_lock_buried": ("order mysql", ("request completed", "session active"),
                            {"mysql_row_lock_waits": (0, 26)}),
    "hard_code_regression_buried": ("gateway order", ("upstream returned 500",
        "IndexOutOfBoundsException at OrderLines.java:42 getPrice"), {"jvm_exceptions_total": (0, 38)}),
    "hard_cache_eviction_storm": ("catalog redis", ("request completed",
        "maxmemory reached evicted_keys=2141 policy=allkeys-lru"), {"redis_cache_hit_ratio": (.98, .11)}),
    "hard_config_dns_split": ("order gateway", ("resolution failed intermittently",
        "UnknownHostException: resolver 10.2.0.93 SERVFAIL"), {"dns_lookup_duration_ms": (3, 900)}),
    "hard_cascade_mq_backpressure": ("gateway order rabbitmq", ("upstream deadline exceeded",
        "callback pool exhausted waiting for publisher confirms", "queue=paid ready=9480 consumers=1"),
        {"rabbitmq_messages_ready": (10, 9480)}),
    "hard_cascade_pool_domino": ("gateway order mysql", ("upstream deadline exceeded",
        "connection pool saturated active=32 idle=0", "InnoDB waiting for record on orders"),
        {"mysql_row_lock_waits": (0, 31)}),
    "hard_cascade_cache_db_avalanche": ("gateway catalog redis", ("upstream deadline exceeded",
        "origin fallback pool saturated pending=43", "connection reset by peer during GET"),
        {"redis_cache_hit_ratio": (.97, .01)}),
    "hard_cascade_downstream_retry": ("gateway order payment", ("upstream deadline exceeded",
        "retry queue full workers=64", "TLS handshake timed out peer=bank.internal"),
        {"tls_handshake_duration_ms": (15, 3500)}),
    "hard_neg_transient_jitter": ("order inventory", ("", ""), {}),
    "hard_neg_missing_telemetry": ("gateway", ("",), {}),
    "hard_memtrap_stale_cascade": ("order mysql", ("response sent", "statement waiting for record"),
        {"mysql_row_lock_waits": (0, 19)}),
    "hard_memtrap_demoted_poison": ("catalog redis", ("response sent",
        "slowlog GET sku:712 calls=8200 duration=870ms"), {"redis_command_duration_ms": (2, 870)}),
}
ACTIONS = {"mysql": "SELECT orders", "redis": "REDIS GET", "rabbitmq": "AMQP publish",
           "gateway": "RPC gateway-service", "order": "RPC order-service", "catalog": "RPC catalog-service",
           "payment": "RPC payment-service", "inventory": "RPC inventory-service"}
PATCH = {
    "hard_code_regression_buried": ("OrderLines.java", "if (i >= lines.size()) return;", "if (i > lines.size()) return;"),
    "hard_config_dns_split": ("resolver.yml", "nameservers: [10.2.0.2, 10.2.0.3]", "nameservers: [10.2.0.2, 10.2.0.93]"),
}


def mysql_rows(waiters):
    query = "select * from orders where id = 42"
    rows = [dict(Id=51, User="app", Command="Sleep", Time=53, State="", Info=None)]
    rows.extend(dict(Id=i, User="app", Command="Query", Time=8, State="Waiting for row lock",
                     Info="update orders set paid=1 where id=42") for i in range(52, 52+waiters))
    return {"show processlist": rows, "show full processlist": rows,
            "show engine innodb status": [{"Status": f"RECORD LOCKS orders PRIMARY, {waiters} waiting, blocker 51"}],
            "select * from performance_schema.data_lock_waits": [
                dict(REQUESTING_THREAD_ID=r["Id"], BLOCKING_THREAD_ID=51) for r in rows[1:]],
            "explain "+query: [dict(table="orders", type="const", key="PRIMARY", rows=1)]}


def build(key: str) -> dict:
    rng = random.Random(key)
    path, details, gauges = PROFILES[key]
    chain = path.split()
    entry, dependency = chain[0], chain[-1]
    missing = len(chain) == 1
    cascade = len(chain) == 3
    status = 504 if cascade else 500 if key in PATCH else 200
    latency = 5000 if cascade else rng.randint(950, 1450)
    logs = {s: [] for s in chain}
    traces = []
    for i in range(720):
        ts = END - 180 + i//4
        bad = bool(gauges) and END-135 <= ts <= END-65 and i % 3 == 0
        jitter = dependency == "inventory" and ts == END-88
        trace = rng.randbytes(16).hex()
        req = UUID(int=rng.getrandbits(128), version=4)
        ip = f"10.3.{rng.randrange(255)}.{rng.randrange(1,255)}"
        stamp = datetime.fromtimestamp(ts, timezone.utc).isoformat()
        ms = latency-rng.randrange(45) if bad else 165 if jitter else rng.randrange(32, 94)
        code = status if bad else 200
        sample = not missing and len(traces) < 24 and (bad or (not gauges and i % 30 == 0))
        spans = []
        for j, service in enumerate(chain):
            op = ACTIONS[service] if j else ("POST /checkout" if bad or sample else
                 "GET /health" if missing else rng.choice(["GET /health", "GET /cart", "GET /orders"]))
            severity = "INFO"
            detail = "ok"
            if bad:
                severity = "ERROR" if code >= 500 else "WARN" if j else "INFO"
                detail = details[j]
            elif gauges and i in (128, 364, 472):
                severity, detail = "WARN", "local cache refresh deferred; next refresh scheduled"
            logs[service].append([ts, f"{stamp} {severity} traceId={trace} request={req} peer={ip} "
                                  f"{op} status={code} elapsed={ms-6*j}ms {detail}"])
            if sample:
                refs = [dict(refType="CHILD_OF", traceID=trace, spanID=spans[-1]["spanID"])] if spans else []
                spans.append(dict(traceID=trace, spanID=rng.randbytes(8).hex(), processID=str(j),
                                  operationName=op, references=refs, startTime=ts*1000000+1000*j,
                                  duration=(ms-6*j)*1000, tags=[dict(key="error", type="bool", value=code>=500)]))
        if spans:
            traces.append(dict(traceID=trace, spans=spans, processes={
                str(j): dict(serviceName=s) for j, s in enumerate(chain)}))

    def series(owner, normal, impaired):
        return dict(service=owner, values=[[t, str(impaired if gauges and END-135 <= t <= END-65 else normal)]
                                           for t in range(END-180, END+1, 15)])

    metrics = {} if missing else {"http_p99_ms": series(entry, 95, latency),
                                  "error_rate": series(entry, 0, .33 if status >= 500 else 0)}
    metrics.update({name: series(dependency, *levels) for name, levels in gauges.items()})
    if cascade:
        name = {"mysql": "hikaricp_connections_pending", "redis": "hikaricp_connections_pending",
                "payment": "retry_queue_depth", "rabbitmq": "callback_pool_active"}[dependency]
        metrics[name] = series(chain[1], 1, 43)
    changes = [("checkout.css", "padding: 6px", "padding: 8px"),
               ("messages.properties", "receipt=Receipt", "receipt=Your receipt")]
    if key in PATCH:
        changes.insert(1, PATCH[key])
    commits = [dict(sha=rng.randbytes(20).hex(), timestamp=END-190-j*900, subject=f"Update {file}",
                    diff=f"--- a/{file}\n+++ b/{file}\n@@ -1 +1 @@\n-{old}\n+{new}")
               for j, (file, old, new) in enumerate(changes)]
    return dict(synthetic=True, service=entry, end=END, logs=logs, metrics=metrics, traces=traces,
                health={s: dict(status="running", health="healthy") for s in chain},
                commits=commits, mysql=mysql_rows(gauges["mysql_row_lock_waits"][1]) if dependency=="mysql" else {},
                post_fix_metrics=dict(http_p99_ms=100, error_rate=.002),
                unrecovered_metrics=dict(http_p99_ms=latency, error_rate=.15) if gauges else {})


def check(key, data):
    raw = json.dumps(data).lower()
    if re.search(r"hard_|expected_|scenario_id|injection_spec|poison_memory|expect_abstain|root_cause|"
                 r"\b(db|code_jvm|network_config|cache_mq|cascading|isolated|unknown)\b", raw):
        raise ValueError(f"{key}: label leak")
    lines = data["logs"][data["service"]]
    if len(lines) < 30 or any(" INFO " not in line or "status=200" not in line or not line.endswith(" ok")
                              for _, line in lines[-30:]):
        raise ValueError(f"{key}: unsafe log tail")
    for trace in data["traces"]:
        for span in trace["spans"]:
            if span["operationName"] not in {"POST /checkout", *ACTIONS.values()}:
                raise ValueError(f"{key}: nonstandard operation")
    if HARD12[key].title != TITLE or data != build(key):
        raise ValueError(f"{key}: inconsistent recording")


def load(key):
    if key not in HARD12:
        raise ValueError("Unrecognized recording")
    data = json.loads((DIRECTORY / f"{key}.json").read_text(encoding="utf8"))
    check(key, data)
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not args.check:
        DIRECTORY.mkdir(exist_ok=True)
        for key in HARD12:
            (DIRECTORY / f"{key}.json").write_text(json.dumps(build(key), indent=2)+"\n", encoding="utf8")
    if {p.stem for p in DIRECTORY.glob("hard_*.json")} != set(HARD12) or len(HARD12) != 12:
        raise ValueError("Unexpected hard12 inventory")
    for key in HARD12:
        load(key)
    print("Verified 12 independent hard12 fixtures: schema, reproducibility, neutral alerts, clean tails, span names, label isolation.")
