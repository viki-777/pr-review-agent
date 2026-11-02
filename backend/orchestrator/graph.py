"""The review StateGraph: Send-based fan-out to 4 stub specialists, joined
by an aggregator, checkpointed to Redis (design doc section 3.3/3.4)."""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from langgraph.types import interrupt

from backend.orchestrator.nodes import SPECIALISTS, aggregate, make_specialist_node
from backend.orchestrator.state import ReviewState


def _fanout(state: ReviewState) -> list[Send]:
    pending = [name for name in SPECIALISTS if state.get(f"{name}_result", {}).get("status") != "ok"]
    return [Send(name, state) for name in pending] or [Send("aggregate", state)]


def build_graph(checkpointer=None, hooks: dict | None = None, human_gate=False):
    """`hooks` is test-only instrumentation — see `nodes.make_specialist_node`."""
    g = StateGraph(ReviewState)
    for name in SPECIALISTS:
        g.add_node(name, make_specialist_node(name, hooks=hooks))
    g.add_node("aggregate", aggregate)

    g.add_conditional_edges(START, _fanout, [*SPECIALISTS, "aggregate"])
    for name in SPECIALISTS:
        g.add_edge(name, "aggregate")
    if human_gate:
        def approval(state):
            decision = interrupt({"review_id":state["review_id"],"findings":len(state.get("aggregated",[])),"blockers":state.get("review_blockers",[])})
            if decision not in ("approve","reject"):
                raise ValueError("Human decision must be approve or reject")
            return {"human_decision":decision}
        g.add_node("human_approval",approval)
        def destination(state):
            from backend.settings import get_settings
            from backend.hitl.gate import decide_route
            settings=get_settings()
            findings=state.get("aggregated",[])
            ready,_=decide_route(findings,state.get("overall_confidence"),state.get("diff",""),settings.confidence_threshold,state.get("review_blockers",[]))
            calibrated=all((f.confidence_components.get("empirical_probability") or 0)>=settings.confidence_threshold for f in findings)
            return END if settings.auto_post and ready and calibrated else "human_approval"
        g.add_conditional_edges("aggregate",destination,["human_approval",END])
        g.add_edge("human_approval",END)
    else:
        g.add_edge("aggregate", END)

    return g.compile(checkpointer=checkpointer)
