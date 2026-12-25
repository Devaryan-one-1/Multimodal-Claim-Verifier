from __future__ import annotations

import json
import base64
import io
import math
import hashlib
import os
import re
import time
from pathlib import Path

import pymupdf
import streamlit as st
import streamlit.components.v1 as components
from PIL import Image, ImageDraw
from backend.storage import store
from frontend.customer.selection_labels import resource_labels
from frontend.customer.beta_information import render as beta_information
from backend.reviews.exports import exports
from backend.accounts import model_connections
from frontend.customer import private_media
from frontend.customer.responsive import navigation
from backend.services.verification_status import execution_failed
from backend.services.failure_details import describe_failure
from backend.services.observability import model_call_summary


def _plain_label(value):
    return re.sub(r"([\\`*_{}\[\]()<>#!|])", r"\\\1", str(value))


def _ensure_access(access):
    if (st.session_state.get("customer_identity") != access.principal or
            st.session_state.get("customer_workspace", access.workspace) != access.workspace or
            access.expires <= time.time()):
        st.rerun()


def _remember_draft(key):
    st.session_state["draft_"+key] = st.session_state[key]


def _clear_drafts(keys, extra=None):
    for key in keys:
        st.session_state.pop(key, None)
        st.session_state.pop("draft_"+key, None)
    if extra:
        st.session_state.pop(extra, None)


def draft_text(label, key, default="", *, multiline=False, **options):
    # Widget state is cleaned when navigating away; this session copy is retained.
    # Never use this helper for credentials.
    if key not in st.session_state:
        st.session_state[key] = st.session_state.get("draft_"+key, default)
    render = st.text_area if multiline else st.text_input
    return render(label, key=key, on_change=_remember_draft, args=(key,), **options)


@st.fragment
def review_composer(access, key, document_ids, connected):
    _ensure_access(access)
    if st.button("Clear draft", key=key+"clear_draft"):
        _clear_drafts([key+"review_name", key+"claim"])
        st.rerun()
    name = draft_text("Review name", key+"review_name", "Financial review", max_chars=160)
    claim = draft_text("Claims to check", key+"claim", multiline=True, height=140, max_chars=6000,
                       placeholder="Cedar Harbor’s operating profit was USD 30 million in 2026.")
    if not connected:
        st.info("Connect your OpenRouter key in Settings before submitting a new review. Your draft can stay here.")
    if st.button("Check figures", key=key+"check_figures", type="primary", disabled=not connected):
        try:
            job = store.submit_review(access, name, claim, document_ids)
        except (PermissionError, ValueError) as exc:
            st.error(str(exc))
        else:
            _remember_draft(key+"review_name")
            _remember_draft(key+"claim")
            st.session_state[key+"selected_review"] = job
            st.rerun()


@st.fragment
def decision_editor(access, job_id, index, key):
    _ensure_access(access)
    try:
        prior = store.decisions(access, job_id).get(index, {})
    except PermissionError:
        st.rerun()
    choice_key, note_key, base_key = key+"choice", key+"note", key+"base_updated"
    st.button("Discard draft changes", key=key+"discard", on_click=_clear_drafts,
              args=([choice_key, note_key], base_key))
    if base_key not in st.session_state:
        st.session_state[base_key] = prior.get("updated")
    if choice_key not in st.session_state:
        st.session_state[choice_key] = st.session_state.get("draft_"+choice_key, prior.get("decision", "unreviewed"))
    labels = {"unreviewed": "Unreviewed", "reviewed": "Reviewed", "incorrect_evidence": "Incorrect evidence"}
    choice = st.selectbox("Review decision", list(labels), format_func=labels.__getitem__, key=choice_key,
                          on_change=_remember_draft, args=(choice_key,))
    note = draft_text("Review note", note_key, prior.get("note", ""), multiline=True, max_chars=2000)
    stale = st.session_state[base_key] != prior.get("updated")
    if stale:
        st.warning("Another reviewer changed this decision. Copy any note you need, then discard draft changes to load the latest decision.")
    if st.button("Save decision", key=key+"save", disabled=stale):
        try:
            store.decide(access, job_id, index, choice, note, expected_updated=st.session_state[base_key])
        except (PermissionError, ValueError) as exc:
            st.error(str(exc))
        else:
            st.session_state.pop(base_key, None)
            st.rerun()


def retry_unavailable_reason(access, job):
    if job.get("kind", "verify") in {"process", "verify"} and job.get("principal") != access.principal:
        return "Only the request creator can retry work using their OpenRouter credits."
    if job["attempts"] >= 3:
        return "This request has reached the three-attempt limit. Submit a new request after resolving the issue."
    wait = store.retry_wait(job)
    if wait:
        return f"The provider requested a delay. Retry in {wait} seconds."
    if not store.can_retry(access, job):
        return "This request is not available for retry."
    if job["stage"].startswith("Code changed."):
        return "Code changed since this request started. Submit a new review to use this version."
    if job.get("kind", "verify") in {"process", "verify"}:
        binding = json.loads(job["payload"]).get("openrouter") or {}
        if not binding.get("connection_version"):
            return "This request predates your saved connection. Submit a new request with your saved key."
        saved = model_connections.metadata(access)
        if not saved:
            return "Connect your OpenRouter key, then submit a new request. The original connection is unavailable."
        if saved["version"] != binding["connection_version"]:
            return "Your OpenRouter key changed. Submit a new request with your current saved connection."
    return None


