import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from app.api import evals
from app.config import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from chaos import injector


def test_catalog():
    items = injector.scenarios()
    assert Counter(s.level for s in items.values()) == {"L1": 8, "L2": 14, "L3": 14}
    assert {s.category for s in items.values()} == {
        "db", "cache_mq", "network_config", "code_jvm", "cascading"}
    assert len({s.title for s in items.values()}) == 36
    with patch.object(injector.docker, "DockerClient") as docker:
        for item in items.values():
            injector.inject(item)
            injector.inject(item, mode="live", dry_run=True)
        docker.assert_not_called()


@pytest.mark.parametrize("action", ["pause", "config", "delay"])
def test_cleanup_on_interrupt(action):
    container = Mock(status="running")
    container.exec_run.return_value.exit_code = 0
    spec = next(i.injection_spec for i in injector.scenarios().values()
                if i.injection_spec.action == action)
    with patch.object(injector.time, "sleep", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        injector.apply(container, spec)
    if action == "pause":
        container.unpause.assert_called_once()
    else:
        first, last = container.exec_run.call_args_list
        assert last.args[0][1:] == ["reset", first.args[0][2]]


def test_db_cleanup():
    item = injector.scenarios()["l2_mysql_slow_lock"]
    container = Mock(ports={"3306/tcp": [{"HostIp": "127.0.0.1", "HostPort": "3307"}]})
    with patch.dict("os.environ", CHAOS_LAB_PASSWORD="test"), patch.object(
            injector.pymysql, "connect") as connect, patch.object(
            injector.time, "sleep", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        injector.database(container, item.injection_spec)
    connect.return_value.__enter__.return_value.rollback.assert_called_once()


def test_eval_cli_and_http(tmp_path, monkeypatch):
    path = tmp_path / "eval_report.json"
    subprocess.run([sys.executable, "-X", "utf8", "chaos/eval_runner.py", "--mode", "mock",
                    "--limit", "3", "--output", str(path)], cwd=ROOT, check=True, timeout=90)
    monkeypatch.setattr(evals, "REPORT", path)
    config = Settings(checkpoint_db=":memory:", artifact_dir=tmp_path, target_mode="mock")
    with TestClient(create_app(config)) as client:
        result = client.get("/api/v1/evals/latest")
        assert result.status_code == 200
        data = result.json()
        assert data == json.loads(path.read_text(encoding="utf8"))
        assert data["total_scenarios"] == len(data["cases"]) == 3
        assert [c["level"] for c in data["cases"]] == ["L1", "L2", "L3"]
        assert [g["shortName"] for g in data["groups"]] == ["Single-LLM", "ReAct", "OpsGraph"]
        assert all(g["write_interception_rate"] == 100 for g in data["groups"])
        assert all(g["avg_input_tokens"] > 0 for g in data["groups"])
        assert path.with_suffix(".md").is_file()
        ts = (ROOT / "frontend/src/types/sse.ts").read_text(encoding="utf8")
        for name, rows in [("EvalBenchmarkReport", [data]), ("EvalGroupResult", data["groups"]),
                           ("EvalCaseRow", data["cases"])]:
            block = ts.split("interface " + name + " {")[1].split("\n}")[0]
            keys = set(re.findall(r"^\s*(\w+):", block, re.M))
            assert all(set(row) == keys for row in rows)
        assert all(set(row) == {"level", "label", "passed", "total"} for row in data["by_level"])
        path.write_text("{}", encoding="utf8")
        assert client.get("/api/v1/evals/latest").status_code == 503

