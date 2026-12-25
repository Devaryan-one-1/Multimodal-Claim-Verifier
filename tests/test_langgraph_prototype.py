"""Compare the two orchestration paths on fixed extraction and model fixtures."""
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from backend.verification import pipeline as verifier

FIXTURES = ROOT / "tests/fixtures/worker_rollout"
CASES = [json.loads(line) for line in (FIXTURES / "cases.jsonl").read_text().splitlines()]
DOC = "fixture-report"
DOCUMENT = {"document_id": DOC, "status": "ready"}
HYBRID = {"workflow": "hybrid"}


def table(id_, title, metric, value, **extra):
    return dict(id=id_, type="table", page=1, title=title, headers=["Metric", "2026"],
                rows=[[metric, str(value)]], column_map=[dict(col=1, year=2026, period="annual")],
                unit="USD millions", **extra)


def passage(id_, content, page=1, kind="text"):
    return dict(id=id_, type=kind, content=content, page=page)


def fixture(case):
    name = case["company"]
    if name == "Fern Quay":
        claimed = 173
        extracted = table("table", "Table 4. Revenue", "Revenue[1]", claimed,
                          page_context="See Note 1 on page 2 for Table 4.")
        extracted["rows"].insert(0, ["Metric (USD millions)", "2026"])
        extracted["column_map"] = [dict(col=1, year=2026, period=None, raw="2026",
                                       mapping_origin="vision_column_header")]
        records = [extracted, passage("note", "Table 4, Note 1: Retail segment only.", page=2, kind="caption")]
        expected = {"table", "note"}
    elif name == "Mill Beck":
        claimed = 137
        records = [table("table", "Table 2. Revenue", "Revenue[1]", claimed),
                   passage("note", "Table 2, Note 1: Includes all consolidated subsidiaries.", kind="footnote"),
                   table("other", "Table 3. Operating costs", "Costs[1]", 41),
                   passage("other-note", "Table 3, Note 1: Retail segment only.", kind="footnote")]
        expected = {"table", "note"}
    else:
        claimed, label, chart_value = (118, "revenue", 141) if name == "Aster Vale" else (133, "total revenue", 133)
        records = [passage("text", f"Consolidated {label} was USD 118 million in 2026."),
                   dict(id="chart", type="chart", page=2, title="Consolidated revenue",
                        x_axis={"label": "Year"}, unit="USD millions",
                        facts=[dict(category="2026", metric="revenue", display_value=str(chart_value),
                                    value=chart_value, unit="USD millions", value_source="explicit_label")])]
        expected = {"text", "chart"}
    claim = dict(claim_type="assertion", operation="level", claim_text=case["claim"],
                 claimed_literal=f"USD {claimed} million", unit="amount", end_period=2026)
    if name == "Fern Quay":
        claim.update(metric="consolidated revenue", period_type="unspecified")
    else:
        claim.update(metric="revenue", period_type="annual")
    return claim, [dict(record, document_id=DOC) for record in records], expected


@contextmanager
def simulate(records, *, before_followup=lambda: None, decline_combined_text=False):
    groups = {"text": [], "table": [], "chart": []}
    for record in records:
        kind = "text" if record["type"] in {"footnote", "caption"} else record["type"]
        groups[kind].append(dict(document_id=DOC, source_evidence_id=record["id"]))

    def read(path):
        return DOCUMENT if path.endswith("document.json") else {"evidence": records}

    def select_text(schema, prompt, *, purpose, **kwargs):
        data = json.loads(prompt)
        if purpose == "footnote_followup":
            before_followup()
            return schema(answers=[dict(index=q["index"], quote=q["passages"][-1],
                                        scope="excluded" if "Retail segment only." in q["passages"][-1] else "matches")
                                   for q in data["questions"]])
        if decline_combined_text and len(data["evidence"]) > 1:
            return schema(applicable=False, reason="The combined selection supplied no operands.", operands=[])
        source = next((item for item in data["evidence"] if item["id"] == f"{DOC}::text"), None)
        operands = [dict(name="value", evidence_id=source["id"], number_index=0)] if source else []
        return schema(applicable=bool(operands), reason="Reported annual revenue selection.", operands=operands)

    def select_table(schema, prompt, **kwargs):
        evidence = json.loads(prompt)["tables"]
        match = next((item for item in evidence if item["id"] == f"{DOC}::table"), None)
        operands = [dict(name="value", evidence_id=match["id"], row_index=0, column_index=1)] if match else []
        return schema(applicable=bool(operands), reason="Revenue row selection.", operands=operands)

    def source_labels(schema, prompt, **kwargs):
        readings = []
        for item in json.loads(prompt)["findings"]:
            wording = item["subjects"][0]["wording"].lower()
            labels = ["total revenue" if "total revenue" in wording else "revenue"]
            readings.append(SimpleNamespace(index=item["index"], scope="matches", labels=labels, scope_quote=""))
        return SimpleNamespace(readings=readings, same_meaning=True)

    with patch.object(verifier, "read", side_effect=read), patch.object(verifier, "embed_query", return_value=[1]), \
            patch.object(verifier, "search_by_modality", return_value=groups), \
            patch.object(verifier, "rerank", side_effect=lambda query, hits, **kwargs: hits), \
            patch("backend.services.model_gateway._openrouter", side_effect=AssertionError("Unexpected model call")), \
            patch("backend.services.model_gateway._gemini", side_effect=AssertionError("Unexpected model call")), \
            patch("backend.verification.agents.text.structured", side_effect=select_text), \
            patch("backend.verification.agents.table.structured", side_effect=select_table), \
            patch("backend.verification.source_conflicts.structured", side_effect=source_labels):
        yield