def failure_hint(saved):
    if isinstance(saved.get("failure"), dict):
        return saved["failure"]["action"]
    codes = [c.get("http_status") for c in saved.get("model_calls", []) if c.get("http_status")]
    code = codes[-1] if codes else None
    if code in {401, 403}:
        return "OpenRouter rejected the key or its permissions. Check your connection; replacing the key requires a new request."
    if code == 402:
        return "OpenRouter reported a credit or billing limit. Check your account balance and key spending limit before retrying."
    if code == 429:
        return "OpenRouter reported a rate limit. Wait for the limit to reset before retrying."
    if isinstance(code, int) and code >= 500:
        return "The model provider is temporarily unavailable. Retry when the service has recovered."
    return "Resolve the service issue before retrying. Completed claims remain saved; retry does not recheck them."


def show_failure(access, job, *, retry_key=None):
    saved = json.loads(job["result"])
    details = saved.get("failure")
    if not isinstance(details, dict):
        details = (store.processing_failure(access, job["id"]) if job["kind"] == "process" else
                   describe_failure(kind=saved.get("error_kind", ""), calls=saved.get("model_calls", []),
                                    stage=saved.get("error_stage") or "verification"))
    elif details.get("code") in {"output_truncated","context_limit","model_incompatible"}:
        # Refresh controlled advice for old saved failures without changing the
        # record. Earlier guidance always described document/vision processing.
        calls=saved.get("model_calls",[])
        task=next((call.get("task") for call in reversed(calls) if isinstance(call,dict)
                   and call.get("status")=="error" and call.get("task") in {"text","vision"}),
                  "vision" if job["kind"]=="process" else "text")
        refreshed=describe_failure(kind=details["code"],stage=details.get("stage") or saved.get("error_stage", ""),
                                   calls=calls,metadata={**details,"task":task})
        details={**details,**refreshed}
    title = details["title"]
    if retry_key is not None:
        status_label = "Review paused" if job["status"] == "paused" else "Verification failed"
        if title != status_label:
            title = f"{status_label} · {title}"
    st.error(title)
    st.info(details["action"])
    if retry_key is not None:
        reason = retry_unavailable_reason(access, job)
        if reason:
            st.caption(reason)
        elif st.button("Retry / resume", key=retry_key, type="primary"):
            store.resume(access, job["id"])
            st.rerun()
    labels = {"stage": "Stage", "page": "PDF page", "table": "Table", "model": "Model",
              "validation_reason": "Validation reason",
              "validation_rule": "Period check", "atom_index": "Claim number",
              "http_status": "Provider HTTP status", "output_token_limit": "Output token allowance",
              "finish_reason": "Finish reason",
              "retry_after_seconds": "Retry after seconds", "provider_request_id": "Provider request ID"}
    with st.expander("Error details"):
        st.write(details["message"])
        lines=["Diagnostic code: " + details["code"]]
        for name, label in labels.items():
            if details.get(name) is not None:
                lines.append(f"{label}: {details[name]}")
        if saved.get("error_kind"):
            lines.append("Error type: " + str(saved["error_kind"]))
        lines.append("Request reference: " + job["id"])
        st.text("\n".join(lines))
        encoded=base64.b64encode("\n".join(lines).encode("utf-8")).decode("ascii")
        components.html(f"""
<button id="copy-diagnostic" type="button" style="font:inherit;padding:.4rem .8rem;border:1px solid #aaa;border-radius:.4rem;background:white;cursor:pointer">
  Copy error details
</button>
<span id="copy-status" role="status" aria-live="polite" style="margin-left:.5rem"></span>
<script>
const text = decodeURIComponent(escape(atob('{encoded}')));
const button = document.getElementById('copy-diagnostic');
button.addEventListener('click', async () => {{
  const status = document.getElementById('copy-status');
  try {{
    await navigator.clipboard.writeText(text);
  }} catch (_) {{
    const field = document.createElement('textarea');
    field.value = text;
    document.body.appendChild(field);
    field.select();
    const copied = document.execCommand('copy');
    field.remove();
    if (!copied) {{ status.textContent = 'Copy failed; select the details above.'; return; }}
  }}
  status.textContent = 'Copied';
}});
</script>
""",height=48)
        st.caption("Share the reference and diagnostic code for support. Failed execution does not count as a factual verdict.")


def request_details(job):
    payload, saved = json.loads(job["payload"]), json.loads(job["result"])
    models = (payload.get("openrouter") or {}).get("models") or saved.get("models") or {}
    calls = list(saved.get("parsing_calls", [])) + list(saved.get("model_calls", []))
    for result in saved.get("results", []):
        calls.extend(result.get("model_calls", []))
    with st.expander("Models and request details"):
        if any(result.get("runner") == "langgraph" for result in saved.get("results", [])):
            st.text("Verification runner · LangGraph")
        st.text("Reasoning model for this request: " + (models.get("text_model") or "Not recorded"))
        interpretation = (saved.get("models") or {}).get("claim_interpretation") or {}
        if interpretation.get("model"):
            st.text("Claim interpretation model: " + interpretation["model"])
            st.text("Claim interpretation allowance: " + str(interpretation["max_output_tokens"]) + " tokens")
        if models.get("vision_model"):
            st.text("Vision model for this request: " + models["vision_model"])
        for field,label in (("max_output_tokens","Text response allowance"),("vision_max_output_tokens","Vision response allowance")):
            limit=models.get(field)
            if type(limit) is int and 256<=limit<=131072:
                st.text(f"{label} for this request: {limit:,} tokens")
        st.caption("These are the models saved when this request was submitted. Editing your connection affects new requests.")
        if calls:
            fields = ("provider", "requested_model", "actual_model", "model", "task", "status", "http_status", "provider_request_id",
                      "output_token_limit", "finish_reason")
            rows=[]
            for raw in calls:
                if not isinstance(raw,dict): continue
                call=model_call_summary(raw)
                row={field:call[field] for field in fields if isinstance(call.get(field),(str,int,float,bool))}
                usage=call["usage"]
                for label,primary,legacy in (("input_tokens","prompt_tokens","prompt_token_count"),
                                              ("completion_tokens","completion_tokens","candidates_token_count"),
                                              ("reasoning_tokens","reasoning_tokens","thoughts_token_count"),
                                              ("total_tokens","total_tokens","total_token_count")):
                    value=usage.get(primary,usage.get(legacy))
                    if value is not None: row[label]=value
                rows.append(row)
            st.dataframe(rows, hide_index=True)
            st.caption("Token counts come from your provider; missing values were not reported. Request IDs help match OpenRouter activity. Billing remains in your OpenRouter account.")
        else:
            st.caption("No observed model calls are recorded for this request yet.")


