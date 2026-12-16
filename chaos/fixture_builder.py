"""Rebuild the 21 synthetic recordings or verify the full catalog with --check."""
import argparse
import json
import random
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ORIGINAL = ("l1_order_npe", "l2_mysql_slow_lock", "l3_mq_cascade_noise")
# Call path, upstream observation, dedicated gauge, healthy and impaired readings.
PROFILES = {
    "l1_json_decode": ("order payment", "JsonMappingException decimal at PaymentDto.java:41", "decode_failures", 0, 87),
    "l1_db_refused": ("order mysql", "SQLSTATE 08001 connection refused port=3306", "mysql_connect_errors", 0, 78),
    "l1_cache_down": ("catalog redis", "Redis connection refused port=6379", "redis_connected_clients", 80, 0),
    "l1_mq_offline": ("order rabbitmq", "AMQP channel closed code=320", "rabbitmq_channels", 42, 0),
    "l1_tls_cert": ("order gateway", "SSLHandshakeException certificate expired", "tls_handshake_failures", 0, 68),
    "l2_pool_wait": ("gateway order", "HikariPool pending=18 active=32 idle=0", "hikaricp_connections_pending", 0, 18),
    "l2_slow_read": ("order mysql", "slow query SELECT orders rows_examined=187460", "mysql_rows_examined", 1, 187460),
    "l2_cache_expire": ("order catalog redis", "cache miss burst TTL=0 refill keys=820", "redis_cache_hit_ratio", .98, .08),
    "l2_redis_hot": ("catalog redis", "Redis GET sku:701 latency=700ms", "redis_command_duration_ms", 2, 700),
    "l2_mq_lag": ("order payment rabbitmq", "AMQP ack lag queue=payments", "rabbitmq_messages_ready", 12, 9800),
    "l2_dns_delay": ("order gateway", "DNS lookup retry SERVFAIL inventory", "dns_lookup_duration_ms", 5, 910),
    "l2_route_delay": ("order gateway", "route detour via remote-zone", "route_rtt_ms", 20, 750),
    "l2_gc_pause": ("gateway order", "GC pause Full GC allocation failure", "jvm_gc_pause_ms", 15, 620),
    "l3_cache_db": ("gateway order redis", "Redis offline HikariPool pending=32", "redis_cache_hit_ratio", .96, 0),
    "l3_gateway_pool": ("gateway checkout order", "HikariPool saturation proxy timeout", "hikaricp_connections_pending", 0, 71),
    "l3_pay_retry": ("gateway order payment", "payment timeout retry worker queue full", "retry_queue_depth", 3, 450),
    "l3_db_mq": ("gateway payment mysql", "row lock wait AMQP backlog queue=settle", "mysql_row_lock_waits", 0, 86),
    "l3_dns_mq": ("gateway order payment", "DNS timeout AMQP backlog queue=paid", "dns_lookup_duration_ms", 4, 3000),
    "l3_order_pause": ("gateway checkout order", "upstream unavailable breaker open", "http_inflight_requests", 15, 510),
    "l3_cache_mq": ("gateway payment redis", "Redis timeout consumer lag queue=refund", "rabbitmq_messages_ready", 0, 7900),
    "l3_tls_retry": ("gateway order payment", "TLS handshake timeout retry worker queue full", "tls_handshake_duration_ms", 12, 4300),
}
ROOT_LOG = {
    "l3_cache_db": "Redis ECONNRESET during GET session",
    "l3_gateway_pool": "HikariPool connection unavailable active=32 idle=0",
    "l3_pay_retry": "payment authorization ReadTimeoutException attempt=4",
    "l3_db_mq": "InnoDB row lock wait blocker=11",
    "l3_dns_mq": "DNS lookup SERVFAIL for broker.internal",
    "l3_order_pause": "worker heartbeat missed duration=4900ms",
    "l3_cache_mq": "Redis command timeout GET refund",
    "l3_tls_retry": "TLS handshake timeout peer=bank.internal",
}
PATCHES = {
    "l1_json_decode": ("PaymentDto.java", "BigDecimal amount;", "Integer amount;"),
    "l1_tls_cert": ("gateway.yml", "certificate: current.pem", "certificate: legacy.pem"),
    "l2_dns_delay": ("resolver.yml", "nameserver: 10.0.0.2", "nameserver: 10.0.0.9"),
    "l2_route_delay": ("route.yml", "zone: local", "zone: remote-zone"),
    "l2_gc_pause": ("jvm.options", "-Xmx2g", "-Xmx256m"),
    "l3_dns_mq": ("resolver.yml", "attempts: 1", "attempts: 8"),
    "l3_tls_retry": ("client.yml", "retry: 1", "retry: 12"),
}
RICH = (*ORIGINAL, *PROFILES)


def mysql(case):
    lock = case == "l3_db_mq"
    scan = case == "l2_slow_read"
    refused = case == "l1_db_refused"
    sql = "select * from orders where user_id = 42"
    rows = [dict(Id=i, User="app", Command="Query", Time=7 if lock else 1,
                 State="Waiting for row lock" if lock else "Sending data",
                 Info="update orders set paid=1 where id=42" if lock else sql)
            for i in range(11, 11 + (0 if refused else 2 if scan else 32))]
    if lock:
        rows[0].update(Command="Sleep", State="", Info=None, Time=52)
    return {"show processlist": rows, "show full processlist": rows,
            "show engine innodb status": [{"Status": "31 lock waits; blocker 11" if lock else "0 lock waits"}],
            "select * from performance_schema.data_lock_waits":
                [dict(REQUESTING_THREAD_ID=i, BLOCKING_THREAD_ID=11) for i in range(12, 43)] if lock else [],
            "explain " + sql: [dict(table="orders", type="ALL" if scan else "ref",
                                    key=None if scan else "idx_user", rows=187460 if scan else 1)]}


