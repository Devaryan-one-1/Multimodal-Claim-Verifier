"""Internal worker child. Never run as a public HTTP endpoint."""
from __future__ import annotations

import hashlib
from functools import partial
import json
import os
import shutil
import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "app"))
from backend.storage.store import Access, authorize, db, document, file_path, uid, workspace_dir
from backend.services.observability import event, model_call_summary
from backend.accounts.model_connections import ModelConnectionError, credentials_for_job
from backend.documents.pdf_limits import check_pdf
from backend.services.failure_details import describe_failure
from backend.storage.cloud_db import enabled as cloud_enabled


def code_version():
    digest = hashlib.sha256()
    for path in sorted((PROJECT / "app").rglob("*.py")):
        digest.update(str(path.relative_to(PROJECT)).encode()); digest.update(path.read_bytes())
    return digest.hexdigest()


def run(job_id, token):
    with db() as c:
        row = c.execute("SELECT * FROM jobs WHERE id=? AND run_token=? AND status='running'", (uid(job_id), uid(token))).fetchone()
        if not row:
            return
        row = dict(row)
    access = Access(row["principal"], row["workspace"], time.time()+7200)
    if Path.cwd().resolve() != workspace_dir(access.workspace).resolve():
        raise RuntimeError("Worker must run inside the assigned workspace.")
    payload = json.loads(row["payload"])
    checkpoint = json.loads(row["checkpoint"])
    request_calls = []
    last_stage = "Starting"

    def save(status="running", stage="Working", result=None, *, document_ready=None, graph_thread=None):
        with db() as c:
            if document_ready is not None and not cloud_enabled():
                c.execute("BEGIN IMMEDIATE")
            authorize(c, access)
            fence=" FOR UPDATE" if cloud_enabled() else ""
            if not c.execute("SELECT 1 FROM jobs WHERE id=? AND run_token=? AND status='running'"+fence, (job_id, token)).fetchone():
                raise RuntimeError("Job ownership changed.")
            if document_ready is not None:
                doc_id,metadata=document_ready
                c.execute("UPDATE documents SET status='ready',metadata=? WHERE id=? AND workspace=?", (json.dumps(metadata),doc_id,access.workspace))
            visible_result = result if result is not None else {"results": checkpoint.get("results", [])}
            c.execute("UPDATE jobs SET status=?,stage=?,result=?,checkpoint=?,updated=? WHERE id=? AND run_token=?", (status, stage, json.dumps(visible_result, default=str), json.dumps(checkpoint, default=str), time.time(), job_id, token))
            if graph_thread is not None:
                from backend.storage.cloud_graph import delete_saved_checkpoint
                delete_saved_checkpoint(c.connection, graph_thread)

    class Reporter:
        footnote_state = None

        def save_footnote(self, state):
            checkpoint["footnote"] = dict(atom=len(checkpoint["results"]), versions=payload["versions"],
                                          state=state, calls=previous_calls + [model_call_summary(x) for x in calls[start:]])
            save(stage="Checking footnote scope" if state["plan"]["status"] == "pending" else "Footnote scope checked")

        def update(self, stage, completed=0, total=None, message=None):
            nonlocal last_stage
            last_stage = str(stage)
            save(stage=str(stage)[:160])
        def log(self, message):
            pass  # Do not publish backend paths, prompts or provider error bodies.

    reporter = Reporter()
    previous_key = os.environ.get("OPENROUTER_API_KEY")
    using_customer_key = False
    try:
        with db() as c:
            authorize(c, access)
        if cloud_enabled() and os.getenv("CUSTOMER_WORKSPACE_ID") != access.workspace:
            raise RuntimeError("Cloud worker workspace does not match the assigned request.")
        version = code_version()
        if checkpoint.get("code_version") and checkpoint["code_version"] != version:
            save("paused", "Code changed. Start a new request to use this version.",
                 {"results": checkpoint.get("results", []), "failure": describe_failure(kind="code_changed")})
            return
        checkpoint["code_version"] = version
        from backend.services.model_gateway import configuration_snapshot, capture_calls, configure
        if row["kind"] in {"process", "verify"}:
            key, selected = credentials_for_job(access, payload)
            # This process runs one job. Never set customer credentials in the UI or supervisor.
            os.environ["OPENROUTER_API_KEY"] = key
            using_customer_key = True
            configure(selected)
        config = configuration_snapshot()
        if checkpoint.get("models") and checkpoint["models"] != config:
            save("paused", "Model settings changed. Restore them to resume, or create a new request.",
                 {"results": checkpoint.get("results", []), "failure": describe_failure(kind="settings_changed")})
            return
        checkpoint["models"] = config
        if cloud_enabled() and row["kind"] in {"process", "verify"}:
            from backend.storage.cloud_files import hydrate
            hydrate(access, [payload["document_id"]] if row["kind"] == "process" else payload["documents"])
        if row["kind"] == "process":
            from backend.pipelines.document_pipeline import process_document
            doc_id = payload["document_id"]
            with db() as c:
                source = document(c, access, doc_id)
            data = file_path(access.workspace, "data/documents", uid(doc_id), "original.pdf").read_bytes()
            if hashlib.sha256(data).hexdigest() != source["sha"]:
                raise ValueError("Source version changed.")
            check_pdf(data)
            with capture_calls() as (calls, start):
                try:
                    result = process_document(data, source["name"], doc_id, reporter=reporter, **payload["options"])
                finally:
                    request_calls = list(calls[start:])
            if cloud_enabled():
                from backend.storage.cloud_files import publish
                publish(access,doc_id,job_id,token)
            save("complete", "Document ready", {"document_id": doc_id, "model_calls": [model_call_summary(x) for x in request_calls]},
                 document_ready=(doc_id,result))
        elif row["kind"] == "verify":
            from backend.verification.pipeline import _verify_one, prepare_verification
            runner = checkpoint.get("runner")
            if runner is None:
                runner = ("langgraph" if "parsed" not in checkpoint
                          and os.getenv("CUSTOMER_REVIEW_RUNNER") == "langgraph" else "custom")
                checkpoint["runner"] = runner
            graph_options = {}
            graph_storage = "supabase" if cloud_enabled() else "local"
            if runner == "langgraph":
                from backend.verification.langgraph_review import local_checkpoint, run_review
                saved_storage = checkpoint.setdefault("runner_storage", graph_storage if "parsed" not in checkpoint else "local")
                if saved_storage != graph_storage:
                    raise ValueError("Resume this LangGraph review in its original storage environment.")
                if graph_storage == "supabase":
                    from backend.storage.cloud_graph import open_checkpoint, thread_id
                else:
                    graph_path = file_path(access.workspace, "review_checkpoints", uid(job_id) + ".sqlite")
            for doc_id, sha in payload["versions"].items():
                with db() as c:
                    source = document(c, access, doc_id, ready=True)
                data = file_path(access.workspace, "data/documents", uid(doc_id), "original.pdf").read_bytes()
                if source["sha"] != sha or hashlib.sha256(data).hexdigest() != sha:
                    raise ValueError("Source version changed.")
            if "parsed" not in checkpoint:
                reporter.update("Understanding claims")
                with capture_calls() as (calls, start):
                    parsed, prepared = prepare_verification(payload["claim"], payload["documents"], reporter)
                    request_calls = list(calls[start:])
                    checkpoint["parsing_calls"] = [model_call_summary(x) for x in calls[start:]]
                if not parsed or any(p.get("parsing_error") for p in parsed):
                    failure = next((p for p in parsed or [] if p.get("parsing_error")), {})
                    event("customer_job_paused", level="warning", status="paused",
                          stage="claim_parser", error_kind=failure.get("error_kind"))
                    save("paused", "Verification failed while understanding the claim; retry when service is available.",
                         {"results": checkpoint.get("results", []), "error_stage": "claim_parser",
                          "error_kind": failure.get("error_kind"), "model_calls": checkpoint["parsing_calls"],
                          "failure": describe_failure(kind=failure.get("error_kind", ""),
                              message=failure.get("parsing_error", ""), calls=request_calls, stage="claim_parser",
                              metadata=failure.get("parsing_context"))})
                    return
                checkpoint["parsed"] = parsed
                checkpoint["prepared_evidence"] = prepared
                checkpoint["results"] = []
                save(stage="Claims understood")
            results = checkpoint["results"]
            for pc in checkpoint["parsed"][len(results):]:
                started = time.perf_counter()
                prior = checkpoint.get("footnote") or {}
                if prior and (prior["atom"] != len(results) or prior["versions"] != payload["versions"]):
                    raise ValueError("Source version changed or subclaim checkpoint does not match.")
                reporter.footnote_state = prior.get("state")
                previous_calls = prior.get("calls", checkpoint.get("langgraph_calls", []))
                graph_thread = None
                if runner == "langgraph":
                    atom = len(results)
                    if graph_storage == "supabase":
                        graph_thread = thread_id(access.workspace, job_id, atom)
                        open_saver = partial(open_checkpoint, access, job_id, token, atom)
                    else:
                        open_saver = partial(local_checkpoint, graph_path)
                    graph_options["hybrid_runner"] = partial(run_review, open_saver=open_saver,
                                                             thread_id=graph_thread or str(atom))
                with capture_calls() as (calls, start):
                    result = _verify_one(pc, payload["documents"], reporter,
                                         prepared=checkpoint.get("prepared_evidence"), **graph_options)
                    request_calls = list(calls[start:])
                    result["model_calls"] = previous_calls + [model_call_summary(x) for x in calls[start:]]
                result["processing_time_seconds"] = time.perf_counter()-started
                if result.get("status") == "error":
                    if runner == "langgraph":
                        checkpoint["langgraph_calls"] = result["model_calls"]
                    if "footnote" in checkpoint:
                        checkpoint["footnote"]["calls"] = result["model_calls"]
                    event("customer_job_paused", level="warning", status="paused",
                          stage=result.get("error_stage"), error_kind=result.get("error_kind"))
                    save("paused", "Verification failed — retry. Completed subclaims were saved.",
                         {"results": results, "error_stage": result.get("error_stage"),
                          "error_kind": result.get("error_kind"), "model_calls": result["model_calls"],
                          "failure": describe_failure(kind=result.get("error_kind", ""),
                              message=result.get("reason", ""), calls=request_calls, stage=result.get("error_stage") or "verification")})
                    return
                results.append(result)
                checkpoint.pop("footnote", None)
                checkpoint.pop("langgraph_calls", None)
                save(stage=f"Checked {len(results)} of {len(checkpoint['parsed'])} claims",
                     result={"results": results},
                     graph_thread=graph_thread if result.get("runner") == "langgraph" else None)
            save("complete", "Review ready", {"results": results, "models": config, "code_version": version,
                                               "source_versions": payload["versions"], "parsing_calls": checkpoint.get("parsing_calls", []),
                                               "cost": None, "cost_note": "Provider cost is not available; do not infer a zero cost."})
        elif row["kind"] == "delete":
            from backend.services.documents import delete_document
            doc_id = payload["document_id"]
            with db() as c:
                document(c, access, doc_id)
            delete_document(doc_id)
            if cloud_enabled():
                from backend.storage.cloud_files import delete_document as delete_private_document
                delete_private_document(access,doc_id)
            cache = file_path(access.workspace, "data/model_cache", uid(doc_id))
            if cache.exists():
                shutil.rmtree(cache)
            with db() as c:
                authorize(c, access)
                c.execute("DELETE FROM documents WHERE id=? AND workspace=?", (doc_id, access.workspace))
            save("complete", "Source and its index deleted; saved review snapshots retained")
        else:
            raise ValueError("Unknown job kind.")
    except ModelConnectionError as exc:
        event("customer_job_paused", level="warning", status="paused",
              stage="openrouter_connection", error_kind=type(exc).__name__)
        details = describe_failure(exc, stage="openrouter_connection")
        save("paused", details["title"], {"results": checkpoint.get("results", []),
                                 "error_kind": type(exc).__name__, "error_stage": "openrouter_connection",
                                 "failure": details})
    except Exception as exc:
        # Persist useful classification, but never expose raw provider exception bodies.
        event("customer_job_failed", level="error", status="failed",
              stage=row["kind"], error_kind=type(exc).__name__)
        if not request_calls and getattr(exc, "metadata", None):
            request_calls = [exc.metadata]
        if cloud_enabled() and row["kind"] == "process":
            try:
                from backend.storage.cloud_files import publish
                publish(access,payload["document_id"],job_id,token)
            except Exception:
                event("customer_cloud_checkpoint_unavailable",level="warning",status="paused")
        details = describe_failure(exc, calls=request_calls, stage=last_stage if last_stage != "Starting" else getattr(exc, "stage", row["kind"]))
        save("failed", "Processing failed — " + details["title"],
             {"error_kind": type(exc).__name__, "error_stage": getattr(exc, "stage", row["kind"]),
              "results": checkpoint.get("results", []), "failure": details,
              "model_calls": [model_call_summary(x) for x in request_calls]})
        with db() as c:
            if row["kind"] == "process":
                c.execute("UPDATE documents SET status='error' WHERE id=? AND workspace=?", (payload.get("document_id"), access.workspace))
    finally:
        if cloud_enabled() and row["kind"] in {"process","verify"}:
            try:
                from backend.storage.cloud_files import publish_query_cache
                publish_query_cache(access)
            except Exception:
                event("customer_query_cache_not_saved",level="warning",status="error")
        if using_customer_key:
            if previous_key is None:
                os.environ.pop("OPENROUTER_API_KEY", None)
            else:
                os.environ["OPENROUTER_API_KEY"] = previous_key


if __name__ == "__main__":
    run(sys.argv[1], sys.argv[2])
