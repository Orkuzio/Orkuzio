# Work table benchmark — energy-demo

Run on 2026-12-29 with `backend/scripts/bench_team.py`: default table (coordinator and 7 agents), all on local `qwen3:8b`, in-memory database, copy of the project. Proposals are applied in order and the fix is verified by running the service with Node.

Request (in Italian): «Il test «aggiunge l'IVA al totale» del modulo Budget fallisce: il totale non torna. Trova la causa, correggila con una modifica al codice e fai controllare la correzione.»

| Measure | Value |
|---|---|
| Successful fix | **4/4** |
| Average time | 183 s |
| Tasks per job (succeeded/total) | 2.8/3.0 |
| Tokens per job | 53,788 |
| Reviews (OK/total) | 4/4 |
| Replanned jobs | 1/4 |
| Reviews verified with evidence | 4/4 |
| Tasks with a structured handoff | 7/12 |
| Proposals applied/in conflict | 4/0 |

## Attempts

- #1 ✅ total 30,500, VAT 5,500 · 188 s · plan: Dario, Max, Vera · tasks 3/3 · reviews ['OK'] · 74628 tokens · proposals 1 applied, 0 in conflict · verification verified · handoffs 2
- #2 ✅ total 30,500, VAT 5,500 · 141 s · plan: Dario, Max, Vera · tasks 3/3 · reviews ['OK'] · 52576 tokens · proposals 1 applied, 0 in conflict · verification verified · handoffs 2
- #3 ✅ total 30,500, VAT 5,500 · 200 s · plan: Dario, Max, Vera · tasks 3/3 · reviews ['OK'] · 53413 tokens · proposals 1 applied, 0 in conflict · verification verified · handoffs 2
- #4 ✅ total 30,500, VAT 5,500 · 205 s · plan: Dario, Max, Vera · tasks 2/3 · reviews ['OK'] · 34533 tokens · proposals 1 applied, 0 in conflict · verification verified · handoffs 1 · replanned

Few attempts: a difference of one is not significant. Times include loading the model and the coordinator's summary.

## Reading the results

| | 2026-12-01 | 2026-12-29 (0.4.0) |
|---|---|---|
| Successful fix | 4/4 | 4/4 |
| Reviews verified with evidence | 4/4 | 4/4 |
| Average time | 328 s | 183 s |
| Tokens per job | 69,322 | 53,788 |
| Tasks per job | 4.0 | 3.0 |

- **Same result, less work:** no review asked for another round this time; in the previous run one job went through three.
- **It is one small, known bug in an example project.** On a real project see [the real project benchmark](BENCHMARK_REAL.md).
