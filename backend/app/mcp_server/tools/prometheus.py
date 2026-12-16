import json
import re

import httpx


def query_prometheus(url: str, query: str, start: int | None, end: int, step: int) -> list:
    params = {"query": query, "timeout": "5s"}
    if start is None:
        endpoint = "query"
        params.update(time=end)
    else:
        endpoint = "query_range"
        params.update(start=start, end=end, step=step)
    response = httpx.get(f"{url.rstrip('/')}/api/v1/{endpoint}", params=params, timeout=5)
    response.raise_for_status()
    body = response.json()
    if body["status"] != "success":
        raise ValueError(body.get("error", "Prometheus query failed"))
    return body["data"]["result"]


def selectors(service: str):
    yield "{service=" + json.dumps(service) + "}"
    if service.strip():
        literal = re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", service)
        yield "{job=~" + json.dumps(".*" + literal + ".*") + "}"


def core_names(url: str, service: str) -> list[str]:
    response = httpx.get(url.rstrip("/") + "/api/v1/label/__name__/values", timeout=3)
    response.raise_for_status()
    prefix = re.sub(r"\W", "_", service) + "_"
    names = {n for n in response.json()["data"] if isinstance(n, str)
             and re.fullmatch(r"[a-zA-Z_:][a-zA-Z0-9_:]{0,127}", n)
             and (n in ("up", "http_p99_ms", "error_rate") or n.startswith(
                 (prefix, "http_server_", "hikaricp_", "jvm_gc_", "jdbc_", "db_", "business_")))}
    return prioritize(names)


def prioritize(names) -> list[str]:
    def rank(name):
        if name in ("up", "http_server_requests_seconds_count", "http_p99_ms", "error_rate"):
            return 0
        return 1 if name.startswith(("http_server_", "hikaricp_", "jvm_gc_", "jdbc_")) else 2

    valid = {n for n in names if isinstance(n, str) and 0 < len(n) <= 128}
    return sorted(valid, key=lambda n: (rank(n), n))[:32]


def micrometer_queries(selector: str) -> dict[str, str]:
    # Exclude idle windows. A counter alone cannot establish a latency percentile.
    count = "http_server_requests_seconds_count"
    classified = selector[:-1] + ',status=~"[1-5][0-9][0-9]"}'
    total = f"sum(rate({count}{classified}[1m]))"
    errors = selector[:-1] + ',status=~"5.."}'
    buckets = f"sum by (le) (rate(http_server_requests_seconds_bucket{selector}[1m]))"
    return {
        "http_p99_ms": f"1000 * histogram_quantile(0.99, {buckets})",
        "error_rate": f"(sum(rate({count}{errors}[1m])) or vector(0)) / ({total} > 0)",
    }
