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

The cloud Docker build targets the Supabase customer path. The local Docker build adds Chroma and supports fixture and restore checks. The repository's Vercel trial configuration keeps worker capacity at zero. See [status](status.md) for deployment evidence and open gates. [Dockerfile](../Dockerfile) · [Vercel configuration](../vercel.json)
