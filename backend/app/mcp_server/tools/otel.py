import httpx


def query_otel_traces(url: str, service: str, start: int, end: int, limit: int,
                      min_duration_ms: int, errors_only: bool) -> list:
    params = dict(service=service, start=start * 10**6, end=end * 10**6,
                  limit=limit, minDuration=f"{min_duration_ms}ms")
    if errors_only:
        params["tags"] = '{"error":"true"}'
    response = httpx.get(f"{url.rstrip('/')}/api/traces", params=params, timeout=5)
    response.raise_for_status()
    return response.json()["data"][:limit]
