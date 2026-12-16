import time
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import StateGraph, START, END

from app.graph.edges import next_check, after_report, after_approval, after_verification
from app.graph.nodes import Nodes, emit
from app.graph.multi_agent import ALLOWED_TOOLS, MultiAgentNodes
from app.llm.router import Router
from app.observability.tracer import OpsTracer
from app.mcp_server.client import MCPClient
from app.schemas.state import AIOpsState, AlertPayload


def checkpoint_serializer():
    models = ("AlertPayload", "Hypothesis", "EvidenceItem", "ToolCallRecord",
              "RCAReport", "EvidenceClaim", "CausalEdge", "RemediationAction", "IncidentFingerprint", "PostFixVerification",
              "ServiceNode", "ServiceEdge", "TopologyAnalysis", "IncidentGroup", "PatchProposal")
    return JsonPlusSerializer(allowed_msgpack_modules=[("app.schemas.state", m) for m in models])


def initial_state(alert: AlertPayload, thread_id, settings) -> AIOpsState:
    return AIOpsState(thread_id=thread_id, alert=alert, initial_snapshot={}, hypotheses=[],
                      active_hypothesis_id=None, pending_tool_calls=[], raw_tool_outputs=[],
                      evidence_board=[], tool_history=[], critic_verdict="continue", critic_feedback="",
                      hallucination_retries=0, step_count=0, max_steps=settings.max_steps,
                      token_used=0, token_budget=settings.token_budget,
                      deadline_ts=time.time()+settings.deadline_seconds,
                      rca_report=None, approval_decision=None, recalled_memories=[], log_templates=[],
                      post_fix_verification=None, semantic_history_start=0, reverify_reentries=0,
                      scenario_id=settings.mock_scenario if settings.target_mode == "mock" else None,
                      graph_mode=settings.graph_mode, topology=None, correlated_alerts=[],
                      resolved_graph_mode="multi_agent" if settings.graph_mode == "multi_agent" else "single",
                      routing_reason="",
                      incident_group=None, patch_proposal=None, active_specialist=None, delegation_reason="",
                      trace_id=uuid4().hex, trace_url=None, cost_usd=0.0)


def build_graph(settings, checkpointer=None, router=None, client=None, tracer=None):
    tracer = tracer or OpsTracer(settings)
    multi = settings.graph_mode != "single"
    single = settings.graph_mode != "multi_agent"
    implementation = MultiAgentNodes if multi else Nodes
    nodes = implementation(client or MCPClient(settings), router or Router(settings))
    graph = StateGraph(AIOpsState)

    def wrap(name):
        def run(state):
            emit("node_start", node=name, token_used=state["token_used"])
            nodes.router.used = 0
            update = {}
            agent = None
            if multi:
                if name in ALLOWED_TOOLS or name == "supervisor":
                    agent = name
                elif name == "compactor":
                    agent = state.get("active_specialist")
            with tracer.node(name, state, update, agent_name=agent):
                update.update(getattr(nodes, name + "_node")(state))
            update["token_used"] = state["token_used"] + nodes.router.used
            return update
        return run

    def branch(state):
        return "supervisor" if state.get("resolved_graph_mode", settings.graph_mode) == "multi_agent" else "planner"

    def after_critic(state):
        target = next_check(state)
        if target in ("planner", "executor") and branch(state) == "supervisor":
            return "supervisor"
        return target

    def after_check(state):
        target = after_verification(state)
        return branch(state) if target == "planner" else target

    order = ["triage", "compactor", "critic_verifier", "rca_report", "remediation_approval",
             "post_fix_verify", "memory_commit"]
    if single:
        order.extend(["planner", "executor"])
    if multi:
        order.extend(["supervisor", *ALLOWED_TOOLS])
    for name in order:
        graph.add_node(name, wrap(name))
    graph.add_edge(START, "triage")
    graph.add_conditional_edges("triage", branch)
    if single:
        graph.add_edge("planner", "executor")
        graph.add_edge("executor", "compactor")
    if multi:
        graph.add_conditional_edges("supervisor", lambda s: s["active_specialist"] or "critic_verifier")
        for agent in ALLOWED_TOOLS:
            graph.add_edge(agent, "compactor")
    graph.add_edge("compactor", "critic_verifier")
    graph.add_conditional_edges("critic_verifier", after_critic)
    graph.add_conditional_edges("rca_report", after_report)
    graph.add_conditional_edges("remediation_approval", after_approval)
    graph.add_conditional_edges("post_fix_verify", after_check)
    graph.add_edge("memory_commit", END)
    return graph.compile(checkpointer=checkpointer or MemorySaver(serde=checkpoint_serializer()))