@st.fragment(run_every=2)
def live_updates(access, key, revision):
    # Fragments do not rerun the login flow. Re-enter it when this access expires.
    _ensure_access(access)
    try:
        snapshot = store.progress_snapshot(access)
    except PermissionError:
        st.rerun()
    except Exception:
        st.warning("Live updates are temporarily unavailable. Use Refresh status to try again.")
        return
    fingerprint = (tuple(snapshot["documents"]), snapshot.get("connection"),
                   tuple((j["id"], j["status"], j["completed"]) for j in snapshot["jobs"]))
    previous = st.session_state.get(key+"live_fingerprint")
    previous_revision = st.session_state.get(key+"live_revision")
    st.session_state[key+"live_fingerprint"] = fingerprint
    st.session_state[key+"live_revision"] = revision
    # Only timer reruns may refresh the page. Interrupting an ordinary render here
    # could discard a form submission before its handler runs below this panel.
    if previous_revision == revision and previous is not None and previous != fingerprint:
        st.rerun()
    healthy = snapshot["worker_available"]
    if healthy:
        st.caption("Processing service available")
    else:
        st.warning("Processing service unavailable — queued requests remain saved. Running work may need a retry when the service returns.")
        age = snapshot.get("worker_age_seconds")
        if age is None:
            st.caption("The processing service has not checked in yet.")
        elif age >= 60:
            st.caption(f"Last processing-service update: {int(age // 60)} minutes ago.")
        else:
            st.caption("The processing service has stopped checking in.")
        st.caption("This page checks service status every 2 seconds. Processing can resume when the service returns; contact the app administrator if it stays unavailable.")
    active = [j for j in snapshot["jobs"] if j["status"] in {"queued", "running"}]
    for job in active:
        label = {"verify": "Review", "process": "Document processing", "delete": "Document removal"}.get(job["kind"], "Request")
        state = "Queued" if job["status"] == "queued" else "In progress"
        if healthy:
            panel = st.status(f"{label} · {state}", state="running", expanded=True)
        else:
            panel = st.container(border=True)
            panel.text(f"{label} · Waiting for processing service")
        panel.text(job["name"] or label)
        panel.text(job["stage"])
        if job["kind"] == "verify" and job["total"]:
            done, total = job["completed"], job["total"]
            panel.progress(min(done / total, 1.0), text=f"{done} of {total} claims checked")


@st.fragment
def connection_panel(access, key):
    _ensure_access(access)
    try:
        saved = model_connections.metadata(access)
    except PermissionError:
        st.rerun()
    models = saved["models"] if saved else {}
    with st.expander("My OpenRouter connection", expanded=not bool(saved)):
        st.caption("Your OpenRouter account pays for reasoning and vision calls. Document/query embeddings use the app's Google service.")
        if saved:
            st.success("Your OpenRouter key is saved encrypted.")
            st.text("Saved reasoning model: " + models.get("text_model", "Not set"))
            st.caption("Claim interpretation and reporting-period selection use nvidia/nemotron-3.5-super-vl:free with your saved OpenRouter key (up to 2,048 output tokens).")
            st.text("Saved vision model: " + (models.get("vision_model") or "Not set"))
            st.caption(f"New requests: up to {models.get('max_output_tokens', 8192):,} reasoning output tokens and {models.get('vision_max_output_tokens', 32768):,} vision output tokens. Actual usage is billed by your provider.")
        text_model = draft_text("Reasoning model ID", key+"text_model", models.get("text_model", ""), max_chars=200,
                                help="Use the exact OpenRouter ID, including :free when appropriate. Strict JSON Schema support is required.")
        vision_model = draft_text("Vision model ID", key+"vision_model", models.get("vision_model", ""), max_chars=200,
                                  help="Document processing needs an image-capable model with strict JSON Schema support. It can be the same model as reasoning.")
        st.caption("Model edits apply after Check and save connection. Model choices stay here if the check fails.")
        with st.form(key+"connection", clear_on_submit=True):
            api_key = st.text_input("OpenRouter API key", type="password", max_chars=512,
                                    help="Paste your own key. Leave blank to keep your saved key.")
            submitted = st.form_submit_button("Check and save connection")
        if submitted:
            try:
                with st.spinner("Checking your OpenRouter key and model capabilities…"):
                    model_connections.save(access, api_key, text_model, vision_model)
            except PermissionError:
                st.rerun()
            except model_connections.ModelConnectionError as exc:
                st.error(str(exc))
            else:
                st.success("Connection checked and saved. New work will use these models and your OpenRouter credits.")
                st.rerun()
        confirmation_key=key+"confirm_remove_key"
        if saved and st.session_state.get(confirmation_key):
            st.warning("Removing this key disconnects OpenRouter. New work that needs it cannot run until you connect again. Your saved reviews remain available.")
            if st.button("Confirm remove key", key=key+"confirm_remove_key_button"):
                model_connections.remove(access)
                st.session_state.pop(confirmation_key,None)
                st.success("Saved key removed.")
                st.rerun()
            if st.button("Keep my key", key=key+"cancel_remove_key"):
                st.session_state.pop(confirmation_key,None)
                st.rerun()
        elif saved and st.button("Remove my saved key", key=key+"remove_key"):
            st.session_state[confirmation_key]=True
            st.rerun()
        st.caption("Queued jobs retain their selected models. Replacing/removing a key requires a new request. A valid key does not guarantee available account credits.")
    beta_information(st)
    return bool(saved)


