# Multimodal Financial Claim Verifier

Verify financial claims against PDF reports and inspect the original evidence behind each verdict. The Streamlit dashboard accepts natural-language claims, checks text, tables, charts, and footnotes, and opens citations at the relevant PDF page. Python calculates reported values, growth, margins, ratios, CAGR, and percentage-point changes from validated source inputs.

## Demo use

This is a project demo. Use sample documents only. Please don't upload confidential files or enter personal API keys.

The cloud image scanned on 6 December 2026 was built from commit `a6a2599` and runs Debian 13.8 (Trixie). The Python dependency audit passed. The image assessment left 79 unresolved Debian package findings (43 medium, 33 low, and 3 unknown), with zero high or critical. The production security check remains blocked. [Docker verification and scan reports](https://github.com/Devaryan-one-1/Multimodal-Claim-Verifier/actions/runs/47641868874/artifacts/15985360097)

## Review workflow

1. Upload a PDF. A background worker validates it, extracts evidence, and builds the search index.
2. Select a ready report and submit a claim. The verifier interprets each assertion and resolves the metric, reporting period, and units before running the evidence checks.
3. Inspect the verdict and citations. The PDF viewer opens the source page and highlights the cited region when coordinates are available.
4. Record a reviewer decision, reopen the review from History, or export the results as CSV.

The customer dashboard supports `SUPPORTED`, `CONTRADICTED`, `UNKNOWN`, and `SOURCE_CONFLICT`, including a possible source conflict warning when comparable evidence differs in wording. Provider errors and rate limits pause the job with retry diagnostics. A completed `UNKNOWN` means the available evidence was insufficient for the requested claim.

## Architecture

```mermaid
flowchart LR
    UI["Streamlit customer dashboard"] --> Queue["Workspace-scoped job queue"]
    Queue --> Worker["Worker supervisor and job subprocess"]
    Worker --> Ingest["PDF extraction and indexing"]
    Ingest --> Index["Evidence catalog and search index"]
    Worker --> Interpret["Claim interpretation"]
    Interpret --> Review["Custom or LangGraph review runner"]
    Index --> Review
    Review --> Checks["Text, table, and chart checks"]
    Checks --> Verdict["Python calculations, scope checks, and cited verdict"]
    Verdict --> History["Saved review and History"]
```

| Component | Role |
| --- | --- |
| [Customer dashboard](app/customer_main.py) | Supabase sign-in, workspace access, document uploads, reviews, and History |
| [Worker supervisor](app/pilot_worker.py) and [job subprocess](app/pilot_task.py) | Process queued work, record heartbeats, and support explicit retry |
| [Document pipeline](app/backend/pipelines/document_pipeline.py) | Extract text and layout, process tables and charts, and index evidence |
| [Verification pipeline](app/backend/verification/pipeline.py) | Interpret claims, retrieve and rerank evidence, and reconcile findings |
| [Grounded numerical checks](app/backend/verification/grounded_numeric.py) | Validate source addresses, metrics, periods, and units before arithmetic |
| [LangGraph runner](app/backend/verification/langgraph_review.py) | Coordinate the same evidence checks with durable checkpoints |
| [Internal evaluation dashboard](app/main.py) | Run research and evaluation workflows in a private environment |

The customer service can use **SQLite, local files, and Chroma** for local storage or **Supabase Postgres, pgvector, and private object storage** for cloud storage. Gemini supplies embeddings, with `gemini-embedding-001` and 768 dimensions as the repository defaults. Customers save their own OpenRouter connection in the authenticated app. The worker reads the encrypted connection bound to each request. [Storage configuration](docs/SUPABASE_STORAGE.md) · [Model connection setup](docs/CUSTOMER_BYOK.md)

## Run the customer app locally

Run these commands from the repository root in PowerShell. For a new environment, use Python 3.12 to match the release image.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
```

Configure Supabase sign-in and the server settings in your local `.env`. Choose `CUSTOMER_STORAGE=local` for local documents and jobs. The customer dashboard still uses Supabase for authentication. For a Supabase-backed database and storage bucket, install `requirements-production.txt` and follow the cloud storage guide. Keep database credentials, server keys, the Google embedding key, and the encryption master key private. [Sign-in setup](docs/SUPABASE_SETUP.md) · [Supabase storage setup](docs/SUPABASE_STORAGE.md)

Start the dashboard:

```powershell
& .\.venv\Scripts\python.exe -m streamlit run app/customer_main.py
```

In a second terminal, start one worker for the same store:

```powershell
& .\.venv\Scripts\python.exe -B app/pilot_worker.py
```

Open `http://localhost:8501`. Sign in, grant workspace access if needed, and save an OpenRouter connection before submitting a document or review. The dashboard and worker should use the same storage configuration and model limits. [Workspace and worker setup](docs/CUSTOMER_SETUP.md) · [OpenRouter BYOK](docs/CUSTOMER_BYOK.md)

### Enable LangGraph

Set `CUSTOMER_REVIEW_RUNNER=langgraph` in the worker environment. The custom runner is the default. New reviews use the selected runner, and resumed jobs keep the runner and storage backend recorded at the start. A completed LangGraph review shows its runner under **Models and request details**.

- **Local SQLite:** Install `requirements-langgraph.txt` for the SQLite checkpointer.
- **Supabase Postgres:** Install `requirements-production.txt` and run `deploy/setup_graph_checkpoints.py` against the intended database before starting the worker. The installer creates the private `verifier_graph` schema.

The graph saves progress by subclaim. If a check fails, retry can reuse completed steps. A completed Supabase subclaim removes its graph checkpoint in the same transaction that saves its result. [LangGraph setup and comparison tests](docs/LANGGRAPH_PROTOTYPE.md)

## Example reviews

The repository includes four synthetic PDFs with known verdicts and citation targets. [Fixture files and claims](tests/fixtures/worker_rollout/README.md) · [Expected results](tests/fixtures/worker_rollout/cases.jsonl)

| Fixture | Claim about 2026 consolidated revenue | Expected result |
| --- | --- | --- |
| Fern Quay | USD 173 million | `UNKNOWN`. Table 4 on page 1 shows the amount. Note 1 on page 2 limits it to the retail segment. |
| Mill Beck | USD 137 million | `SUPPORTED`. Table 2 and its note on page 1 establish the consolidated scope. |
| Aster Vale | USD 118 million | `SOURCE_CONFLICT`. Page 1 reports USD 118 million, and the comparable chart on page 2 reports USD 141 million. |
| Red Tarn | USD 133 million | `CONTRADICTED` with a possible source conflict warning. The page 1 text takes priority at USD 118 million, and the page 2 chart at USD 133 million remains cited. |

## Verification and release status

- **Offline suite:** The 30 November 2026 run recorded 813 passes and five skips. Three skips were live provider tests and two required a disposable PostgreSQL server.
- **Live Fern Quay:** The local dashboard and Supabase-backed custom runner produced `UNKNOWN` on attempt two with both expected citations. Offline replay produced the same verdict and citations with both runners. Live LangGraph parity was still open at the recorded checkpoint.
- **Production release:** On hold after the container image scan. The local dashboard and worker startup were verified against Supabase. Hosted review completion and recovery still require acceptance checks. [Docker workflow](docs/GITHUB_DOCKER_CHECKS.md) · [Image findings](docs/DOCKER_VULNERABILITIES.md) · [Vercel deployment](docs/DEPLOY_VERCEL.md)

Run the offline suite from the repository root:

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements-langgraph.txt
$env:CUSTOMER_STORAGE = 'local'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:CHART_AGENT_LIVE = '0'
$env:TEXT_AGENT_LIVE = '0'
$env:LANGGRAPH_TEST_POSTGRES_URL = ''
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests
```

The LangGraph test dependencies include the SQLite checkpointer. PostgreSQL tests use disposable fixture databases and simulated provider responses. [Test setup](docs/LANGGRAPH_PROTOTYPE.md)

### Historical retrieval baseline

The completed October 2026 retrieval run `20261023_110510_e9ec5804(1).json` used 75 complete claims and 49 subclaims with positive gold evidence. Recall measures the share of gold evidence retrieved. MRR@20 measures the rank of the first correct item within the retrieval window.

| Query level / stage | Recall@5 | Recall@10 | MRR@20 |
| --- | ---: | ---: | ---: |
| Complete claims / initial | 46.67% | 61.33% | 0.3300 |
| Complete claims / reranked | 43.33% | 60.67% | 0.2839 |
| Subclaims / initial | 42.86% | 57.14% | 0.3207 |
| Subclaims / reranked | 51.02% | 61.22% | 0.3493 |

The run excluded 25 complete claims and 11 subclaims without positive gold evidence. It predates the current verifier. Reranking improved subclaim retrieval and reduced complete-claim retrieval on this run. Current end-to-end verdict accuracy, citation accuracy, and numerical accuracy still need a completed evaluation with human grounding review. Report completion coverage alongside accuracy and track operational pauses separately.

## Limitations

- OCR and chart extraction can miss or misread labels. Numerical chart verification requires an explicit source value, period, and unit.
- Footnote ownership, fiscal period boundaries, unclear currencies, and incomplete tables can leave a claim unresolved.
- Normalized calculations depend on source precision and use floating-point arithmetic. Model confidence is uncalibrated.
- The hosted rollout still needs two-account access checks and an isolated restore of Postgres records and private PDF objects. [Customer acceptance](docs/CUSTOMER_ACCEPTANCE.md) · [Storage and recovery](docs/SUPABASE_STORAGE.md)
