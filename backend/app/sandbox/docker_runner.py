from collections.abc import Callable
from dataclasses import dataclass

import docker
from requests.exceptions import ConnectionError, Timeout

from app.config import Settings
from app.context.artifact_store import ArtifactStore


@dataclass(frozen=True)
class Result:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    mocked: bool = False
    attempts: int = 0


def run_python_sandbox(code: str, artifact_id: str, store: ArtifactStore,
                       settings: Settings, repair: Callable[[str, str], str] | None = None,
                       *, client: docker.DockerClient | None = None) -> Result:
    path = store.path(artifact_id)
    owned = client is None
    try:
        if client is None:
            client = (docker.DockerClient(base_url=settings.docker_host, timeout=10)
                      if settings.docker_host else docker.from_env(timeout=10))
            client.ping()
    except (docker.errors.DockerException, OSError):
        if client is not None:
            client.close()
        if settings.target_mode == "mock":
            return Result(125, stderr="Docker unavailable; code skipped", mocked=True)
        raise

    try:
        for attempt in range(4):
            container = client.containers.create(
                settings.sandbox_image, command=["python", "-I", "-B", "-c", code],
                tmpfs={"/tmp": "size=32m,noexec,nosuid"},
                network_mode="none", mem_limit="256m", nano_cpus=500_000_000,
                read_only=True, pids_limit=64, user="10001:10001", cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                volumes={str(path): {"bind": "/data/input", "mode": "ro"}},
            )
            try:
                container.start()
                try:
                    status = container.wait(timeout=10)["StatusCode"]
                except (Timeout, TimeoutError, ConnectionError):
                    container.kill()
                    return Result(124, attempts=attempt + 1, stderr="Sandbox timed out after 10s")
                result = Result(status, container.logs(stderr=False, tail=100).decode(errors="replace"),
                                container.logs(stdout=False, tail=100).decode(errors="replace"), attempts=attempt + 1)
            finally:
                container.remove(force=True)
            if not status or not result.stderr or repair is None or attempt == 3:
                return result
            code = repair(code, result.stderr)
    finally:
        if owned:
            client.close()