def action_hint(result):
    if result.get("status") == "error":
        return "Verification failed — retry when the service is available."
    if result.get("chart_refresh_required"):
        return "Open Documents, select the cited PDF, and choose Refresh tables and graphs. Submit a new review after it is ready."
    text = str(result.get("reason", "")).lower()
    if any(x in text for x in ("period", "year", "quarter")):
        return "Specify the reporting year and annual or quarterly period in the claim, then submit a new review."
    if "conflict" in text:
        return "Choose the authoritative source and submit a new review."
    if "chart" in text:
        return "Inspect the cited page and check whether its values are readable."
    return "Inspect the evidence or add another source before submitting a new review."


def document_context(access, doc):
    meta, confirmed = json.loads(doc["metadata"]), json.loads(doc["context"])
    st.caption("Source context · " + _plain_label(doc["name"]))
    st.write({"Detected company": meta.get("company_name") or "Not established", "Reporting period": meta.get("reporting_period") or "Not established", "Currency": meta.get("currency") or "Not established"})
    with st.expander("Confirm or correct source context"):
        st.caption("These labels are review notes. They do not replace source evidence or silently change claim periods or currencies.")
        with st.form("context_" + doc["id"]):
            company = st.text_input("Company", value=confirmed.get("company", meta.get("company_name") or ""))
            period = st.text_input("Reporting period", value=confirmed.get("period", ""))
            currency = st.text_input("Currency", value=confirmed.get("currency", ""))
            if st.form_submit_button("Save context"):
                store.save_context(access, doc["id"], company, period, currency)
                st.success("Source context saved.")


def documents_page(access, key, connected=True):
    st.header("Documents")
    limit = int(os.getenv("CUSTOMER_MAX_UPLOAD_MB", "10"))
    st.caption(f"PDF only · Up to {limit} MB and {os.getenv('CUSTOMER_MAX_PAGES','500')} pages per document. Upload starts processing automatically.")
    with st.expander("Advanced processing options"):
        ocr = st.checkbox("Read scanned pages with OCR", value=True, key=key+"ocr")
        charts = st.slider("Maximum chart candidate pages", 1, 30, 20, key=key+"charts")
        st.caption("Candidate scans can miss charts. Source files are sent to the configured processing providers where required.")
    epoch = st.session_state.get(key+"upload_epoch", 0)
    if not connected:
        st.info("Connect your OpenRouter key in Settings before uploading a new source.")
    files = st.file_uploader("Upload source reports", type=["pdf"], accept_multiple_files=True,
                             key=key+f"uploads_{epoch}", disabled=not connected)
    for uploaded in files:
        doc = store.upload(access, uploaded.name, uploaded.getvalue(), {"enable_ocr": ocr, "visual_limit": charts})
        st.session_state[key+"active_document"] = doc
    if files:
        st.session_state[key+"upload_epoch"] = epoch+1
        st.rerun()
    example = os.getenv("CUSTOMER_EXAMPLE_PDF")
    if example and st.button("Try the prepared public report", key=key+"example", disabled=not connected):
        source = Path(example)
        doc = store.upload(access, source.name, source.read_bytes(), {"enable_ocr": True, "visual_limit": 20})
        st.session_state[key+"active_document"] = doc
        st.success("Example queued in your private workspace. Open Reviews after processing finishes.")
    available_documents = store.documents(access)
    # A retry updates an existing job; a fresh attempt creates a new one. Use
    # last activity so either action replaces the previous error on screen.
    latest = {}
    known = {doc["id"] for doc in available_documents}
    for job in sorted(store.jobs(access), key=lambda j: (j.get("updated", 0), j.get("created", 0), j["id"]), reverse=True):
        if job["kind"] not in {"process", "delete"}:
            continue
        source_id = json.loads(job["payload"]).get("document_id")
        if source_id in known:
            latest.setdefault(source_id, job)
    for doc in available_documents:
        current = latest.get(doc["id"], {})
        display_status = current.get("status") if current.get("status") in {"queued", "running"} else doc["status"]
        with st.expander(f"{_plain_label(doc['name'])} · {display_status}"):
            document_context(access, doc)
            meta = json.loads(doc["metadata"])
            st.write({"Pages": meta.get("page_count"), "Tables": meta.get("table_count"), "Charts": meta.get("chart_count")})
            if display_status == "ready":
                for warning in meta.get("warnings", []):
                    st.warning(warning)
            if display_status == "ready":
                st.caption("Refresh tables and graphs reads this report's visual data again using your saved connection. Completed reviews stay saved; check new claims after processing finishes.")
                if st.button("Refresh tables and graphs", key=key+"refresh_visuals_"+doc["id"], disabled=not connected):
                    store.refresh_visuals(access, doc["id"])
                    st.rerun()
            private_media.download(st, access, "Download original PDF",
                                   lambda doc_id=doc["id"]: store.document_bytes(access, doc_id),
                                   filename=doc["name"], mime="application/pdf", key=key+"download_"+doc["id"],
                                   revision=json.dumps([doc["sha"], doc["name"]]))
            with st.form(key+"delete_"+doc["id"]):
                confirm = st.checkbox("Delete this source and its index. Saved review snapshots will remain.")
                if st.form_submit_button("Delete document"):
                    if confirm:
                        store.request_delete(access, doc["id"])
                        st.success("Deletion queued.")
                    else:
                        st.warning("Confirm deletion first.")
    processing = list(latest.values())
    for job in processing[:10]:
        st.caption(f"{job['kind'].title()}: {job['status']} · {job['stage']}")
        if job["status"] in {"failed", "paused"}:
            show_failure(access, job)
            reason = retry_unavailable_reason(access, job)
            if reason:
                st.caption(reason)
            elif st.button("Retry processing", key=key+"retry_"+job["id"]):
                store.resume(access, job["id"]); st.rerun()
        source_id = json.loads(job["payload"]).get("document_id")
        source = next((doc for doc in available_documents if doc["id"] == source_id), None)
        if (connected and source and source["status"] not in {"ready", "deleting"} and
            job["kind"] == "process" and job["status"] in {"paused", "failed"}):
            if st.button("Start new processing with my saved connection", key=key+"new_process_"+job["id"]):
                store.restart_processing(access, job["id"]); st.rerun()


