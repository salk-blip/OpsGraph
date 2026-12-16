"""One supervisor dispatches one domain-scoped action per critic turn."""
import re
from pathlib import PurePosixPath
from types import MappingProxyType

from app.graph.nodes import Nodes, context, emit, exhausted
from app.schemas.state import PatchProposal

ALLOWED_TOOLS = MappingProxyType({
    "telemetry_agent": frozenset({"query_prometheus", "query_otel_traces",
                                  "fetch_container_logs", "run_python_sandbox"}),
    "data_infra_agent": frozenset({"inspect_mysql_readonly", "query_prometheus", "fetch_container_logs"}),
    "code_fix_agent": frozenset({"get_git_recent_diff", "fetch_container_logs"}),
})


def propose_patch(commits: list[dict], observations: str) -> PatchProposal | None:
    """Invert a single observed regression hunk in memory. Never open the target."""
    for commit in commits:
        sha = commit.get("sha", "")
        if not re.fullmatch(r"[a-fA-F0-9]{7,64}", sha):
            continue
        for section in re.split(r"(?m)^diff --git ", commit.get("diff", "")):
            header = re.search(r"(?m)^--- a/(.+)\n\+\+\+ b/\1\n@@ -([\d,]+) \+([\d,]+) @@[^\n]*\n", section)
            if not header:
                continue
            target, old, new = header.groups()
            path = PurePosixPath(target)
            if (not re.fullmatch(r"[\w./-]+", target) or path.is_absolute() or ".." in path.parts
                    or not path.suffix or path.stem not in observations):
                continue
            hunk = section[header.end():].split("\n@@ ", 1)[0].splitlines()
            # Only revert an isolated replacement, not unrelated edits in the same file.
            removed = [line[1:] for line in hunk if line.startswith("-")]
            added = [line[1:] for line in hunk if line.startswith("+")]
            if len(removed) != 1 or len(added) != 1 or len(hunk) > 40:
                continue
            if not any(word in observations for word in re.findall(r"\b\w{3,}\b", added[0])):
                continue
            if any(not line.startswith((" ", "+", "-")) for line in hunk):
                continue
            if hunk.index("+" + added[0]) != hunk.index("-" + removed[0]) + 1:
                continue
            lines = [f"--- a/{target}", f"+++ b/{target}", f"@@ -{new} +{old} @@"]
            for line in hunk:
                if line.startswith("-"):
                    lines.extend(["-" + added[0], "+" + removed[0]])
                elif line.startswith(" "):
                    lines.append(line)
            return PatchProposal(
                target_file=target, commit_sha=sha, read_only_proposal=True,
                summary=f"Review reversal of the observed change in {path.name} ({sha[:8]}).",
                unified_diff="\n".join(lines) + "\n",
                suggested_test=("Submit orders with and without a coupon; verify no NPE and correct totals."
                                if "coupon" in added[0] else
                                f"Reproduce the failing request in {path.stem} and check the normal path."))
    return None


class MultiAgentNodes(Nodes):
    specialist_tools = ALLOWED_TOOLS

    def supervisor_node(self, state):
        if exhausted(state):
            return {"active_specialist": None}
        topology = state.get("topology")
        task = self.router.ask("delegate", dict(
            **context(state), snapshot=state["initial_snapshot"],
            topology=topology.model_dump() if topology else {},
            correlated_alerts=[a.model_dump() for a in state.get("correlated_alerts", [])],
            history=[r.model_dump() for r in state["tool_history"]],
            specialists={k: sorted(v) for k, v in ALLOWED_TOOLS.items()}))
        if exhausted(state, self.router.used):
            return {"active_specialist": None}
        emit("agent_delegated", specialist=task.specialist, reason=task.reason,
             allowed_tools=sorted(ALLOWED_TOOLS[task.specialist]))
        return dict(active_specialist=task.specialist, delegation_reason=task.reason,
                    pending_tool_calls=[])

    def _specialist(self, state, agent):
        if exhausted(state):
            return {"raw_tool_outputs": []}
        topology = state.get("topology")
        action = self.router.ask("specialist", dict(
            snapshot=state["initial_snapshot"], topology=topology.model_dump() if topology else {},
            **context(state), specialist=agent, reason=state["delegation_reason"],
            allowed_tools=sorted(ALLOWED_TOOLS[agent]),
            history=[r.model_dump() for r in state["tool_history"]]))
        if exhausted(state, self.router.used):
            return {"raw_tool_outputs": []}
        hypothesis = action.hypothesis
        hypothesis.status = "investigating"
        hypotheses = [hypothesis] + [h for h in state["hypotheses"] if h.id != hypothesis.id]
        emit("hypotheses_updated", hypotheses=hypotheses)
        result = self.execute_specialist(state, agent, action.tool_name, action.args)
        result.update(hypotheses=hypotheses, active_hypothesis_id=hypothesis.id)
        return result

    def execute_specialist(self, state, agent, name, args):
        call = {"tool_name": name, "args": args}
        scoped = dict(state, pending_tool_calls=[call])
        return super().executor_node(scoped, agent=agent,
                                     patch_builder=propose_patch if agent == "code_fix_agent" else None)

    def telemetry_agent_node(self, state):
        return self._specialist(state, "telemetry_agent")

    def data_infra_agent_node(self, state):
        return self._specialist(state, "data_infra_agent")

    def code_fix_agent_node(self, state):
        return self._specialist(state, "code_fix_agent")

