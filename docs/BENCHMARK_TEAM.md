# Work table benchmark — energy-demo

Run on 2026-12-01 with `backend/scripts/bench_team.py`: default table (coordinator and 7 agents), all on local `qwen3:8b`, in-memory database, copy of the project. Proposals are applied in order and the fix is verified by running the service with Node.

Request (in Italian): «Il test «aggiunge l'IVA al totale» del modulo Budget fallisce: il totale non torna. Trova la causa, correggila con una modifica al codice e fai controllare la correzione.»

| Measure | Value |
|---|---|
| Successful fix | **4/4** |
| Average time | 328 s |
| Tasks per job (succeeded/total) | 3.8/4.0 |
| Tokens per job | 69,322 |
| Reviews (OK/total) | 4/6 |
| Replanned jobs | 1/4 |
| Reviews verified with evidence | 4/4 |
| Tasks with a structured handoff | 9/16 |
| Proposals applied/in conflict | 6/0 |

## Attempts

- #1 ✅ total 30,500, VAT 5,500 · 247 s · plan: Leo, Max, Vera · tasks 3/3 · reviews ['OK'] · 48909 tokens · proposals 1 applied, 0 in conflict · verification verified · handoffs 2
- #2 ✅ total 30,500, VAT 5,500 · 486 s · plan: Leo, Max, Vera · tasks 7/7 · reviews ['to fix', 'to fix', 'OK'] · 142227 tokens · proposals 3 applied, 0 in conflict · verification verified · handoffs 4
- #3 ✅ total 30,500, VAT 5,500 · 358 s · plan: Dario, Max, Vera · tasks 2/3 · reviews ['OK'] · 33515 tokens · proposals 1 applied, 0 in conflict · verification verified · handoffs 1 · replanned
- #4 ✅ total 30,500, VAT 5,500 · 221 s · plan: Leo, Max, Vera · tasks 3/3 · reviews ['OK'] · 52639 tokens · proposals 1 applied, 0 in conflict · verification verified · handoffs 2

Few attempts: a difference of one is not significant. Times include loading the model and the coordinator's summary.

## Reading the results

First benchmark with the energy-demo tests **runnable in the sandbox** (Jest with ts-jest) and with the cap on a single
model answer (12,288 tokens).

| | Without runnable tests (5 attempts) | With the tests (4 attempts) |
|---|---|---|
| Successful fix | 5/5 | 4/4 |
| Reviews **verified with evidence** | 0/5 | **4/4** |
| Average time | 219 s | 328 s |
| Tokens per job | 78,877 | 69,322 |
| Structured handoffs | 12/21 | 9/16 |

- **"Verified" for the first time:** in all 4 jobs the review rests on `npm test` actually run in the sandbox, and passed. Two
  *to fix* rounds (in #2) had real evidence: the tests were failing.
- **Time goes up:** installing the dependencies in a new sandbox at every attempt and running the tests takes time, and #2 went
  through three review rounds (486 s).
- **The cap per answer was hit once,** in #3: an answer cut at 12,288 tokens instead of an endless loop. It is the failed task of
  #3 (2/3), recovered by replanning. In the previous benchmark, before the cap, a single answer had gone on for 50 minutes
  (162,609 tokens) and had blocked Ollama for another application too.
- **#3** has a different plan (Dario, debug, instead of Leo): the coordinator chooses, and the result is the same.
