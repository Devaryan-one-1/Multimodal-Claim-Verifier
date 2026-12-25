# Code reorganization plan

This document proposes a folder layout for future implementation. The project will keep two Streamlit applications. The customer dashboard will continue to serve customer workflows, and the internal dashboard at `app/main.py` will remain available to the maintainer for testing and evaluation. Both will call the same backend for document processing and claim verification.

## Entry points to keep

| Entry point | Purpose |
| --- | --- |
| [`app/customer_main.py`](../app/customer_main.py) | Customer-facing Streamlit app for sign-in, workspace access, uploads, reviews, citations, History, and exports. |
| [`app/main.py`](../app/main.py) | Private Streamlit dashboard for testing documents and claims, inspecting evidence and calculations, and running evaluations. |
| [`app/pilot_worker.py`](../app/pilot_worker.py) and [`app/pilot_task.py`](../app/pilot_task.py) | Background worker and child process for queued customer jobs. |
| [`app/pilot_admin.py`](../app/pilot_admin.py) | Operator commands for customer workspace administration. |

Keep the existing launch paths during the migration so that local commands and deployment scripts can continue to use them. Run either dashboard from the repository root in the project’s Python environment.

```powershell
python -m streamlit run app/customer_main.py
python -m streamlit run app/main.py
```

## Proposed layout

```text
app/
  customer_main.py             # Customer Streamlit entry point
  main.py                      # Private Streamlit testing entry point
  pilot_worker.py              # Worker supervisor entry point
  pilot_task.py                # Job subprocess entry point
  pilot_admin.py               # Operator entry point

  frontend/
    customer/
      navigation.py           # Customer pages and routing
      sign_in.py              # Sign-in and account recovery forms
      documents.py            # Upload, process, refresh, and delete controls
      reviews.py              # Claim form, job status, verdicts, and decisions
      history.py              # Saved review list and reopening
      source_viewer.py        # PDF pages, citations, and highlights
      download_controls.py    # PDF and export preparation and download widgets
      settings.py             # Customer model connection settings
      session_state.py        # Workspace selection and draft state
      layout.py               # Customer layout and responsive presentation
    internal/
      workspace.py            # Maintainer dashboard and navigation
      document_testing.py    # Manual uploads and extraction testing
      claim_testing.py       # Manual claim runs and inspection tools
      evaluation.py          # Benchmark and coverage views
      model_settings.py      # Internal model controls
    shared/
      evidence.py             # Presentation components used by both dashboards
      calculation.py         # Calculation display

  backend/
    accounts/
      authentication.py       # Supabase client, identity and session verification
      access.py               # Workspace membership and authorization
      model_connections.py    # Saved customer provider credentials and model options
    documents/
      service.py              # Document lifecycle and processing requests
      extraction/             # Separate modules for text, OCR, tables, and charts
    verification/
      pipeline.py             # Review orchestration
      claim_parser.py         # Claim interpretation and reporting periods
      financial_calculations.py
      source_conflicts.py     # Resolve conflicting evidence and retain citations
      langgraph_review.py     # LangGraph review workflow
    retrieval/                # Embeddings, keyword search, vector search, reranking
    reviews/
      service.py              # Review records, History queries, and decisions
      exports.py              # CSV, HTML, and JSON generation
    jobs/
      queue.py                # Submission, retry, and job status
      worker.py               # Supervisor, locks, deadlines, and heartbeat
      tasks.py                # Process, verify, and delete job handlers
    storage/
      local_db.py             # Local SQLite adapter
      cloud_db.py             # Supabase Postgres adapter
      cloud_files.py          # Private object storage and source file lifecycle
      checkpoints.py         # Review checkpoint storage
    providers/                # OpenRouter and other model clients and settings
    evaluation/               # Benchmark datasets, scoring, and evaluation logic

deploy/                       # Container and hosting configuration
supabase/                     # Database schema
scripts/                      # Maintenance and operational tools
tests/                        # Regression tests and synthetic fixtures
docs/                         # Architecture and operating guides
```

Use separate files for functions with distinct responsibilities. Keep related helpers next to the feature they serve. For example, a review screen can display a calculation, while the calculation and verdict are produced by the backend. The backend owns authorization, job execution, persistence, and export generation. Keep shared Streamlit components presentation-only so both dashboards can use them without inheriting each other’s navigation, settings, or access.

## Where the current code fits

| Current area | Proposed placement |
| --- | --- |
| [`app/pilot/ui.py`](../app/pilot/ui.py) and [`app/pilot/responsive.py`](../app/pilot/responsive.py) | Split customer screens, polling, source viewing, and layout inside `frontend/customer/`. |
| [`app/pilot/auth.py`](../app/pilot/auth.py) | Put forms and session-state updates in the customer frontend. Put Supabase identity verification and workspace authorization in `backend/accounts/`. |
| [`app/pilot/store.py`](../app/pilot/store.py), [`app/pilot/private_media.py`](../app/pilot/private_media.py), and [`app/pilot/exports.py`](../app/pilot/exports.py) | Route data access to the document, review, job, and storage modules. Keep permission checks on backend reads and writes. Place prepared-download widgets and session state in the frontend. |
| [`app/ui/`](../app/ui/), [`app/pages/`](../app/pages/), and [`app/evaluation/`](../app/evaluation/) | Keep the internal workspace, document viewer, and evaluation screens with `frontend/internal/`. Place reusable presentation components in `frontend/shared/` and evaluation logic in `backend/evaluation/`. |
| [`app/extraction/`](../app/extraction/), [`app/pipelines/`](../app/pipelines/), [`app/verification/`](../app/verification/), [`app/retrieval/`](../app/retrieval/), and [`app/services/`](../app/services/) | Move existing logic by responsibility. Reuse the text, table, chart, retrieval, and verification modules that already have clear boundaries. |

## Implementation order for later

1. **Separate the screens first.** Keep both Streamlit entry points and existing navigation. Move one customer feature at a time, then group the internal testing screens and evaluator controls under the internal frontend.
2. **Separate the backend by responsibility.** Move document services, verification, retrieval, storage, and the job system in small changes. Keep existing import paths available until their callers and tests have moved. Let each UI call the appropriate backend service.
3. **Check compatibility before changing packaging.** Review the current [Dockerfile](../Dockerfile), [deployment entry point](../deploy/entrypoint.py), and [Vercel config](../vercel.json) for import and file paths affected by the move. Verify that the customer image contains the customer dashboard and worker with their required dependencies, and that the internal dashboard and previews remain private. Preserve the existing database schema, private file paths, job payloads, and saved review access. Check whether moved files affect source fingerprints used by in-flight jobs and checkpoints.

## Checks for the future refactor

- Launch both Streamlit apps using the existing commands. Verify customer sign-in and navigation, then run document and claim testing in the private dashboard.
- Run the existing [regression suite](../tests/) and test a customer review from upload through the worker to citations, History, and export. Reopen a review saved before the refactor.
- Check workspace isolation, session switching, and private downloads with disposable customer accounts. Verify the worker processes jobs and resumes eligible work with the existing storage and checkpoint rules.
- Build the customer image and check both the web and worker entry points. Verify the customer image and its accessible routes exclude internal testing and evaluation screens.
