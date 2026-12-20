# Architecture

Reviewed 30 November 2026. The internal and customer interfaces share document and verification logic. Customer jobs run in a separate worker and persist their progress and results to the selected storage backend.

```mermaid
flowchart LR
    C[Customer browser] --> UI[Streamlit customer workspace]
    UI --> Auth[Supabase Auth]
    UI --> Store[Workspace access and job store]
    Store --> W[Worker supervisor and child task]
    I[Internal Streamlit dashboard] --> P[PDF processing]
    I --> V[Claim verification]
    W --> P
    W --> V
    P --> E[Text, table, OCR and chart evidence]
    E --> R[Evidence catalogs and vector index]
    R --> V
    P --> Models[Model and embedding services]
    V --> Models
    V --> Result[Cited verdicts and calculations]
    Result --> I
    Result --> Store
    Store --> H[Customer history, decisions and exports]
```

## Entry points and responsibilities

| Component | Responsibility |
| --- | --- |
| Internal dashboard | Runs document processing, claim review and evaluation workflows directly through application services. Its entry point is intended for the internal environment. [Entry](../app/main.py) · [Workspace](../app/ui/workspace.py) · [Service interface](../app/services/application.py) |
| Customer dashboard | Authenticates the user, checks workspace membership, queues work and displays progress. The same access boundary applies to protected reads and writes, including history and exports. [Entry](../app/customer_main.py) · [Auth](../app/pilot/auth.py) · [Store](../app/pilot/store.py) |
| Worker supervisor and task | A single supervisor owns the queue, sends heartbeats and starts one child task at a time with a deadline. A child processes a PDF, verifies a claim or deletes a document. The store records job attempts, progress, result and checkpoint. Interrupted jobs can pause for explicit retry. [Supervisor](../app/pilot_worker.py) · [Child task](../app/pilot_task.py) |
| Model gateway | Routes text and vision calls, validates structured output and captures request metadata. Embedding and OCR code can use Google services independently. Customer reasoning runs with the connection and model settings selected for the job. [Gateway](../app/services/model_gateway.py) · [Embeddings](../app/retrieval/embeddings.py) · [OCR](../app/extraction/ocr.py) |

## From PDF to review

1. **Build evidence.** Validate the PDF and parse text and layout. Extract tables, apply OCR to weak-text pages when enabled, and scan the configured chart pages. Preserve page references and record extraction limitations. Chunk and embed the evidence before marking the document ready. [Document pipeline](../app/pipelines/document_pipeline.py)
2. **Interpret the claim.** The OpenRouter hybrid path first retrieves context for a structured interpretation. It can fall back to claim-only parsing when initial evidence is insufficient. The Gemini path starts with claim parsing. Preserve individual assertions and their metric, company, amounts, units and comparable periods. [Verification preparation](../app/pipelines/verification_pipeline.py) · [Claim parser](../app/verification/claim_parser.py)
3. **Check the evidence.** Search the selected document evidence, fuse lexical and vector rankings and rerank candidates. Evaluate text, tables and charts, follow relevant footnotes, validate source operands and calculate numerical comparisons in Python. Reconcile scope and conflicts before assembling the result. [Retrieval](../app/retrieval/vector_store.py) · [Verification pipeline](../app/pipelines/verification_pipeline.py) · [Source conflicts](../app/verification/source_conflicts.py)
4. **Save the result.** Record execution status separately from the factual verdict. Customer jobs save source versions, cited pages and calculations so a reviewer can revisit results, add decisions or notes, and export them. Page previews and exports are served through workspace-authorized paths. [Status logic](../app/services/verification_status.py) · [Private media](../app/pilot/private_media.py) · [Exports](../app/pilot/exports.py)

## Storage and retries

| Concern | Local | Supabase |
| --- | --- | --- |
| Workspace records, jobs and decisions | SQLite | Postgres |
| PDFs, extracted evidence and page artifacts | Workspace files | Private object storage plus local working copies used during processing |
| Embeddings | Chroma | pgvector |
| Custom runner progress | Job checkpoints in SQLite | Job checkpoints in Postgres |
| Optional LangGraph progress | SQLite checkpointer | Postgres checkpointer with workspace and job ownership checks |

The custom and LangGraph runners share verification functions. LangGraph checkpoints each subclaim and can resume a failed evidence branch while preserving completed branches. The worker records its runner and storage selection for retries and checks that the saved job still matches the application revision and relevant inputs. [Storage overview](../docs/SUPABASE_STORAGE.md) · Runner design · [Worker task](../app/pilot_task.py)

Supabase stores LangGraph checkpoints in the private `verifier_graph` schema. Checkpoint writes require workspace membership and the active job attempt. The worker retains paused checkpoints for retry and clears completed subclaim state when it publishes the result. Checkpoint storage · Runner design

The OpenRouter gateway routes claim parsing and reporting-period selection to a fixed interpretation model. Evidence checks have their own model selection. If the provider supplies a retry delay, the job store uses it to determine when the request can be retried. [Model routing](../app/services/model_gateway.py) · [Retry timing](../app/pilot/store.py)

The supervisor and monitor read the same job timeout setting. The supervisor measures an attempt's elapsed runtime with a monotonic clock. The monitor reads the most recent saved progress for each running job and warns once the oldest progress exceeds the timeout plus a 30-second grace period. Shared timeout · [Operator guide](../docs/BETA_INFORMATION.md#operator-checks-during-beta)

The cloud Docker build targets the Supabase customer path. The local Docker build adds Chroma and supports fixture and restore checks. The protected Vercel demo serves the Streamlit dashboard and runs a separate worker in Dublin. Vercel Authentication controls access to the deployment, and Supabase Auth controls access to application workspaces. The worker uses Supabase for its exclusive lock, queue, heartbeat and LangGraph checkpoints. The repository config sets zero instances, and a Vercel scaling override runs one demo instance. [Dockerfile](../Dockerfile) · [Vercel configuration](../vercel.json) · [Deployment evidence](status.md)
