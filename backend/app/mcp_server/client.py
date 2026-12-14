import json
import math
import time
from pathlib import Path

from app.config import Settings
from app.observability.tracer import traced_tool
from app.context.artifact_store import ArtifactStore
from app.context.drain_compressor import compress_logs
from app.mcp_server.tools import git_diff, logs, mysql_ro, otel, prometheus

FIXTURES = Path(__file__).resolve().parents[3] / "chaos" / "fixtures"


class MCPClient:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or Settings()
        self.store = ArtifactStore(self.settings.artifact_dir)
        self.fixture = None
        if self.settings.target_mode == "mock":
            path = FIXTURES / f"{self.settings.mock_scenario}.json"
            self.fixture = json.loads(path.read_text(encoding="utf-8-sig"))

    def _now(self) -> int:
        return self.fixture["end"] if self.fixture else int(time.time())

    @traced_tool
    def query_prometheus(self, query: str, start: int | None = None,
                         end: int | None = None, step: int = 15) -> list:
        """PromQL at end or over a range of up to 3600 seconds. Times are Unix seconds."""
        end = self._now() if end is None else end
        if step < 1 or (start is not None and not 0 <= end - start <= 3600):
            raise ValueError("Invalid Prometheus range or step")
        if not self.fixture:
            return prometheus.query_prometheus(str(self.settings.prometheus_url),
                                               query, start, end, step)
        result = []
        for name, series in self.fixture["metrics"].items():
            if query not in (name, name + '{service="' + series["service"] + '"}',
                             '{service="' + series["service"] + '"}'):
                continue
            points = [p for p in series["values"] if p[0] <= end]
            metric = {"__name__": name, "service": series["service"]}
            if start is None:
                if points:
                    result.append(dict(metric=metric, value=points[-1]))
            else:
                values = [p for p in points if p[0] >= start and (p[0]-start) % step == 0]
                if values:
                    result.append(dict(metric=metric, values=values))
        return result

    @traced_tool
    def query_otel_traces(self, service: str, start: int | None = None,
                          end: int | None = None, limit: int = 20,
                          min_duration_ms: int = 0, errors_only: bool = False) -> list:
        """Fetch Jaeger span trees by service and Unix seconds, up to 20 traces."""
        end = self._now() if end is None else end
        start = end - 180 if start is None else start
        if start > end or not 1 <= limit <= 20 or min_duration_ms < 0:
            raise ValueError("Invalid trace filters")
        if not self.fixture:
            return otel.query_otel_traces(str(self.settings.jaeger_url), service, start,
                                          end, limit, min_duration_ms, errors_only)
        return [t for t in self.fixture["traces"] if any(
            t["processes"][s["processID"]]["serviceName"] == service
            and start * 1e6 <= s["startTime"] <= end * 1e6
            and s["duration"] >= min_duration_ms * 1000
            and (not errors_only or any(tag["key"] == "error" and tag["value"]
                                        for tag in s["tags"]))
            for s in t["spans"])][:limit]

    @traced_tool
    def fetch_container_logs(self, container: str, start: int | None = None,
                             end: int | None = None, limit: int = 10000) -> dict:
        """Compress the latest container lines in a Unix time window and archive raw logs."""
        end = self._now() if end is None else end
        start = end - 180 if start is None else start
        if start > end or not 1 <= limit <= 10000:
            raise ValueError("Invalid log window or limit")
        if self.fixture:
            lines = [line for ts, line in self.fixture["logs"].get(container, [])
                     if start <= ts <= end]
            raw = "\n".join(lines[-limit:])
        else:
            raw = logs.fetch_container_logs(self.settings, container, start, end, limit)
        return compress_logs(raw, self.store)

    @traced_tool
    def inspect_mysql_readonly(self, sql: str) -> list:
        """Execute one whitelisted diagnostic query with read-only credentials."""
        sql = mysql_ro.validate_sql(sql)
        if self.fixture:
            key = " ".join(sql.lower().split())
            if key not in self.fixture["mysql"]:
                raise ValueError("Query not recorded in this scenario")
            return self.fixture["mysql"][key]
        return mysql_ro.inspect_mysql_readonly(sql, self.settings)

    @traced_tool
    def get_git_recent_diff(self, limit: int = 3) -> list:
        """Read up to ten recent commits and their patches."""
        if not 1 <= limit <= 10:
            raise ValueError("Invalid commit limit")
        if self.fixture:
            return self.fixture["commits"][:limit]
        return git_diff.get_git_recent_diff(self.settings.git_repo, limit)

    @traced_tool
    def gather_golden_snapshot(self, service: str, end: int | None = None) -> dict:
        end = self._now() if end is None else end
        selector = '{service=' + json.dumps(service) + '}'
        metrics = self.query_prometheus(selector, end - 180, end)
        health = (self.fixture["health"][service] if self.fixture
                  else logs.container_health(self.settings, service))
        commits = [{k: c[k] for k in ("sha", "timestamp", "subject")}
                   for c in self.get_git_recent_diff(3)]
        return dict(service=service, start=end - 180, end=end, metrics=metrics,
                    container_health=health, commits=commits)


    @traced_tool
    def post_fix_metrics(self, service: str) -> dict:
        if self.fixture:
            return self.fixture.get("post_fix_metrics", {})
        selector = '{service=' + json.dumps(service) + '}'
        metrics = {}
        for name in ("http_p99_ms", "error_rate"):
            rows = self.query_prometheus(name + selector)
            if rows:
                values = [float(row["value"][1]) for row in rows]
                if all(math.isfinite(v) and v >= 0 for v in values):
                    metrics[name] = max(values)
        return metrics