def _valid_citations(result, documents):
    allowed = {d["id"] for d in documents}
    return [e for e in result.get("evidence", []) if e.get("document_id") in allowed
            and isinstance(e.get("page"), int) and not isinstance(e["page"], bool) and e["page"] >= 1]


def _evidence_table(rows, evidence):
    headers = evidence.get("headers") or evidence.get("column_headers")
    if isinstance(headers, list) and all(len(row) == len(headers) for row in rows):
        labels = [str(value).strip() if value is not None else "" for value in headers]
        if all(labels) and len(set(labels)) == len(labels):
            return [dict(zip(labels, row)) for row in rows]
    return rows


def calculation_sources(access, result, key, viewer_key):
    calculation = result.get("calculation") or {}
    addresses = calculation.get("source_inputs") or {}
    if not addresses:
        return
    documents = store.documents(access)
    names = {d["id"]: d["name"] for d in documents}
    citations = _valid_citations(result, documents)
    rows = []
    with st.expander("Calculation source pages"):
        for name, address in addresses.items():
            meta = (calculation.get("input_metadata") or {}).get(name) or {}
            doc, page = address.get("document_id"), address.get("page")
            rows.append({"Input": name, "Source value": (calculation.get("raw_inputs") or {}).get(name),
                         "Normalized value": (calculation.get("inputs") or {}).get(name),
                         "Unit": meta.get("currency") or meta.get("unit") or calculation.get("currency") or "Not recorded",
                         "Document": names.get(doc, "Unavailable source"), "PDF page": page})
            matches = [i for i, e in enumerate(citations) if e["document_id"] == doc and e["page"] == page
                       and (e.get("id") == address.get("evidence_id") or e.get("source_evidence_id") == address.get("evidence_id"))]
            if not matches:
                st.warning(f"The source citation for input {name} is unavailable in this saved review.")
            elif st.button(f"View input page: {name}", key=key+"_"+name):
                st.session_state[viewer_key+"citation"] = matches[0]
                st.session_state[viewer_key+"page"] = page
        st.dataframe(rows, hide_index=True)


