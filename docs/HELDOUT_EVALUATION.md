# Verification on new text reports

Run on 1 December 2026. Silver Fen and Linden Wharf are new synthetic PDFs with separate pages for consolidated revenue and operating income. The six labelled claims cover supported and contradicted amounts and a metric absent from the reports.

All runs used native PDF extraction, local Chroma storage and BM25/vector retrieval with deterministic token embeddings. The harness bypassed neural reranking and disabled OCR and chart extraction. The saved-index phase reused the processed artifacts and asserted that PDF text extraction did not run again. The LangGraph pass used its local SQLite checkpointer. These checks cover the local text path.

| Runner and mode | Fresh verdicts | Saved-index verdicts | Correct figures | Correct citations | False supports |
| --- | --- | --- | --- | --- | --- |
| Custom, simulated replies | 6/6 | 6/6 | 8/8 | 8/8 | 0/8 |
| LangGraph, simulated replies | 6/6 | 6/6 | 8/8 | 8/8 | 0/8 |
| Custom, free OpenRouter model | 1/1 | 1/1 | 2/2 | 2/2 | — |
| LangGraph, free OpenRouter model | 1/1 | 0/1 | 1/2 | 1/2 | 0/2 |

All 28 attempts completed. The figure and citation denominators cover claims with a required number and source passage. False support uses the completed claims whose gold verdict was something other than SUPPORTED. The live custom sample had no such claim. Scoring compared each citation's document, page, and passage against the generated source.

The live pass sent 14 requests to `nvidia/nemotron-3.5-super-vl:free` with paid fallback disabled. All 14 returned HTTP 200. Review times ranged from 5.4 to 9.8 seconds, excluding indexing. Billing was outside this measurement.

## Live finding

On fresh extraction, LangGraph contradicted the claim that Linden Wharf's 2025 operating income was USD 24 million. It reported USD 29 million and cited page 2. On the saved-index pass, the parsed claim and retrieved records matched the fresh pass. The model declined to select operands for the combined evidence. An individual passage check then calculated the contradiction correctly and retained the citation in its finding, but the displayed result stayed UNKNOWN. At the time of the run, the verifier preserved the combined outcome and invoked reconciliation when both decisive verdict labels were present. [Finding collection and reconciliation](../app/backend/verification/source_conflicts.py) · [Verdict assembly](../app/backend/verification/pipeline.py)

The older chart replay passed eight cases and reproduced the expected historical Aster Vale failure. The clipped chart omitted currency, so its check returned UNKNOWN and the original text was enough to produce SUPPORTED. With complete currency and metric labels, the replay returned SOURCE_CONFLICT and cited both pages. [Historical chart replay](../tests/repro_source_resolution.py)

## Verdict assembly fix

Both runners now carry a sole, validated numeric finding into the final verdict when the completed group check has no calculation or citation. An explicit unresolved conflict blocks the fallback. Footnote scope and incomplete checks still go through their existing handling. The original saved Linden Wharf checkpoint replayed as CONTRADICTED with USD 29 million and the page 2 citation using zero provider calls. Controlled regressions exercised matching and contradictory claims on both runners, as well as unresolved conflicts, multiple findings, provider errors and clarification. [Implementation](../app/backend/verification/pipeline.py) · [Regression cases](../tests/test_langgraph_prototype.py)

The first free-model retest passed on the reused index. The fresh run failed when text verification rejected an invalid evidence ID or number index after correction. On one bounded retry, both phases completed as CONTRADICTED with USD 29 million and page 2. The full offline suite recorded 819 passes and five skips.

## Aster Vale chart refresh

Scale-only points can inherit an explicit currency from their own figure or axis. A relevant printed monetary figure whose saved chart labels are clipped or whose currency is unresolved triggers a refresh prompt, with the chart and any validated findings cited. The original saved Aster Vale record now returns UNKNOWN with pages 1 and 2 on both runners. Restoring the currency alone still triggers refresh while the metric label is clipped.

The **Refresh tables and graphs** action bypasses the visual caches and rereads the saved PDF. In an isolated local run, the free model recovered the printed chart title, USD millions, and the 2026 bar value of 141 from page 2. LangGraph then reported SOURCE_CONFLICT with the USD 118 million prose figure on page 1 and the USD 141 million chart figure on page 2. The run used local test embeddings and bypassed neural reranking. Red Tarn's controlled replay retained CONTRADICTED with both pages and a possible source conflict. [Chart replays](../tests/repro_source_resolution.py) · [Worker fixtures](../tests/fixtures/worker_rollout/README.md)

## Reproduce

Run from the repository root in an environment with the project's local and LangGraph dependencies. Omit `--live` for an offline run. Every invocation requires a new output directory and saves `predictions.jsonl` and `summary.json`.

```powershell
python -B tests/run_heldout_evaluation.py tmp/eval-custom --runner custom
python -B tests/run_heldout_evaluation.py tmp/eval-langgraph --runner langgraph
python -B tests/run_heldout_evaluation.py tmp/eval-free-custom --runner custom --live
python -B tests/run_heldout_evaluation.py tmp/eval-free-langgraph --runner langgraph --live
```

The live setting uses the existing OpenRouter key and limits each run to eight requests to the free model. The two runners use different live claims. Full accuracy evaluation on reviewed real reports, visual extraction, older saved indexes, and the hosted release configuration remains open.
