"""Event-time alert grouping. A replayed alert ID is idempotent within its mode."""
import sqlite3
from collections import defaultdict, deque
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from app.schemas.state import AlertPayload, IncidentGroup, TopologyAnalysis


def _time(alert):
    dt = datetime.fromisoformat(alert.fired_at.replace("Z", "+00:00"))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _components(topology):
    neighbors = defaultdict(set)
    targets = defaultdict(set)
    for edge in topology.edges:
        neighbors[edge.source].add(edge.target)
        neighbors[edge.target].add(edge.source)
        targets[edge.source].add(edge.target)
    components = {}
    for service in neighbors:
        if service in components:
            continue
        component = {service}
        queue = deque([service])
        while queue:
            current = queue.popleft()
            for peer in neighbors[current] - component:
                component.add(peer)
                queue.append(peer)
        for peer in component:
            components[peer] = component

    # Distance to an upstream sink, including services with no error signal.
    sinks = set(neighbors) - set(targets)
    distance = dict.fromkeys(sinks, 0)
    queue = deque(sinks)
    while queue:
        service = queue.popleft()
        for peer in neighbors[service]:
            if service in targets.get(peer, ()) and peer not in distance:
                distance[peer] = distance[service] + 1
                queue.append(peer)
    return components, distance


class StormCorrelator:
    def __init__(self, db_path: Path, target_mode: str = "mock", window_seconds: int = 60):
        if window_seconds <= 0:
            raise ValueError("Window must be positive")
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.mode = target_mode
        self.window = window_seconds
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS incident_groups(
                    mode TEXT, id TEXT, first REAL, last REAL, payload TEXT, PRIMARY KEY(mode,id));
                CREATE INDEX IF NOT EXISTS window_end ON incident_groups(mode,last);
                CREATE TABLE IF NOT EXISTS deliveries(
                    mode TEXT, alert_id TEXT, group_id TEXT, PRIMARY KEY(mode,alert_id));
            """)

    def ingest(self, alerts: list[AlertPayload], topology: TopologyAnalysis | None = None) -> list[IncidentGroup]:
        topology = topology or TopologyAnalysis()
        components, distance = _components(topology)
        roots = {name: i for i, name in enumerate(topology.suspect_roots)}

        def priority(alert):
            return (roots.get(alert.service, len(roots)), distance.get(alert.service, 0),
                    _time(alert), alert.alert_id)

        touched = set()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for alert in sorted(alerts, key=lambda a: (_time(a), a.alert_id)):
                existing = db.execute("SELECT group_id FROM deliveries WHERE mode=? AND alert_id=?",
                                      (self.mode, alert.alert_id)).fetchone()
                if existing:
                    touched.add(existing[0])
                    continue
                ts = _time(alert)
                component = components.get(alert.service, {alert.service})
                candidates = db.execute(
                    "SELECT payload FROM incident_groups WHERE mode=? AND last>=? AND first<=? ORDER BY first,id",
                    (self.mode, ts-self.window, ts+self.window))
                matches = []
                for row in candidates:
                    candidate = IncidentGroup.model_validate_json(row[0])
                    if not component.isdisjoint(candidate.affected_services):
                        matches.append(candidate)
                group_id = matches[0].group_id if matches else uuid4().hex
                members = [alert]
                for group in matches:
                    members.extend([group.primary_alert, *group.correlated_alerts])
                    if group.group_id != group_id:  # Late event bridges two windows.
                        db.execute("UPDATE deliveries SET group_id=? WHERE mode=? AND group_id=?",
                                   (group_id, self.mode, group.group_id))
                        db.execute("DELETE FROM incident_groups WHERE mode=? AND id=?", (self.mode, group.group_id))
                        touched.discard(group.group_id)
                members.sort(key=lambda a: (_time(a), a.alert_id))
                first, last = _time(members[0]), _time(members[-1])
                primary = min(members, key=priority)
                merged = IncidentGroup(group_id=group_id, primary_alert=primary,
                    correlated_alerts=[a for a in members if a.alert_id != primary.alert_id],
                    affected_services=sorted({a.service for a in members}), raw_alert_count=len(members),
                    noise_reduction_ratio=1 - 1/len(members), created_at=_iso(first),
                    window_expires_at=_iso(last+self.window))
                db.execute("INSERT OR REPLACE INTO incident_groups VALUES(?,?,?,?,?)",
                           (self.mode, group_id, first, last, merged.model_dump_json()))
                db.execute("INSERT INTO deliveries VALUES(?,?,?)", (self.mode, alert.alert_id, group_id))
                touched.add(group_id)
            groups = [IncidentGroup.model_validate_json(db.execute(
                "SELECT payload FROM incident_groups WHERE mode=? AND id=?", (self.mode, key)).fetchone()[0])
                for key in touched]
        return sorted(groups, key=lambda g: (g.created_at, g.primary_alert.alert_id))

    def list_recent(self, limit: int = 50) -> list[IncidentGroup]:
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT payload FROM incident_groups WHERE mode=? ORDER BY last DESC,id LIMIT ?",
                              (self.mode, limit))
            return [IncidentGroup.model_validate_json(row[0]) for row in rows]
