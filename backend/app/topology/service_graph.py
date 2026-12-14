"""Span dependencies point caller -> callee. Impact paths run in reverse."""
import logging
import math
from collections import defaultdict, deque
from statistics import mean

from app.schemas.state import ServiceEdge, ServiceNode, TopologyAnalysis

SLOW_MS = 200
logger = logging.getLogger(__name__)


def _tags(values):
    if isinstance(values, dict):
        return values
    tags = {}
    for item in values or []:
        value = item.get("value")
        if isinstance(value, dict):
            value = next(iter(value.values()), None)
        tags[item["key"]] = value
    return tags


def _spans(traces):
    if isinstance(traces, dict):
        traces = traces.get("data", [traces])
    for index, trace in enumerate(traces):
        if "resourceSpans" in trace:
            for resource in trace["resourceSpans"]:
                attrs = _tags(resource.get("resource", {}).get("attributes"))
                for scope in resource.get("scopeSpans", []):
                    for span in scope.get("spans", []):
                        yield span, attrs.get("service.name"), index
        else:
            for span in trace.get("spans", [trace]):
                process = trace.get("processes", {}).get(span.get("processID"), {})
                yield span, process.get("serviceName"), trace.get("traceID", index if "spans" in trace else 0)


def _observations(traces):
    for span, resource, trace in _spans(traces):
        tags = {**_tags(span.get("tags")), **_tags(span.get("attributes"))}
        service = (span.get("serviceName") or span.get("service") or tags.get("service.name")
                   or resource or span.get("process", {}).get("serviceName"))
        peer = next((tags[k] for k in ("peer.service", "db.system.name", "db.system",
                     "messaging.system", "mq.system", "server.address", "net.peer.name")
                     if tags.get(k)), None)
        if not service and not peer:
            continue
        parent = span.get("parentSpanID") or span.get("parentSpanId")
        if not parent:
            parent = next((ref.get("spanID") for ref in span.get("references", [])
                           if ref.get("refType", "CHILD_OF") == "CHILD_OF"), None)
        timestamp = span.get("startTime")
        if "startTimeUnixNano" in span:
            start = int(span["startTimeUnixNano"])
            timestamp = start // 1000
            ms = (int(span.get("endTimeUnixNano", start)) - start) / 1e6
        else:
            ms = float(span.get("duration", 0)) / 1000
        if not math.isfinite(ms) or ms < 0:
            continue
        code = span.get("status", {}).get("code", tags.get("otel.status_code"))
        http = tags.get("http.response.status_code", tags.get("http.status_code", 0))
        failed = (str(tags.get("error", span.get("error"))).lower() in {"true", "1"}
                  or str(code).upper() in {"2", "ERROR", "STATUS_CODE_ERROR"}
                  or str(http).isdigit() and int(http) >= 500)
        key = span.get("traceId") or span.get("traceID") or trace
        sid = span.get("spanId") or span.get("spanID")
        yield key, sid, parent, service or peer, peer, (ms, failed, int(timestamp) if timestamp is not None else None)


def _score(nodes, edges):
    # Transfer blame through anomalous dependencies, counting each affected caller
    # once per candidate. Sorted breadth-first traversal bounds cyclic walks.
    bases = {s: max(n.error_rate, max(0, 1 - SLOW_MS / max(1, n.p99_ms)))
             for s, n in nodes.items()}
    callers = defaultdict(dict)
    depends = set()
    for edge in edges:
        a, b = nodes[edge.source], nodes[edge.target]
        if not bases[a.service] or not bases[b.service]:
            continue
        earlier = (a.first_anomaly_ts is not None and b.first_anomaly_ts is not None
                   and b.first_anomaly_ts <= a.first_anomaly_ts)
        dominates = a.p99_ms > SLOW_MS and edge.avg_latency_ms > .6 * a.p99_ms
        callers[b.service][a.service] = .9 if earlier or dominates else .55
        depends.add(a.service)

    paths = {}
    for service, node in nodes.items():
        if not bases[service]:
            continue
        node.role = ("suspect_root" if service not in depends else
                     "propagator" if callers[service] else "victim")
        seen = {service}
        queue = deque([([service], 1.0)])
        score = bases[service]
        paths[service] = []
        while queue:
            path, weight = queue.popleft()
            end = path[-1]
            if not callers[end] and len(path) > 1:
                paths[service].append(path)
            for caller, factor in sorted(callers[end].items()):
                if caller not in seen:
                    seen.add(caller)
                    score += bases[caller] * weight * factor
                    queue.append((path + [caller], weight * factor))
        node.blame_score = round(score / (1 + score) * (1 if service not in depends else .35), 6)
    roots = [n for n in nodes.values() if n.role == "suspect_root"]
    if not roots and paths:  # A closed dependency cycle has no unique sink.
        roots = [min((nodes[k] for k in paths), key=lambda n: (-n.blame_score, n.service))]
        roots[0].role = "suspect_root"
    roots.sort(key=lambda n: (-n.blame_score, n.service))
    names = [n.service for n in roots[:3]]
    return names, [p for root in names for p in paths[root]]


def analyze_topology(traces, metrics=None) -> TopologyAnalysis:
    samples = defaultdict(list)
    links = defaultdict(list)
    rows = list(_observations(traces))
    services = {(trace, sid): name for trace, sid, _, name, _, _ in rows if sid}
    children = {(t, parent, name) for t, _, parent, name, _, _ in rows if parent}
    for trace, sid, parent, name, peer, point in rows:
        samples[name].append(point)
        caller = services.get((trace, parent))
        if caller and caller != name:
            links[caller, name].append(point)
        if peer and peer != name and (trace, sid, peer) not in children:
            samples[peer].append(point)
            links[name, peer].append(point)

    nodes = {}
    for name, points in sorted(samples.items()):
        durations = sorted(p[0] for p in points)
        first = min((ts for ms, err, ts in points if ts is not None and (err or ms > SLOW_MS)),
                    default=None)
        values = (metrics or {}).get(name, {})
        nodes[name] = ServiceNode(service=name, first_anomaly_ts=values.get("first_anomaly_ts", first),
            error_rate=values.get("error_rate", mean(p[1] for p in points)),
            p99_ms=values.get("p99_ms", durations[math.ceil(.99 * len(points))-1]))
    edges = [ServiceEdge(source=a, target=b, call_count=len(points),
                         error_rate=mean(p[1] for p in points), avg_latency_ms=mean(p[0] for p in points))
             for (a, b), points in sorted(links.items())]
    roots, paths = _score(nodes, edges)
    return TopologyAnalysis(nodes=list(nodes.values()), edges=edges, suspect_roots=roots,
                            propagation_paths=paths, summary=f"{len(nodes)} services, {len(edges)} dependencies")


def fetch_topology(client, *services: str) -> TopologyAnalysis:
    traces = []
    seen = set()
    for service in sorted(set(services)):
        try:
            for trace in client.query_otel_traces(service):
                trace_id = trace.get("traceID") or trace.get("traceId")
                if trace_id and trace_id in seen:
                    continue
                if trace_id:
                    seen.add(trace_id)
                traces.append(trace)
        except Exception as exc:
            logger.warning("Trace query unavailable (%s)", type(exc).__name__)
    try:
        return analyze_topology(traces)
    except Exception as exc:
        logger.warning("Topology unavailable (%s)", type(exc).__name__)
        return TopologyAnalysis()
