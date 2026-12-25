"""Evaluate new synthetic PDF reports with local retrieval and optional free model calls."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

REPORTS = {
    "silver-fen": ("Silver Fen", {"consolidated revenue": 214, "operating income": 41}),
    "linden-wharf": ("Linden Wharf", {"consolidated revenue": 186, "operating income": 29}),
}
# Report, metric, claimed amount in USD millions, independently assigned label.
CLAIMS = (
    ("silver-fen", "consolidated revenue", 214, "SUPPORTED"),
    ("linden-wharf", "operating income", 24, "CONTRADICTED"),
    ("silver-fen", "operating income", 42, "CONTRADICTED"),
    ("linden-wharf", "operating income", 29, "SUPPORTED"),
    ("silver-fen", "capital expenditure", 31, "UNKNOWN"),
    ("linden-wharf", "capital expenditure", 27, "UNKNOWN"),
)
METRICS = "|".join(metric for metric in (*REPORTS["silver-fen"][1], "capital expenditure"))


def make_report(company, figures):
    import pymupdf

    with pymupdf.open() as document:
        document.set_metadata({"title": f"{company} Annual Report"})
        for metric, value in figures.items():
            page = document.new_page()
            page.insert_text((54, 64), f"{company} Annual Report", fontsize=16)
            page.insert_text((54, 108), f"{metric.capitalize()} was USD {value} million in 2025.", fontsize=12)
            page.insert_text((54, 142), "The annual statement covers the company's consolidated operations.", fontsize=12)
        return document.tobytes()


def local_embeddings(_, texts, task_type, reporter=None):
    # Use deterministic token features for real Chroma storage and retrieval.
    from backend.retrieval.embeddings import DIMENSIONS

    vectors = []
    for value in [texts] if isinstance(texts, str) else texts:
        features = [0.0] * DIMENSIONS
        for word in re.findall(r"\w+", value.lower()):
            bucket = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest()) % DIMENSIONS
            features[bucket] += 1.0
        vectors.append(SimpleNamespace(values=features))
    return SimpleNamespace(embeddings=vectors)


def interpretation_reply(schema, prompt, **kwargs):
    request = json.loads(prompt)
    metric, amount = re.search(rf"({METRICS}) was (USD \d+ million)", request["claim"], re.I).groups()
    source = next(item for item in request["evidence"] if item["periods"])
    end = next(key for key, period in source["periods"].items() if period["year"] == 2025)
    atom = dict(metric=metric.lower(), denominator_metric=None, literal=amount, operation="level", unit="amount",
                start=None, end=end, sources=[source["id"]], direction="flat", comparison="equal",
                negated=False, approximate=False)
    return schema.model_validate(dict(status="ready", atoms=[atom], clarification=None, options=[]))


def text_reply(schema, prompt, **kwargs):
    request = json.loads(prompt)
    metric = request["claim"]["metric"].lower()
    for source in request["evidence"]:
        if metric in source["content"].lower() and source.get("numbers"):
            operand = dict(name="value", evidence_id=source["id"], number_index=source["numbers"][0]["index"])
            return schema(applicable=True, reason="Numeric address in the report.", operands=[operand])
    return schema(applicable=False, reason="The report does not state the requested metric.", operands=[])


def review(claim, phase, index, live, runner):
    from backend.verification.pipeline import _verify_one, prepare_verification
    from backend.services.model_gateway import capture_calls

    doc_id, metric, amount, gold = claim
    figures = REPORTS[doc_id][1]
    actual = figures.get(metric)
    expected_page = list(figures).index(metric) + 1 if actual is not None else None
    wording = f"{metric.capitalize()} was USD {amount} million in 2025."
    hybrid_runner = None
    if runner == "langgraph":
        from backend.verification.langgraph_review import local_checkpoint, run_review

        hybrid_runner = partial(run_review, open_saver=lambda: local_checkpoint(Path("checkpoints/reviews.sqlite")),
                                thread_id=f"{phase}-{index}")
    started = time.perf_counter()
    with capture_calls() as (calls, _):
        atoms, prepared = prepare_verification(wording, [doc_id])
        if len(atoms) != 1:
            return dict(id=index, phase=phase, gold=gold, status="error", error_stage="claim_shape",
                        model_calls=len(calls), latency_seconds=round(time.perf_counter() - started, 3))
        outcome = _verify_one(atoms[0], [doc_id], prepared=prepared, hybrid_runner=hybrid_runner)
    row = dict(id=index, phase=phase, gold=gold, status=outcome["status"],
               model_calls=sum(call.get("status") != "cooldown" for call in calls) if live else 0,
               latency_seconds=round(time.perf_counter() - started, 3))
    if outcome["status"] != "complete":
        row.update(error_stage=outcome.get("error_stage"), error_kind=outcome.get("error_kind"),
                   provider_statuses=[call["http_status"] for call in calls if call.get("http_status") is not None])
        return row

    citations = outcome.get("evidence", [])
    matched = [item for item in citations if item.get("document_id") == doc_id
               and item.get("page") == expected_page and metric in (item.get("content") or "").lower()
               and f"USD {actual} million" in (item.get("content") or "")]
    correct = int(bool(matched))
    row.update(predicted=outcome["verdict"], citations_correct=correct,
               citations_checked=int(expected_page is not None) + len(citations) - correct)
    if actual is not None:
        calc = outcome.get("calculation") or {}
        row.update(actual=calc.get("value"), expected_actual=actual * 1_000_000,
                   actual_correct=calc.get("value") == actual * 1_000_000 and calc.get("result_unit") == "USD")
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, help="A new directory for generated PDFs, indexes, and results.")
    parser.add_argument("--runner", choices=("custom", "langgraph"), default="custom")
    parser.add_argument("--live", action="store_true", help="Try one paired claim using only a free OpenRouter model.")
    args = parser.parse_args()
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=False)
    os.chdir(directory)
    os.environ.update(CUSTOMER_STORAGE="local", PYTHON_DOTENV_DISABLED="1",
                      HF_HUB_OFFLINE="1", CLAIM_VERIFIER_LOG_DIR=str(directory / "logs"))

    from dotenv import dotenv_values
    from backend.verification.agents import text
    from backend.evaluation.benchmark import score
    from backend.pipelines import document_pipeline
    from backend.verification import pipeline as verification_pipeline
    from backend.retrieval import embeddings, vector_store
    from backend.services import model_gateway
    from backend.verification import evidence_interpreter

    model = model_gateway.INTERPRETATION_MODEL
    model_gateway.configure(model_gateway.ModelConfig("openrouter", model, model, model, timeout_seconds=45))
    network_calls = 0
    original_post = model_gateway.httpx.post

    def free_post(url, *post_args, **kwargs):
        nonlocal network_calls
        payload = kwargs["json"]
        if (not args.live or url != "https://openrouter.ai/api/v1/chat/completions"
                or payload["model"] != model or not model.endswith(":free") or network_calls >= 8):
            raise RuntimeError("Request outside the evaluation's free-model allowance.")
        network_calls += 1
        return original_post(url, *post_args, **kwargs)

    if args.live:
        key = os.environ.get("OPENROUTER_API_KEY") or dotenv_values(ROOT / ".env").get("OPENROUTER_API_KEY")
        if not key:
            parser.error("A saved OpenRouter key is required for the free-model pass.")
        os.environ["OPENROUTER_API_KEY"] = key

    requested = (CLAIMS[args.runner == "langgraph"],) if args.live else CLAIMS
    predictions = []
    halted_on_quota = False
    with ExitStack() as stack:
        stack.enter_context(patch.object(model_gateway.httpx, "post", side_effect=free_post))
        stack.enter_context(patch.object(embeddings, "client", return_value=None))
        stack.enter_context(patch.object(embeddings, "_embed", side_effect=local_embeddings))
        # Keep Chroma open in one workspace. Preserve the real BM25 and vector ranking.
        collection = embeddings.collection()
        stack.enter_context(patch.object(embeddings, "collection", return_value=collection))
        stack.enter_context(patch.object(vector_store, "collection", return_value=collection))
        stack.enter_context(patch.object(verification_pipeline, "rerank", side_effect=lambda _, hits, **kw: hits))
        if not args.live:
            stack.enter_context(patch.object(evidence_interpreter, "structured", side_effect=interpretation_reply))
            stack.enter_context(patch.object(text, "structured", side_effect=text_reply))

        reports = {doc_id: make_report(company, figures) for doc_id, (company, figures) in REPORTS.items()}
        for doc_id, pdf in reports.items():
            document_pipeline.process_document(pdf, f"{doc_id}.pdf", doc_id, REPORTS[doc_id][0],
                                               enable_ocr=False, chart_mode="disabled", visual_limit=0)
        for phase in ("fresh", "reopened_index"):
            if phase == "reopened_index":
                vector_store._bm25_cache.clear()
                # A reused index must verify without rerunning PDF extraction.
                stack.enter_context(patch.object(document_pipeline, "parsepdf",
                                                  side_effect=AssertionError("Saved report was reprocessed.")))
                for doc_id, pdf in reports.items():
                    document_pipeline.process_document(pdf, f"{doc_id}.pdf", doc_id, REPORTS[doc_id][0],
                                                       enable_ocr=False, chart_mode="disabled", visual_limit=0)
            for index, claim in enumerate(requested, 1):
                row = (dict(id=index, phase=phase, gold=claim[-1], status="unattempted")
                       if halted_on_quota else review(claim, phase, index, args.live, args.runner))
                predictions.append(row)
                halted_on_quota |= 429 in row.get("provider_statuses", [])

    with Path("predictions.jsonl").open("w", encoding="utf-8") as output:
        for row in predictions:
            output.write(json.dumps(row) + "\n")
    phases = {}
    for phase in ("fresh", "reopened_index"):
        rows = [row for row in predictions if row["phase"] == phase]
        measured = [row for row in rows if "actual_correct" in row]
        phases[phase] = dict(score(rows), numeric_correct=sum(row["actual_correct"] for row in measured),
                             numeric_expected=sum(row["gold"] != "UNKNOWN" for row in rows))
    summary = dict(mode="live_free" if args.live else "offline", runner=args.runner, request_count=network_calls,
                   halted_on_429=halted_on_quota, phases=phases)
    Path("summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    for phase, result in phases.items():
        print(phase, {key: result[key] for key in ("completed", "total", "accuracy", "false_supported_count",
                                                    "citations_correct", "citations_checked",
                                                    "numeric_correct", "numeric_expected")})
    print(f"Provider requests: {network_calls}. HTTP 429: {halted_on_quota}.")
    return 0 if all(item["accuracy"] == 1 and item["completed"] == item["total"]
                    and item["numeric_correct"] == item["numeric_expected"]
                    and item["citations_correct"] == item["citations_checked"] for item in phases.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
