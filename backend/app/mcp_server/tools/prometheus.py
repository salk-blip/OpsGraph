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
