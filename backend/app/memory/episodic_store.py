import math
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from app.schemas.state import IncidentFingerprint


def features(title: str, templates: list[str]) -> Counter:
    tokens = Counter(re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", title.casefold()))
    # Exact Drain3 patterns get a separate feature space from alert words.
    for pattern in templates:
        tokens["template:" + pattern.casefold()] += 1
    return tokens


def cosine(left: Counter, right: Counter) -> float:
    dot = sum(value * right[key] for key, value in left.items())
    norm = math.sqrt(sum(v*v for v in left.values()) * sum(v*v for v in right.values()))
    return dot / norm if norm else 0.0


class EpisodicMemoryStore:
    def __init__(self, path: Path, mode: str = "mock"):
        self.mode = mode
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(memories)")}
            if columns and "mode" not in columns:
                # Unknown provenance: preserve legacy rows without treating them as verified live data.
                db.execute("ALTER TABLE memories RENAME TO memories_unscoped")
            db.execute("""CREATE TABLE IF NOT EXISTS memories (
                mode TEXT NOT NULL, case_id TEXT NOT NULL, service TEXT NOT NULL,
                created_at TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(mode, case_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS by_mode_service ON memories(mode, service)")

    def save(self, fingerprint: IncidentFingerprint) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # A replayed checkpoint must not reset feedback or revive a retired case.
            existing = db.execute("SELECT fingerprint FROM memories WHERE mode=? AND case_id=?",
                                  (self.mode, fingerprint.case_id)).fetchone()
            if existing:
                saved = IncidentFingerprint.model_validate_json(existing[0])
                if saved.status != "active" or saved.negative_feedback_count:
                    return
            incoming = features(fingerprint.alert_title, fingerprint.top_log_templates)
            rows = db.execute("SELECT fingerprint FROM memories WHERE mode=? AND service=? AND case_id<>?",
                              (self.mode, fingerprint.service, fingerprint.case_id)).fetchall()
            for row in rows:
                old = IncidentFingerprint.model_validate_json(row[0])
                if (old.status == "active" and old.root_cause_category != fingerprint.root_cause_category
                        and cosine(incoming, features(old.alert_title, old.top_log_templates)) >= .75):
                    old.trust_score = round(old.trust_score * .5, 4)
                    if old.trust_score < .6:
                        old.status = "demoted"
                    self._update(db, old)
            db.execute("INSERT OR REPLACE INTO memories VALUES (?,?,?,?,?)",
                       (self.mode, fingerprint.case_id, fingerprint.service, fingerprint.created_at,
                        fingerprint.model_dump_json()))

    def _update(self, db, item):
        db.execute("UPDATE memories SET fingerprint=? WHERE mode=? AND case_id=?",
                   (item.model_dump_json(), self.mode, item.case_id))

    def record_feedback(self, case_id: str, useful: bool, reason: str = "") -> IncidentFingerprint | None:
        # Free-text reasons are never injected into future model inputs.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT fingerprint FROM memories WHERE mode=? AND case_id=?",
                             (self.mode, case_id)).fetchone()
            if not row:
                return None
            item = IncidentFingerprint.model_validate_json(row[0])
            if useful:
                if item.status == "revoked":
                    return item
                item.trust_score = min(1., round(item.trust_score + .1, 4))
                if item.trust_score >= .6:
                    item.status = "active"
            else:
                item.negative_feedback_count += 1
                item.trust_score = max(0., round(item.trust_score - .35, 4))
                if item.trust_score < .3 or item.negative_feedback_count >= 2:
                    item.status = "revoked"
                elif item.trust_score < .6:
                    item.status = "demoted"
            self._update(db, item)
            return item

    def list_recent(self, limit: int = 50) -> list[IncidentFingerprint]:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT fingerprint FROM memories WHERE mode=? "
                              "ORDER BY created_at DESC, case_id LIMIT ?", (self.mode, max(0, limit)))
            return [IncidentFingerprint.model_validate_json(row[0]) for row in rows]

    def delete(self, case_id: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute("DELETE FROM memories WHERE mode=? AND case_id=?", (self.mode, case_id)).rowcount > 0

    def has_service(self, service: str) -> bool:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT 1 FROM memories WHERE mode=? AND service=? LIMIT 1",
                              (self.mode, service)).fetchone() is not None

    def search(self, service: str, alert_title: str, log_templates: list[str],
               top_k: int = 2, min_score: float = 0.45, min_trust: float = 0.4) -> list[IncidentFingerprint]:
        query = features(alert_title, log_templates)
        matches = []
        with closing(sqlite3.connect(self.path)) as db:
            for row in db.execute("SELECT fingerprint FROM memories WHERE mode=? AND service=?",
                                   (self.mode, service)):
                item = IncidentFingerprint.model_validate_json(row[0])
                if item.status == "revoked" or item.trust_score < min_trust:
                    continue
                score = cosine(query, features(item.alert_title, item.top_log_templates))
                if score >= min_score:
                    item.similarity_score = score
                    matches.append(item)
        matches.sort(key=lambda item: (-item.similarity_score * item.trust_score, item.case_id))
        return matches[:max(0, top_k)]
