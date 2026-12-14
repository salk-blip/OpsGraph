import pytest

from app.context.artifact_store import ArtifactStore
from app.context.drain_compressor import compress_logs


def test_compression(tmp_path):
    raw = "\n".join(f"{['WARN slow query', 'ERROR timeout', 'INFO completed'][i%3]} "
                    f"order={i} latency={i%701}ms" for i in range(5000))
    stats = compress_logs(raw, ArtifactStore(tmp_path))
    assert stats["line_count"] == 5000
    assert 1 <= stats["template_count"] <= 25
    assert stats["reduction"] == 1 - len(stats["summary"]) / len(raw) > .80
    assert ArtifactStore(tmp_path).load(stats["artifact_id"]) == raw.encode()


def test_invalid_id(tmp_path):
    with pytest.raises(ValueError):
        ArtifactStore(tmp_path).load("../secret")


def test_random_ids(tmp_path):
    from uuid import uuid4

    raw = "\n".join(f"WARN trace={uuid4().hex} request={uuid4()} peer=10.2.3.{i%255}"
                    for i in range(1000))
    stats = compress_logs(raw, ArtifactStore(tmp_path))
    assert stats["template_count"] == 1 and stats["reduction"] > .8
    assert all(mask in stats["summary"] for mask in ("UUID", "TRACE", "IP"))
