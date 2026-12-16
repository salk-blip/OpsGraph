from contextlib import closing

import docker

from app.config import Settings


def _client(settings: Settings) -> docker.DockerClient:
    if settings.docker_host:
        return docker.DockerClient(base_url=settings.docker_host, timeout=5)
    return docker.from_env(timeout=5)


def resolve_container(client, name: str):
    try:
        return client.containers.get(name)
    except docker.errors.NotFound:
        matches = client.containers.list(all=True, filters={
            "label": f"com.docker.compose.service={name}"})
        if not matches:
            raise
        if len(matches) > 1:
            active = [c for c in matches if getattr(c, "status", None) in ("running", "paused")]
            if len(active) == 1:
                return active[0]
            raise ValueError(f"Ambiguous Compose service: {name}")
        return matches[0]


def fetch_container_logs(settings: Settings, container: str, start: int, end: int,
                         limit: int) -> str:
    with closing(_client(settings)) as client:
        raw = resolve_container(client, container).logs(
            since=start, until=end, tail=limit, timestamps=True)
    return "\n".join(raw.decode(errors="replace").splitlines()[-limit:])


def container_health(settings: Settings, container: str) -> dict:
    with closing(_client(settings)) as client:
        state = resolve_container(client, container).attrs["State"]
        return {"status": state["Status"], "health": state.get("Health", {}).get("Status")}