def build(case: str) -> dict:
    rng = random.Random(case)
    path, symptom, gauge, base, peak = PROFILES[case]
    chain = path.split()
    entry = chain[0]
    end = 1797241500
    status = {"l1": 500, "l2": 200, "l3": 504}[case[:2]]
    latency = {500: 330, 200: 1120, 504: 5000}[status]
    logs = {s: [] for s in chain}
    traces = []
    for i in range(720):
        ts = end - 180 + i // 4
        bad = ts >= end - 60 and i % 3 == 0
        tid = rng.randbytes(16).hex()
        request = UUID(int=rng.getrandbits(128), version=4)
        ip = f"10.2.{rng.randrange(255)}.{rng.randrange(1, 255)}"
        ms = latency - rng.randrange(30) if bad else rng.randrange(35, 115)
        op = "POST /checkout" if bad else rng.choice(["GET /cart", "GET /orders", "GET /health"])
        spans = []
        for j, service in enumerate(chain):
            if j and not bad and i % 5:
                continue
            stamp = datetime.fromtimestamp(ts, timezone.utc).isoformat()
            severity = ("WARN" if status == 200 else "ERROR") if bad else "INFO"
            detail = symptom if bad else "ok"
            if bad and status == 504:
                if j == 0:
                    detail = f"upstream request timed out peer_service={chain[1]}"
                elif j == len(chain)-1:
                    detail = ROOT_LOG[case]
            elif bad and j:
                detail = f"{service} {symptom} active_requests={rng.randrange(48,96)}"
            action = op if not j else f"RPC {service}"
            line = (f"{stamp} {severity} traceId={tid} request={request} peer={ip} {action} "
                    f"status={status if bad else 200} elapsed={ms-j*6}ms {detail}")
            logs[service].append([ts, line])
            if bad and len(traces) < 24:
                refs = [dict(refType="CHILD_OF", traceID=tid, spanID=spans[-1]["spanID"])] if j else []
                spans.append(dict(traceID=tid, spanID=rng.randbytes(8).hex(), processID=str(j),
                                  operationName=action if not j else action + " " + detail,
                                  references=refs, startTime=ts*1000000+j*1000, duration=(ms-j*6)*1000,
                                  tags=[dict(key="error", type="bool", value=status != 200),
                                        dict(key="http.status_code", type="int", value=status)]))
        if spans:
            traces.append(dict(traceID=tid, spans=spans, processes={
                str(j): dict(serviceName=s) for j, s in enumerate(chain)}))

    def series(service, normal, degraded):
        return dict(service=service, values=[[t, str(normal if t < end-60 else degraded)]
                                             for t in range(end-180, end+1, 15)])

    metrics = {"http_p99_ms": series(entry, 110, latency),
               "http_504_total" if status == 504 else "http_errors_total":
                   series(entry, 0, 0 if status == 200 else 72),
               gauge: series(chain[-1], base, peak)}
    changes = [("labels.yml", "currency: USD", "currency: CNY"), ("receipt.css", "margin: 1em", "margin: 2em")]
    if case in PATCHES:
        changes.insert(0, PATCHES[case])
    commits = [dict(sha=rng.randbytes(20).hex(), timestamp=end-210-j*1800, subject=f"Update {file}",
                    diff=f"--- a/{file}\n+++ b/{file}\n@@ -1 +1 @@\n-{old}\n+{new}")
               for j, (file, old, new) in enumerate(changes)]
    return dict(synthetic=True, service=entry, end=end, logs=logs, metrics=metrics, traces=traces,
                health={s: dict(status="running", health="healthy") for s in chain},
                commits=commits, mysql=mysql(case) if "mysql" in path or "HikariPool" in symptom else {},
                post_fix_metrics=dict(http_p99_ms=110, error_rate=.002),
                unrecovered_metrics=dict(http_p99_ms=latency, error_rate=.13))


def enrich(data):
    # Preserve the original two-series recording on disk.
    if len(data["metrics"]) == 2 and data["service"] == "order":
        service = data["service"]
        values = [[t, str(sum(t-15 < ts <= t for ts, _ in data["logs"][service]))]
                  for t, _ in data["metrics"]["http_p99_ms"]["values"]]
        data["metrics"]["http_requests_15s"] = dict(service=service, values=values)
    return data


def check(case, data):
    raw = json.dumps(data)
    if any(key in raw for key in (*RICH, "scenario_id", "expected_root_cause_category",
                                  "expected_keywords", "injection_spec", '"category"', '"root_cause"')):
        raise ValueError(f"label leak in {case}")
    if case in PROFILES and data != build(case):
        raise ValueError(f"recording differs from generator: {case}")
    if set(data) != set(SCHEMA) or not data["synthetic"] or len(data["logs"][data["service"]]) < 600:
        raise ValueError(case)
    if len(data["traces"]) < 20 or len((enrich(data) if case == ORIGINAL[0] else data)["metrics"]) < 3:
        raise ValueError(case)
    for trace in data["traces"]:
        if len(trace["spans"]) < (3 if case.startswith("l3") else 2):
            raise ValueError(case)
        for span in trace["spans"]:
            if not 0 <= data["end"] - span["startTime"]/1e6 <= 180:
                raise ValueError(case)


SCHEMA = "synthetic service end logs health metrics traces commits mysql post_fix_metrics unrecovered_metrics".split()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for case in RICH:
        path = FIXTURES / f"{case}.json"
        if not args.check and case in PROFILES:
            path.write_text(json.dumps(build(case), ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        check(case, json.loads(path.read_text(encoding="utf-8-sig")))
    print("Verified 24 rich recordings")
