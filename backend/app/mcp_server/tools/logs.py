from contextlib import closing

import docker

from app.config import Settings


def _client(settings: Settings) -> docker.DockerClient:
    if settings.docker_host:
        return docker.DockerClient(base_url=settings.docker_host, timeout=5)
    return docker.from_env(timeout=5)


def fetch_container_logs(settings: Settings, container: str, start: int, end: int,
                         limit: int) -> str:
    with closing(_client(settings)) as client:
        raw = client.containers.get(container).logs(
            since=start, until=end, tail=limit, timestamps=True)
    return "\n".join(raw.decode(errors="replace").splitlines()[-limit:])


def container_health(settings: Settings, container: str) -> dict:
    with closing(_client(settings)) as client:
        state = client.containers.get(container).attrs["State"]
        return {"status": state["Status"], "health": state.get("Health", {}).get("Status")}
