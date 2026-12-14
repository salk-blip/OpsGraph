from unittest.mock import Mock, patch

import docker
import pytest
from requests.exceptions import ReadTimeout

from app.config import Settings
from app.context.artifact_store import ArtifactStore
from app.sandbox.docker_runner import run_python_sandbox


@pytest.fixture
def args(tmp_path):
    store = ArtifactStore(tmp_path)
    return "print(1)", store.save("input"), store, Settings(target_mode="mock", docker_host="")


def test_isolation(args):
    client = Mock()
    create = client.containers.create
    container = create.return_value
    container.wait.return_value = {"StatusCode": 0}
    container.logs.side_effect = [b"1", b""]
    result = run_python_sandbox(*args, client=client)
    assert result.stdout == "1" and result.attempts == 1
    assert create.call_args.kwargs["tmpfs"] == {"/tmp": "size=32m,noexec,nosuid"}
    flags = create.call_args.kwargs
    assert flags["network_mode"] == "none"
    assert flags["mem_limit"] == "256m"
    assert flags["nano_cpus"] == 500_000_000
    assert flags["read_only"] is True
    assert flags["pids_limit"] == 64
    assert flags["user"] == "10001:10001"
    assert flags["volumes"] == {str(args[2].path(args[1])): {"bind": "/data/input", "mode": "ro"}}
    container.remove.assert_called_once_with(force=True)


def test_timeout(args):
    client = Mock()
    container = client.containers.create.return_value
    container.wait.side_effect = ReadTimeout()
    result = run_python_sandbox(*args, client=client)
    assert (result.exit_code, result.attempts) == (124, 1)
    container.wait.assert_called_once_with(timeout=10)
    container.kill.assert_called_once()
    container.remove.assert_called_once_with(force=True)


def test_retry_cap(args):
    client = Mock()
    repair = Mock(return_value="fixed")
    container = client.containers.create.return_value
    container.wait.return_value = {"StatusCode": 1}
    container.logs.side_effect = [b"", b"error"] * 4
    result = run_python_sandbox(*args, repair, client=client)
    assert (result.exit_code, result.attempts) == (1, 4)
    repair.assert_called_with("fixed", "error")
    assert repair.call_count == 3
    assert container.remove.call_count == client.containers.create.call_count == 4


def test_unavailable(args):
    with patch("docker.from_env", side_effect=docker.errors.DockerException()):
        result = run_python_sandbox(*args)
        assert result.mocked and result.attempts == 0
        args[-1].target_mode = "live"
        with pytest.raises(docker.errors.DockerException):
            run_python_sandbox(*args)