def viewer(access, result, key, versions=None):
    evidence = result.get("evidence") or []
    if not evidence:
        st.info("No cited source page is available for this result.")
        return
    documents = {d["id"]: d for d in store.documents(access)}
    available = _valid_citations(result, list(documents.values()))
    if not available:
        st.warning("The cited source is unavailable or has been deleted. The saved review retains its evidence snapshot.")
        return
    labels=resource_labels(documents.values())
    selected = st.selectbox("Go to citation", range(len(available)),
                            format_func=lambda i: f"Page {available[i]['page']} · {available[i].get('type', 'source').title()} · {labels[available[i]['document_id']]}",
                            key=key+"citation")
    item = available[selected]
    source = documents[item["document_id"]]
    if versions is not None and versions.get(item["document_id"]) != source.get("sha"):
        st.warning("The PDF version no longer matches this saved review. Its evidence snapshot remains available, but this citation cannot be verified against the current file.")
        return
    data = store.document_bytes(access, item["document_id"])
    signature = json.dumps([item["document_id"], source.get("sha"), item.get("source_evidence_id") or item.get("id"), item["page"]])
    if st.session_state.get(key+"citation_signature") != signature:
        st.session_state[key+"page"] = item["page"]
        st.session_state[key+"citation_signature"] = signature
        st.session_state.pop(key+"search_results", None)
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        if item["page"] > len(pdf):
            st.warning("The cited page is outside this PDF. Inspect the source before relying on this result.")
            return
        if st.session_state.get(key+"page") != item["page"]:
            if st.button(f"Back to cited page {item['page']}", key=key+"back_to_citation"):
                st.session_state[key+"page"] = item["page"]
        with st.expander("Search this PDF"):
            with st.form(key+"search"):
                query = st.text_input("Search text in this PDF", max_chars=150)
                searched = st.form_submit_button("Search")
        if searched:
            matches = []
            if query.strip():
                for i in range(len(pdf)):
                    if pdf[i].search_for(query.strip()):
                        matches.append(i+1)
                        if len(matches) >= 30:
                            break
            st.session_state[key+"search_results"] = matches
        matches = st.session_state.get(key+"search_results")
        if matches is not None:
            st.caption(f"Matching pages (first 30): {', '.join(map(str,matches)) or 'None; scanned text may not be searchable.'}")
        page_number = st.number_input("PDF page", min_value=1, max_value=len(pdf), step=1, key=key+"page")
        zoom = st.slider("Zoom", 75, 200, 100, 5, key=key+"zoom", format="%d%%")
        page = pdf[int(page_number)-1]
        scale = min(zoom/100, 2200/max(page.rect.width, page.rect.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        box = item.get("bbox")
        if page_number == item["page"] and isinstance(box, (list,tuple)) and len(box) == 4:
            try:
                coords = list(map(float, box))
                space = item.get("bbox_space", "")
                if not all(math.isfinite(n) for n in coords):
                    raise ValueError()
                if space in {"pdf_points", "pdf"}:
                    rect = pymupdf.Rect(coords) * page.rotation_matrix
                    coords = [rect.x0/page.rect.width*image.width, rect.y0/page.rect.height*image.height, rect.x1/page.rect.width*image.width, rect.y1/page.rect.height*image.height]
                elif space in {"normalized", "normalized_0_1"}:
                    coords = [coords[i]*(image.width if i%2==0 else image.height) for i in range(4)]
                elif space in {"pixels", "image_pixels"}:
                    coords = [coords[i]*(image.width/float(item["width_px"]) if i%2==0 else image.height/float(item["height_px"])) for i in range(4)]
                else:
                    raise ValueError()
                if coords[2] <= coords[0] or coords[3] <= coords[1]:
                    raise ValueError()
                ImageDraw.Draw(image).rectangle(coords, outline="#006ce0", width=4)
                st.caption("Blue outline: selected evidence region.")
            except (ValueError, KeyError, TypeError, ZeroDivisionError):
                st.caption("Region coordinates are unavailable or unsupported; inspect the full page.")
        rendered = io.BytesIO()
        image.save(rendered, format="PNG")
        page_png = rendered.getvalue()
        private_media.image(st, access, page_png, width=image.width, caption=f"PDF page {page_number} of {len(pdf)}", zoom=zoom)
        if zoom > 100:
            st.caption("Swipe sideways or focus the page and use the arrow keys to pan.")
        private_media.download(st, access, "Download this page image", lambda: page_png,
                               filename=f"page_{page_number}.png", mime="image/png", key=key+"page_download",
                               revision=hashlib.sha256(page_png).hexdigest())


def review_detail(access, job, key):
    payload, saved = json.loads(job["payload"]), json.loads(job["result"])
    st.subheader(_plain_label(payload.get("name", "Financial review")))
    if job["status"] in {"queued", "running"}:
        st.caption("Review in progress. Follow the live progress panel above; completed claims appear automatically.")
    if job["status"] in {"failed", "paused"}:
        show_failure(access, job, retry_key=key+"retry")
        if payload.get("claim"):
            with st.expander("Submitted claims"):
                st.text(payload["claim"])
    results = saved.get("results", [])
    if not results:
        if job["status"] in {"failed", "paused"}:
            st.caption("No completed claims were saved.")
        elif job["status"] == "complete":
            st.info("This saved review contains no completed claims.")
        else:
            st.info("Results appear automatically as each claim is checked. You may close this tab and return later.")
        request_details(job)
        return
    decisions = store.decisions(access, job["id"])
    mode = st.radio("Show claims", ["Needs review", "Contradictions", "All"], horizontal=True, key=key+"filter")
    review_labels = {"CONTRADICTED", "UNKNOWN", "PARTIALLY_SUPPORTED", "SOURCE_CONFLICT"}
    order = sorted(range(len(results)), key=lambda i: (
        not results[i].get("source_resolution") and results[i].get("verdict") not in review_labels, i))
    if mode == "Contradictions":
        order = [i for i in order if results[i].get("verdict") == "CONTRADICTED"]
    elif mode == "Needs review":
        order = [i for i in order if decisions.get(i, {}).get("decision") != "reviewed"]
    if not order:
        st.success("No claims match this filter.")
    else:
        index = st.selectbox("Claim", order, format_func=lambda i: f"{i+1}. {'Clarification required' if results[i].get('clarification') else results[i].get('verdict','UNKNOWN')} · {results[i].get('claim_text','')[:100]}", key=key+"atom_"+mode)
        result = results[index]
        from frontend.shared.calculation import comparison_summary, render_calculation
        from frontend.shared.claim_interpretation import render_claim_interpretation

        failed = execution_failed(result)
        summary = {} if failed or result.get("clarification") else comparison_summary(result.get("comparison") or {})
        resolution = result.get("source_resolution")
        possible_conflict = (resolution or {}).get("status") == "possible_source_conflict"
        valid = _valid_citations(result, store.documents(access)) if result.get("evidence") else []
        label = "Clarification required" if result.get("clarification") else "VERIFICATION FAILED" if failed else result.get("verdict", "UNKNOWN").replace("_", " ")
        with st.container(key="customer_verdict", border=True):
            st.markdown("### " + label)
            st.text(result.get("claim_text") or "")
            if summary:
                for column, (name, value) in zip(st.columns(2), summary.items()):
                    column.metric(name, value)
            elif result.get("reason") and not result.get("footnote_checks"):
                st.text(result["reason"])
            if possible_conflict:
                st.warning("Possible source conflict. Review both citations before using this verdict.")
        with st.container(key="customer_review_layout"):
            left, right = st.columns([1, 1.2])
            with left:
                st.markdown("#### Evidence")
                if result.get("clarification"):
                    st.write(result["clarification"]["question"])
                    for number, option in enumerate(result["clarification"]["options"], 1):
                        st.text(f"{number}. {option}")
                    st.info("Add your chosen meaning or reporting periods to the claim and submit a new review.")
                if result.get("footnote_checks"):
                    for n, check in enumerate(result["footnote_checks"]):
                        note = check["quote"] or "No unique footnote could be linked to this cell."
                        effect = {"matches": "covers the requested scope", "excluded": "has a different scope",
                                  "unclear": "has unresolved scope"}[check["scope"]]
                        st.text(f"{check['title']} reports {check['amount']} for {check['label']}. "
                                f"The figure {effect}. {note}")
                        for kind, eid in (("Table", check["table_id"]), ("Reference", check.get("reference_id")),
                                          ("Footnote", check["note_id"])):
                            citation = next((i for i, item in enumerate(valid) if item["id"] == eid), None)
                            if citation is not None and st.button(f"{kind} · PDF page {valid[citation]['page']}",
                                    key=f"{key}scope_{index}_{n}_{kind}"):
                                st.session_state[key+f"viewer_{index}citation"] = citation
                                st.session_state[key+f"viewer_{index}page"] = valid[citation]["page"]
                    st.text(result.get("reason") or "")
                if resolution:
                    for i, finding in enumerate(resolution["findings"]):
                        pages = ", ".join(str(e["page"]) for e in result["evidence"]
                                          if e["id"] in finding["evidence_ids"])
                        labels = ", ".join(dict.fromkeys(filter(None, finding["labels"])))
                        value = finding.get("value")
                        actual = f" · {value:g} {finding.get('unit') or ''}" if value is not None else ""
                        preferred = " · used for verdict" if resolution["preferred"] == i else ""
                        st.text(f"{finding['kind'].title()} · PDF page {pages} · {labels}{actual} · {finding['verdict']}{preferred}")
                        if finding["scope"] == "different":
                            st.caption(f"Different scope · {finding['scope_quote']}")
                if result.get("verdict") == "UNKNOWN" or failed or result.get("chart_refresh_required"):
                    st.info(action_hint(result))
                if result.get("evidence_checks"):
                    with st.expander("Text, table and chart checks"):
                        for kind, check in result["evidence_checks"].items():
                            st.text(f"{kind.title()} · {check['verdict']} · {check['candidate_count']} candidate sources")
                            st.caption(check["reason"])
                            if kind == "text":
                                for citation in check.get("quotes", []):
                                    st.text(citation["quote"])
                for n, evidence in enumerate(result.get("evidence", [])):
                    st.caption(f"PDF page {evidence.get('page')} · {evidence.get('type','source')}")
                    rows = evidence.get("rows")
                    if rows:
                        metric = str((result.get("parsed_claim") or {}).get("metric") or "").lower()
                        relevant = [r for r in rows if metric and metric in " ".join(map(str,r)).lower()]
                        st.dataframe(_evidence_table(relevant or rows[:5], evidence), hide_index=True)
                        if len(rows) > len(relevant or rows[:5]):
                            with st.expander("Full table"):
                                st.dataframe(_evidence_table(rows, evidence), hide_index=True)
                    else:
                        st.text(evidence.get("content", ""))
                    if evidence in valid and st.button("View Page", key=key+f"view_{index}_{n}"):
                        st.session_state[key+f"viewer_{index}citation"] = valid.index(evidence)
                        st.session_state[key+f"viewer_{index}page"] = evidence["page"]
                render_claim_interpretation(st, result)
                if summary and result.get("reason"):
                    with st.expander("Verdict explanation"):
                        st.text(result["reason"])
                render_calculation(result, expanded=False)
                calculation_sources(access, result, key+f"input_{index}", key+f"viewer_{index}")
                with st.expander("Reviewer decision and notes"):
                    decision_editor(access, job["id"], index, key+f"decision_{index}_")
            with right:
                st.markdown("#### Source PDF")
                viewer(access, result, key+f"viewer_{index}", versions=payload.get("versions"))
    request_details(job)
    export_revision = hashlib.sha256(json.dumps([job["status"], job["payload"], job["result"], decisions], sort_keys=True).encode()).hexdigest()
    with st.container(key="customer_export_actions"):
        a, b = st.columns(2)
        with a:
            private_media.download(st, access, "Export CSV", lambda: exports(access, job["id"])[0],
                                   filename="financial_review.csv", mime="text/csv", key=key+"csv", revision=export_revision)
        with b:
            private_media.download(st, access, "Export readable report", lambda: exports(access, job["id"])[1],
                                   filename="financial_review.html", mime="text/html", key=key+"report", revision=export_revision)
        with st.expander("Advanced export"):
            private_media.download(st, access, "Download review JSON", lambda: exports(access, job["id"])[2],
                                   filename="financial_review.json", mime="application/json", key=key+"json", revision=export_revision)
            st.caption("Includes model/version metadata when available. Confidence values in raw results are uncalibrated.")


def _review_preview(job):
    payload = json.loads(job["payload"])
    claim = " ".join(str(payload.get("claim") or "").split())
    if not claim:
        results = json.loads(job["result"]).get("results", [])
        claim = " ".join(str(results[0].get("claim_text") or "").split()) if results else ""
    return claim[:90]+("…" if len(claim) > 90 else "")


def go_to_area(key, area):
    st.session_state[key+"area"] = area


def _saved_review_label(job):
    name = json.loads(job["payload"]).get("name") or "Financial review"
    created = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(job["created"]))
    return f"{created} · {name} · {job['status']} · {_review_preview(job)} · {job['id'][:8]}"


def reviews_page(access, key, connected=True):
    documents = store.documents(access)
    reviews = store.jobs(access, "verify")
    ready = [d for d in documents if d["status"] == "ready"]
    st.header("Reviews")
    if not ready:
        if not documents:
            st.subheader("Get started")
            st.markdown("1. Connect your OpenRouter key in **Settings** and choose your models.")
            st.markdown("2. Upload a PDF in **Documents**; processing continues while you are away.")
            st.markdown("3. Return here, enter a claim with its reporting period, and select **Check figures**.")
            if not connected:
                st.info("Connect your OpenRouter key in Settings first. Your own OpenRouter account pays for model requests.")
        else:
            st.info("No report is ready yet. Check Documents for its processing status; you can leave this page while it processes.")
        st.button("Open Documents", key=key+"empty_reviews_documents",
                  on_click=go_to_area, args=(key,"Documents"))
    else:
        with st.expander("New review", expanded=not reviews):
            ids = [d["id"] for d in ready]
            labels = resource_labels(ready)
            if st.session_state.get(key+"active_document") not in ids:
                st.session_state[key+"active_document"] = ids[0]
            active = st.selectbox("Active source", ids, format_func=labels.__getitem__, key=key+"active_document")
            st.session_state[key+"additional"] = [d for d in st.session_state.get(key+"additional", []) if d in ids and d != active]
            more = st.multiselect("Additional sources (optional)", [d for d in ids if d != active], format_func=labels.__getitem__, max_selections=2, key=key+"additional",
                                  help="Name the company in your claim when checking multiple reports.")
            document_context(access, next(d for d in ready if d["id"] == active))
            review_composer(access, key, [active]+more, connected)
    mapping = {j["id"]: j for j in reviews}
    # This non-widget key survives Streamlit cleaning up the previous page's widgets.
    requested = st.session_state.pop(key+"open_review_request", None)
    if requested is not None:
        if requested not in mapping:
            st.error("The selected saved review is unavailable in this workspace. Choose another review in History.")
            return
        st.session_state[key+"selected_review"] = requested
        st.session_state[key+requested+"filter"] = "All"
    if reviews:
        ids = [j["id"] for j in reviews]
        if st.session_state.get(key+"selected_review") not in ids:
            st.session_state[key+"selected_review"] = ids[0]
        selected = st.selectbox("Saved reviews", ids, format_func=lambda j: _saved_review_label(mapping[j]), key=key+"selected_review")
        review_detail(access, store.get_job(access, selected), key+selected)


def open_saved_review(access, key, job_id):
    _ensure_access(access)
    try:
        job = store.get_job(access, job_id)
        if job["kind"] != "verify":
            raise PermissionError("Review unavailable.")
    except (PermissionError, ValueError):
        st.session_state.pop("customer_prepared_download", None)
        st.rerun()
        return
    st.session_state[key+"selected_review"] = job_id
    st.session_state[key+"open_review_request"] = job_id
    st.session_state[key+job_id+"filter"] = "All"
    st.session_state[key+"area"] = "Reviews"


def history_page(access, key):
    st.header("History")
    reviews = store.jobs(access, "verify")
    if not reviews:
        st.info("No saved reviews yet. Create a review from Reviews when a source is ready.")
        return
    st.dataframe([{"Review": json.loads(j["payload"]).get("name"), "Claim": _review_preview(j), "Status": j["status"],
                   "Created": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(j["created"])), "ID": j["id"]}
                  for j in reviews], hide_index=True)
    mapping = {j["id"]: j for j in reviews}
    if st.session_state.get(key+"history_review") not in mapping:
        st.session_state[key+"history_review"] = reviews[0]["id"]
    selected = st.selectbox("Open a saved review", list(mapping),
                            format_func=lambda j: _saved_review_label(mapping[j]),
                            key=key+"history_review")
    st.button("Open review", key=key+"history_open", on_click=open_saved_review, args=(access, key, selected))
    st.caption("Saved results, decisions and notes remain available after signing in again. Exports use the latest saved review.")


def run(access):
    _ensure_access(access)
    key = "customer_"+access.workspace+"_"
    st.title("Financial claim review")
    st.caption("Check financial claims against original reports and open the cited evidence.")
    try:
        connected = bool(model_connections.metadata(access))
    except PermissionError:
        st.rerun()
        return
    revision = st.session_state.get(key+"render_revision", 0)+1
    st.session_state[key+"render_revision"] = revision
    live_updates(access, key, revision)
    if st.button("Refresh status", key=key+"refresh", help="Optional fallback; progress and results update automatically."):
        st.rerun()
    area = navigation(key)
    try:
        if area == "Documents":
            documents_page(access, key, connected=connected)
        elif area == "Reviews":
            reviews_page(access, key, connected=connected)
        else:
            history_page(access, key)
    except (PermissionError, ValueError) as exc:
        st.error(str(exc))
    except Exception:
        st.error("This action could not be completed. Refresh or contact the administrator.")
