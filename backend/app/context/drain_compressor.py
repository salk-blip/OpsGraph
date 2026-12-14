from drain3 import TemplateMiner
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig

from app.context.artifact_store import ArtifactStore


def compress_logs(raw: str, store: ArtifactStore) -> dict:
    artifact_id = store.save(raw)
    config = TemplateMinerConfig()
    config.masking_instructions = [
        MaskingInstruction(r"(?i)\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", "UUID"),
        MaskingInstruction(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "IP"),
        MaskingInstruction(r"(?i)\b[0-9a-f]{8,}\b", "TRACE"),
        MaskingInstruction(r"\d+", "NUM"),
    ]
    # Masked request metadata makes unrelated messages look similar.
    config.drain_sim_th = 0.8
    miner = TemplateMiner(config=config)
    lines = raw.splitlines()
    cluster_samples: dict[int, str] = {}
    for line in lines:
        res = miner.add_log_message(line)
        cid = res.get("cluster_id")
        if cid is not None and cid not in cluster_samples:
            cluster_samples[cid] = line[:200]
    clusters = sorted(miner.drain.clusters, key=lambda c: -c.size)
    summary = "\n".join(f"{c.size}x {c.get_template()[:512]}" for c in clusters[:25])
    # Preserve unmasked representative lines for anomalous templates so real LLMs see exact numeric values.
    alert_samples = [
        cluster_samples[c.cluster_id]
        for c in clusters[:25]
        if c.cluster_id in cluster_samples
        and any(k in c.get_template().upper() for k in ("ERROR", "WARN", "EXCEPTION", "TIMEOUT", "FAIL", "LOCK", "QUEUE", "BACKLOG"))
    ][:6]
    return {
        "artifact_id": artifact_id, "line_count": len(lines),
        "template_count": len(clusters), "summary": summary,
        "samples": alert_samples,
        "original_chars": len(raw), "compressed_chars": len(summary),
        "reduction": 1 - len(summary) / len(raw) if raw else 0.0,
    }
