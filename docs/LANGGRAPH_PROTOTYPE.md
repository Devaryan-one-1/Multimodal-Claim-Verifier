# LangGraph orchestration comparison

The LangGraph runner starts with one interpreted assertion. It reuses the hybrid verifier's retrieval, numeric checks, footnote linking, and verdict assembly. Local jobs checkpoint in SQLite. Supabase jobs checkpoint in Postgres. Each subclaim gets its own graph thread. The review worker records the runner selected on the first attempt and reuses it on retry.

```mermaid
flowchart LR
    I[Interpreted claim] --> R[Retrieve and rank evidence]
    R --> T[Text]
    R --> B[Table]
    R --> C[Chart]
    T --> P[Plan footnote follow-up]
    B --> P
    C --> P
    P -->|Linked question| F[Check footnote]
    F --> V[Assemble cited verdict]
    P -->|No follow-up needed| V
```

Run from the repository root with the project virtual environment. The install places the optional dependencies in the workspace. The tests use simulated retrieval and model replies and temporary SQLite checkpoints.

```powershell
& '..\venv\Scripts\python.exe' -B -m pip install --target tmp/langgraph-deps -r requirements-langgraph.txt
if ($LASTEXITCODE -ne 0) { throw 'Optional dependency installation failed.' }

$previousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = (Resolve-Path 'tmp/langgraph-deps').Path
    $env:CUSTOMER_STORAGE = 'local'
    & '..\venv\Scripts\python.exe' -B -m unittest discover -s tests -p 'test_langgraph*.py' -v
    if ($LASTEXITCODE -ne 0) { throw 'LangGraph comparison failed.' }
} finally {
    $env:PYTHONPATH = $previousPythonPath
}
```

The comparison checks verdicts, citation IDs and pages, calculations, and conflict decisions against the synthetic cases. The restart test launches a separate process and exits during the Fern Quay footnote call. It resumes with the same graph thread ID and asserts that retrieval and the three evidence checks do not run again.

The worker tests simulate an HTTP 429 and an output truncated by the provider. They check the saved diagnostics and confirm that retry reruns the failed branch while preserving the other branches. A completed retry saves one verdict.

## Run new reviews through LangGraph locally

Use the same local customer data directory for the Streamlit app and the worker. Set `CUSTOMER_STORAGE=local` in both shells. In the worker shell, select LangGraph and start the existing worker after stopping any previous worker for that store.

```powershell
$env:PYTHONPATH = (Resolve-Path 'tmp/langgraph-deps').Path
$env:CUSTOMER_STORAGE = 'local'
$env:CUSTOMER_REVIEW_RUNNER = 'langgraph'
& '..\venv\Scripts\python.exe' -B app/pilot_worker.py
```

Submit a new review in the dashboard and open **Models and request details** to confirm it ran with LangGraph. Set `CUSTOMER_REVIEW_RUNNER=custom` for new work with the original runner. The worker keeps the recorded runner for previously started jobs.

## Enable LangGraph on a Supabase worker

1. Install the worker's pinned production dependencies or build the release image. Run the setup command once with the staging database's owner session-pooler URI in `CUSTOMER_DATABASE_URL`. The setup creates or upgrades a private `verifier_graph` schema with RLS and no browser access. The main storage schema and bucket keep their existing setup.

   ```powershell
   & '..\venv\Scripts\python.exe' -B deploy/setup_graph_checkpoints.py
   ```

2. Set `CUSTOMER_REVIEW_RUNNER=langgraph` on the staging worker, then start it. Startup checks the checkpoint schema before dequeuing work. The worker uses the existing session-pooler connection configuration and saves progress to Postgres using the workspace, job, and subclaim IDs. Checkpoint writes require the current job token and workspace membership.
3. Run the [worker rollout fixtures](../tests/fixtures/worker_rollout/README.md). Check that a restarted worker can retry an interrupted review, that the result appears once in History, and that Fern Quay opens both expected citations. The fixture comparison starts with prepared evidence. A live review verifies the citation against the indexed PDF.

The worker deletes a completed subclaim's graph state in the same transaction that publishes its result. Paused graph state stays available for retry. Include the private checkpoint schema with the database backup while paused reviews need recovery. Changing the runner setting to `custom` applies to new jobs. Keep the same worker revision, LangGraph dependencies, and schema available when resuming a paused LangGraph job.

To run the PostgreSQL retry tests locally, set `LANGGRAPH_TEST_POSTGRES_URL` to the `postgres` database of a disposable loopback-only PostgreSQL server with `anon` and `authenticated` roles. The tests create and remove uniquely named fixture databases. They use the real checkpoint tables and worker flow with simulated provider responses and file storage.
