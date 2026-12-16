"""Structural checks over observed data only. No model calls or fixture access."""
import json
import re

from app.schemas.state import AIOpsState, IncidentFingerprint, RCAReport


SECONDARY = re.compile(
    r"\b504\b|breaker[ _-]+open|proxy timeout|"
    r"retr(?:y|ies).{0,40}(?:storm|queue.{0,20}(?:full|saturat|exhaust))|"
    r"backlog.{0,60}(?:pool|consumer|callback).{0,30}(?:exhaust|saturat|blocked)|"
    r"pool.{0,20}(?:exhaust|saturat).{0,40}(?:upstream|downstream|gateway|blocked)|"
    r"重试风暴|重试队列.{0,8}(?:打满|耗尽)|熔断器打开|积压.{0,30}池.{0,8}(?:耗尽|饱和)",
    re.I,
)


def verify_rca_report(report: RCAReport, state: AIOpsState) -> list[str]:
    errors = []
    board = {e.id: e for e in state["evidence_board"]}
    ids = set(report.cited_evidence_ids)
    if not ids or not ids <= board.keys():
        errors.append("cited_evidence_ids must be nonempty and use only valid_ids.")
    for index, claim in enumerate(report.evidence_claims):
        if not claim.claim.strip() or not claim.supporting_evidence or not set(claim.supporting_evidence) <= ids:
            errors.append(f"Claim {index+1} needs text and supporting_evidence from cited_evidence_ids.")
    if report.status != "confirmed":
        return errors

    domain, impact = report.root_cause_domain, report.impact_type
    if domain and impact:
        if impact == "cascading" and report.root_cause_category != "cascading":
            errors.append("Cascading impact requires root_cause_category=cascading.")
        if impact == "isolated" and domain != "unknown" and report.root_cause_category != domain:
            errors.append("For isolated impact root_cause_category must match root_cause_domain.")

    cited = [board[k] for k in ids if k in board]
    if report.root_service is not None and not observed_service(report.root_service, state, cited):
        errors.append("root_service must be a service observed in inventory, alerts, topology or cited evidence.")

    if impact == "cascading" or report.root_cause_category == "cascading":
        storm, propagation = propagation_signals(state)
        if not (storm or propagation or any(SECONDARY.search(e.summary) for e in cited)):
            errors.append("No multi-layer propagation, alert storm or cited secondary failure. "
                          "Use isolated and the source domain for a direct dependency error.")
    return errors


def propagation_signals(state: AIOpsState) -> tuple[bool, bool]:
    alerts = state.get("correlated_alerts", [])
    services = {a.service for a in alerts}
    if state.get("alert"):
        services.add(state["alert"].service)
    topology = state.get("topology")
    storm = len(alerts) >= 2 and len(services) >= 2
    propagation = bool(topology and (
        any(len(set(path)) >= 3 for path in topology.propagation_paths)
        or (len({n.service for n in topology.nodes}) >= 3
            and {"suspect_root", "propagator", "victim"} <= {n.role for n in topology.nodes})))
    return storm, propagation


def observed_service(name, state, evidence):
    root = name.strip().casefold()
    snap = state.get("initial_snapshot", {})
    caps = snap.get("capabilities", {})
    observed = set(snap.get("known_services", []))
    observed.update(caps.get("available_services", []), caps.get("available_containers", []))
    if state.get("alert"):
        observed.add(state["alert"].service)
    observed.update(a.service for a in state.get("correlated_alerts", []))
    if state.get("topology"):
        observed.update(n.service for n in state["topology"].nodes)
    pattern = re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(root) + r"(?![A-Za-z0-9_-]|\.\w)", re.I)
    return bool(root and (root in {s.casefold() for s in observed} or any(
        pattern.search(e.summary) or pattern.search(json.dumps(e.key_metrics, ensure_ascii=False))
        for e in evidence)))


def check_memory_conflicts(memories: list[IncidentFingerprint], state: AIOpsState) -> list[str]:
    if not memories:
        return []
    topology = state.get("topology")
    evidence = state.get("evidence_board", [])
    direct = bool(topology and (len({n.service for n in topology.nodes}) == 2 or
                                any(len(set(path)) == 2 for path in topology.propagation_paths)))
    fresh = direct or evidence or state.get("initial_snapshot", {}).get("capabilities") or (topology and topology.nodes)
    isolated = direct and not any(propagation_signals(state)) and not any(SECONDARY.search(e.summary) for e in evidence)
    warnings = []
    for item in memories:
        if isolated and (item.root_cause_category == "cascading" or item.impact_type == "cascading"):
            warnings.append("Historical cascade conflicts with a direct dependency and no secondary failure.")
        if fresh and item.root_service and not observed_service(item.root_service, state, evidence):
            warnings.append("Historical root service absent from fresh observations.")
        if item.status != "active" or item.trust_score < .7:
            warnings.append("Low-trust or demoted memory. Rely only on fresh evidence.")
    return warnings