def first_worker(directory):
    from langgraph.checkpoint.sqlite import SqliteSaver
    from backend.verification import langgraph_review as prototype

    claim, records, _ = fixture(CASES[0])
    config = {"configurable": {"thread_id": "fern-quay-review"}}
    completed_nodes = directory / "completed-nodes"
    completed_nodes.mkdir()
    original_check = prototype.check_evidence

    def observe(state, *, kind):
        result = original_check(state, kind=kind)
        (completed_nodes / kind).touch(exist_ok=False)
        return result

    with SqliteSaver.from_conn_string(str(directory / "checkpoint.sqlite")) as saver, \
            simulate(records, before_followup=lambda: os._exit(23)), \
            patch.object(prototype, "check_evidence", observe):
        graph = prototype.build_graph(saver)
        graph.invoke({"claim": claim, "document_ids": [DOC]}, config, durability="sync")


@unittest.skipUnless(importlib.util.find_spec("langgraph"), "install requirements-langgraph.txt for the side-by-side tests")
class LangGraphPrototypeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"}))

    def test_both_runners_match_the_expected_outcomes_and_citations(self):
        from langgraph.checkpoint.sqlite import SqliteSaver
        from backend.verification.langgraph_review import build_graph

        with SqliteSaver.from_conn_string(":memory:") as saver:
            graph = build_graph(saver)
            for case in CASES:
                with self.subTest(report=case["file"]):
                    claim, records, expected = fixture(case)
                    config = {"configurable": {"thread_id": case["file"]}}
                    with simulate(records):
                        existing = verifier._verify_one(claim, [DOC], prepared=HYBRID)
                        candidate = graph.invoke({"claim": claim, "document_ids": [DOC]}, config, durability="sync")["result"]
                    expected_citations = {(r["id"], r["page"]) for r in records if r["id"] in expected}
                    for result in (existing, candidate):
                        self.assertEqual(result["status"], "complete", result)
                        self.assertEqual(result["verdict"], case["gold"], result["reason"])
                        citations = {(e["source_evidence_id"], e["page"]) for e in result["evidence"]}
                        self.assertEqual(citations, expected_citations)
                        self.assertCountEqual([page for _, page in citations],
                                              [citation["page"] for citation in case["expected_citations"]])
                        self.assertEqual((result.get("source_resolution") or {}).get("status")
                                         == "possible_source_conflict", "expected_resolution" in case)
                    for field in ("calculation", "comparison", "footnote_checks", "source_resolution"):
                        self.assertEqual(existing.get(field), candidate.get(field))

    def test_both_runners_keep_citations_when_saved_aster_vale_chart_needs_refresh(self):
        from langgraph.checkpoint.sqlite import SqliteSaver
        from backend.verification.langgraph_review import build_graph

        case = next(item for item in CASES if item["company"] == "Aster Vale")
        claim, records, _ = fixture(case)
        claim.update(metric="consolidated revenue")
        chart = next(record for record in records if record["type"] == "chart")
        chart.update(title="nsolidated revenue", unit="millions")
        for fact in chart["facts"]:
            fact.update(metric=None, series_name="nsolidated revenue", unit="millions")
        with SqliteSaver.from_conn_string(":memory:") as saver, simulate(records):
            custom = verifier._verify_one(claim, [DOC], prepared=HYBRID)
            graph = build_graph(saver)
            config = {"configurable": {"thread_id": "aster-vale-old-index"}}
            graph_result = graph.invoke({"claim": claim, "document_ids": [DOC]}, config, durability="sync")["result"]
        for result in (custom, graph_result):
            self.assertEqual(result["status"], "complete", result)
            self.assertEqual(result["verdict"], "UNKNOWN")
            self.assertTrue(result["chart_refresh_required"])
            self.assertEqual({item["page"] for item in result["evidence"]}, {1, 2})

    def test_both_runners_use_linden_wharfs_validated_passage_after_group_declines(self):
        from langgraph.checkpoint.sqlite import SqliteSaver
        from backend.verification.langgraph_review import build_graph

        records = [
            passage("summary", "Consolidated revenue was USD 186 million in 2025."),
            passage("text", "Operating income was USD 29 million in 2025.", page=2),
        ]
        records = [dict(record, document_id=DOC) for record in records]
        with SqliteSaver.from_conn_string(":memory:") as saver:
            graph = build_graph(saver)
            for amount, expected in ((24, "CONTRADICTED"), (29, "SUPPORTED")):
                with self.subTest(amount=amount), simulate(records, decline_combined_text=True):
                    claim = dict(claim_type="assertion", operation="level", metric="operating income",
                                 claim_text=f"Operating income was USD {amount} million in 2025.",
                                 claimed_literal=f"USD {amount} million", unit="amount",
                                 end_period=2025, period_type="unspecified")
                    config = {"configurable": {"thread_id": f"linden-wharf-{amount}"}}
                    custom = verifier._verify_one(claim, [DOC], prepared=HYBRID)
                    graph_result = graph.invoke({"claim": claim, "document_ids": [DOC]}, config,
                                                durability="sync")["result"]
                    for runner, result in (("custom", custom), ("langgraph", graph_result)):
                        with self.subTest(runner=runner):
                            self.assertEqual(result["status"], "complete")
                            self.assertEqual(result["verdict"], expected, result["reason"])
                            self.assertEqual(result["comparison"]["actual"], 29_000_000)
                            self.assertEqual(result["calculation"]["result_unit"], "USD")
                            self.assertEqual(result["evidence_ids"], [f"{DOC}::text"])
                            self.assertEqual([citation["page"] for citation in result["evidence"]], [2])
                            self.assertEqual(result["evidence_checks"]["text"]["verdict"], expected)

    def test_single_finding_does_not_override_conflict_failure_or_multiple_proofs(self):
        claim = {"operation": "level"}
        initial = verifier._initial_verification_result(claim, [DOC])
        proof = dict(initial, verdict="CONTRADICTED", comparison={"actual": 29_000_000},
                     evidence_ids=[f"{DOC}::text"])
        competing = dict(proof, comparison={"actual": 31_000_000}, evidence_ids=[f"{DOC}::other"])
        scenarios = (
            ("unresolved conflict", dict(initial, fused_evidence={"requires_unknown": True}), [proof]),
            ("provider error", dict(initial, status="error", reason="Provider rejected the request."), [proof]),
            ("clarification", dict(initial, status="clarification_required", verdict=""), [proof]),
            ("multiple distinct findings", initial, [proof, competing]),
        )
        for name, group, findings in scenarios:
            with self.subTest(name=name):
                state = dict(counts={"text": 2}, outcomes={"text": group},
                             findings={"text": findings}, plan=None)
                result = verifier._finish_modalities(claim, dict(initial), state, None, use_text_agent=True)
                self.assertEqual(result["status"], group["status"])
                self.assertEqual(result["verdict"], group["verdict"])
                self.assertIsNone(result["comparison"])
                self.assertEqual(result["evidence_ids"], [])

    def test_process_exits_in_footnote_and_new_runner_resumes_from_sqlite(self):
        from langgraph.checkpoint.sqlite import SqliteSaver
        from backend.verification import langgraph_review as prototype

        _, records, _ = fixture(CASES[0])
        config = {"configurable": {"thread_id": "fern-quay-review"}}
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            failure = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover",
                                      "-s", "tests", "-p", "_langgraph_worker_entry.py"],
                                     cwd=ROOT, env=dict(os.environ, LANGGRAPH_TEST_WORKER_DIR=folder),
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(failure.returncode, 23, failure.stderr)
            self.assertCountEqual([path.name for path in (directory / "completed-nodes").iterdir()],
                                  prototype.MODALITIES)
            with SqliteSaver.from_conn_string(str(directory / "checkpoint.sqlite")) as saver, \
                    simulate(records), patch.object(prototype, "retrieve", side_effect=AssertionError("Repeated retrieval")), \
                    patch.object(prototype, "check_evidence", side_effect=AssertionError("Repeated agent")), \
                    patch.object(prototype.footnote_review, "check_footnote_scope",
                                 wraps=prototype.footnote_review.check_footnote_scope) as followup:
                graph = prototype.build_graph(saver)
                self.assertEqual(graph.get_state(config).next, ("follow_footnote",))
                result = graph.invoke(None, config, durability="sync")["result"]
                self.assertEqual(result["verdict"], "UNKNOWN")
                self.assertEqual({e["page"] for e in result["evidence"]}, {1, 2})
                self.assertEqual(result["footnote_checks"][0]["scope"], "excluded")
                self.assertEqual(graph.get_state(config).next, ())
                self.assertEqual(graph.get_state(config).values["result"], result)
                followup.assert_called_once()
