"""Stable dashboard service boundary. Existing result and callback contracts stay intact."""
from __future__ import annotations


def process_document(*args, **kwargs):
    from backend.pipelines.document_pipeline import process_document as run
    return run(*args, **kwargs)


def saved_documents():
    from backend.pipelines.document_pipeline import saved_documents as load
    return load()


def verify_claims(claim_text, document_ids, reporter=None):
    from backend.verification.pipeline import verify_claims as run
    return run(claim_text, document_ids, reporter=reporter)


def aggregate_verdict(results):
    from backend.verification.pipeline import aggregate_verdict as aggregate
    return aggregate(results)


def render_page(*args, **kwargs):
    from backend.documents.extraction.image_renderer import render_page as render
    return render(*args, **kwargs)
