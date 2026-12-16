import json
import math
import time
from contextlib import closing
from pathlib import Path

import httpx

from app.config import Settings
from app.observability.tracer import traced_tool
from app.context.artifact_store import ArtifactStore
from app.context.drain_compressor import compress_logs
from app.mcp_server.tools import git_diff, logs, mysql_ro, otel, prometheus

FIXTURES = Path(__file__).resolve().parents[3] / "chaos" / "fixtures"


def optional(probe, fallback):
    try:
        return probe()
    except Exception:
        return fallback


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
        if isinstance(step, str):
            raw_step = step.strip().lower().removesuffix("s")
            if raw_step.isdigit():
                step = int(raw_step)
        if not isinstance(step, int) or step < 1 or (start is not None and not 0 <= end - start <= 3600):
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
            try:
                return otel.query_otel_traces(str(self.settings.jaeger_url), service, start,
                                              end, limit, min_duration_ms, errors_only)
            except (httpx.HTTPError, OSError):
                return []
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
    def discover_capabilities(self, service: str, known_services: list[str] | None = None) -> dict:
        """Expose bounded names, never samples, connection settings or arbitrary labels."""
        known = list(dict.fromkeys([service, *(known_services or [])]))[:32]
        if self.fixture is not None:
            data = self.fixture
            containers = list(data["logs"])
            traces = [p.get("serviceName") for t in data["traces"] for p in t.get("processes", {}).values()]
            series = [(v.get("service"), v.get("__name__", k)) for k, v in data["metrics"].items()]
            mysql, git = bool(data["mysql"]), bool(data["commits"])
        else:
            def fetch(url, **params):
                response = httpx.get(url, params=params, timeout=3)
                response.raise_for_status()
                return response.json()["data"]

            def live_series():
                url = str(self.settings.prometheus_url).rstrip("/")
                def series_for(selectors):
                    return optional(lambda: fetch(url + "/api/v1/series", **{
                        "match[]": selectors, "start": self._now()-180, "limit": 512}), [])

                values = series_for([next(prometheus.selectors(s)) for s in known])
                result = [(v.get("service"), v.get("__name__")) for v in values[:512]]
                if not any(owner == service for owner, _ in result):
                    for job in list(prometheus.selectors(service))[1:]:
                        jobs = series_for([job])
                        if jobs:
                            return result + [(service, v.get("__name__")) for v in jobs[:512]]
                    # Global names are discovery hints, not samples owned by this service.
                    result.extend((None, n) for n in optional(lambda: prometheus.core_names(url, service), []))
                return result

            def docker_names():
                with closing(logs._client(self.settings)) as client:
                    return [c.name for c in client.containers.list(limit=32)]

            containers = optional(docker_names, [])
            traces = optional(lambda: list(fetch(str(self.settings.jaeger_url).rstrip("/") + "/api/services")), [])
            series = optional(live_series, [])
            mysql = bool(self.settings.mysql_host and self.settings.mysql_user and
                         self.settings.mysql_password.get_secret_value() and
                         optional(lambda: self.inspect_mysql_readonly("SHOW PROCESSLIST") is not None, False))
            git = bool(optional(lambda: self.get_git_recent_diff(1), []))

        def names(values, limit=32):
            return sorted({v for v in values if isinstance(v, str) and 0 < len(v) <= 128})[:limit]

        trace_services = names(traces)
        containers = names(containers)
        services = list(dict.fromkeys(known + trace_services + names(s for s, _ in series) + containers))[:32]
        by_service = {s: names((n for owner, n in series if owner == s), 12) for s in services}
        metrics = names(n for _, n in series) if self.fixture else prometheus.prioritize(n for _, n in series)
        return dict(available_services=services, available_containers=containers,
                    metric_names=metrics, trace_services=trace_services,
                    metrics_by_service={s: metrics for s, metrics in by_service.items() if metrics},
                    mysql_available=mysql, git_available=git)

    @traced_tool
    def gather_golden_snapshot(self, service: str, end: int | None = None) -> dict:
        end = self._now() if end is None else end
        for selector in prometheus.selectors(service):
            metrics = optional(lambda: self.query_prometheus(selector, end - 180, end), [])
            if metrics or self.fixture:
                break
        health = (self.fixture["health"].get(service, {}) if self.fixture
                  else optional(lambda: logs.container_health(self.settings, service), {}))
        commits = [{k: c[k] for k in ("sha", "timestamp", "subject")}
                   for c in optional(lambda: self.get_git_recent_diff(3), [])]
        names = sorted({m["metric"]["__name__"] for m in metrics if m.get("metric", {}).get("__name__")})
        if not self.fixture:
            names = prometheus.prioritize(names)
        if not names and not self.fixture:
            names = optional(lambda: prometheus.core_names(str(self.settings.prometheus_url), service), [])
        return dict(service=service, start=end - 180, end=end, metrics=metrics, metric_names=names[:32],
                    container_health=health, commits=commits)


    @traced_tool
    def post_fix_metrics(self, service: str) -> dict:
        if self.fixture:
            return self.fixture.get("post_fix_metrics", {})
        for selector in prometheus.selectors(service):
            metrics = {}
            for name, derived in prometheus.micrometer_queries(selector).items():
                for query in (name + selector, derived):
                    rows = self.query_prometheus(query)
                    if not rows:
                        continue
                    values = [float(row["value"][1]) for row in rows]
                    if all(math.isfinite(v) and v >= 0 for v in values):
                        metrics[name] = max(values)
                    break
            if metrics:
                return metrics
        return {}
