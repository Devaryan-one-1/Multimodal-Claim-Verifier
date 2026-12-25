"""Checkpointed LangGraph orchestration for interpreted hybrid reviews."""
from functools import partial
from operator import or_
from typing import Annotated, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from backend.verification import pipeline as verifier
from backend.services.model_gateway import capture_calls
from backend.services.verification_errors import VerificationFailure
from backend.verification import footnote_review


MODALITIES = ("text", "table", "chart")


class ReviewState(TypedDict):
    claim: dict
    document_ids: list[str]
    prepared: NotRequired[dict]
    documents: NotRequired[list[dict]]
    catalogs: NotRequired[dict]
    records: NotRequired[dict[str, list[dict]]]
    checks: Annotated[dict[str, dict], or_]
    plan: NotRequired[dict | None]
    result: NotRequired[dict]


def retrieve(state: ReviewState):
    claim, selected = state["claim"], state["document_ids"]
    if (claim.get("claim_type") != "assertion" or claim.get("parsing_error")
            or claim.get("interpretation_status") in {"clarification_required", "question", "insufficient_evidence"}):
        raise ValueError("The prototype requires an interpreted assertion ready for evidence review.")
    prepared = state.get("prepared", {"workflow": "hybrid"})
    if prepared["workflow"] != "hybrid":
        raise ValueError("The prototype expects hybrid interpretation results.")
    documents, suggestions = verifier._bound_sources(claim, selected, prepared)
    documents = documents or verifier._documents(claim, selected)
    query = claim.get("retrieval_query") or claim["claim_text"]
    hits, catalogs = verifier._retrieve_modalities(query, documents)
    records = {kind: verifier._rank_modality(claim, query, kind, hits[kind], suggestions, catalogs, documents)
               for kind in MODALITIES}
    return {"documents": documents, "records": records, "catalogs": catalogs}


def check_evidence(state: ReviewState, *, kind: str):
    records = state["records"][kind]
    if not records:
        return {}
    outcome, findings, diagnostics = verifier._check_modality(
        state["claim"], state["document_ids"], state["documents"], kind, records, use_text_agent=True,
    )
    # The verifier isolates each agent's calls. Forward them to the worker's
    # attempt so provider errors retain their stage, request ID and retry delay.
    with capture_calls() as (calls, _):
        calls.extend(diagnostics)
    if outcome["status"] == "error":
        raise VerificationFailure(outcome["reason"], stage=outcome.get("error_stage") or "verification",
                                  pause=outcome.get("pause"))
    return {"checks": {kind: {"outcome": outcome, "findings": findings}}}


def plan_footnote(state: ReviewState):
    checks = state["checks"]
    findings = {kind: checks[kind]["findings"] for kind in MODALITIES if kind in checks}
    if all(check["outcome"]["status"] == "complete" for check in checks.values()):
        return {"plan": footnote_review.prepare(state["claim"], findings, state["catalogs"])}
    return {"plan": None}


def follow_footnote(state: ReviewState):
    plan = state["plan"]
    answers = footnote_review.check_footnote_scope(state["claim"], plan["questions"])
    return {"plan": dict(plan, answers=answers, status="answered")}


def finish_review(state: ReviewState):
    claim, documents = state["claim"], state["documents"]
    result = verifier._initial_verification_result(claim, [doc["document_id"] for doc in documents])
    result["workflow"] = "hybrid"
    if len(documents) == 1:
        result.update(document_id=documents[0]["document_id"], company_name=documents[0].get("company_name"))
    checks = state["checks"]
    completed = [kind for kind in MODALITIES if kind in checks]
    review = dict(
        counts={kind: len(state["records"][kind]) for kind in MODALITIES},
        findings={kind: checks[kind]["findings"] for kind in completed},
        outcomes={kind: checks[kind]["outcome"] for kind in completed},
        plan=state["plan"],
    )
    result = verifier._finish_modalities(claim, result, review, reporter=None, use_text_agent=True)
    return {"result": result}


def build_graph(checkpointer):
    workflow = StateGraph(ReviewState)
    workflow.add_node("retrieve", retrieve)
    workflow.add_edge(START, "retrieve")
    for kind in MODALITIES:
        workflow.add_node(kind, partial(check_evidence, kind=kind))
        workflow.add_edge("retrieve", kind)
    workflow.add_node("plan_footnote", plan_footnote)
    workflow.add_edge(list(MODALITIES), "plan_footnote")
    workflow.add_node("follow_footnote", follow_footnote)
    workflow.add_node("finish", finish_review)
    workflow.add_conditional_edges("plan_footnote", lambda state: bool(state["plan"]),
                                   {True: "follow_footnote", False: "finish"})
    workflow.add_edge("follow_footnote", "finish")
    workflow.add_edge("finish", END)
    return workflow.compile(checkpointer=checkpointer)


def local_checkpoint(checkpoint_path):
    from langgraph.checkpoint.sqlite import SqliteSaver

    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver.from_conn_string(str(checkpoint_path))


def run_review(claim, document_ids, reporter, *, prepared, open_saver, thread_id):
    config = {"configurable": {"thread_id": thread_id}}
    if reporter:
        reporter.update("Checking evidence with LangGraph", completed=3)
    with tracing_context(enabled=False), open_saver() as saver:
        graph = build_graph(saver)
        existing = graph.get_state(config)
        if "result" in existing.values and not existing.next:
            result = existing.values["result"]
        else:
            supplied = None if existing.values else {
                "claim": claim, "document_ids": document_ids, "prepared": prepared,
            }
            result = graph.invoke(supplied, config, durability="sync")["result"]
        return dict(result, runner="langgraph")
