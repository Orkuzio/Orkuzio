# Specialists benchmark — energy-demo

Run on 2026-12-29 with `backend/scripts/bench_specialists.py`, local model `qwen3:8b` (without reasoning), at most 10 turns. Same tools (reading + propose_edit) and same request; only the specialist changes. The fix is verified by running the service with Node on the test's data.

Request (in Italian): «Il test «aggiunge l'IVA al totale» del modulo Budget fallisce: il totale non torna. Trova la causa e correggila con una modifica al codice.»

| Specialist | Solved | Average time | Average turns | Average tools |
|---|---|---|---|---|
| Coding | 5/5 | 6.1 s | 6.2 | 5.2 |
| Angular Specialist | 5/5 | 6.7 s | 6.4 | 5.4 |

## Attempts

- coding #1 ✅ total 30,500, VAT 5,500 · 8.0 s · 8 turns · list_dir, search, search, list_dir, read_file, read_file, propose_edit
- coding #2 ✅ total 30,500, VAT 5,500 · 7.1 s · 5 turns · list_dir, read_file, read_file, propose_edit
- coding #3 ✅ total 30,500, VAT 5,500 · 6.0 s · 8 turns · list_dir, search, search, list_dir, read_file, read_file, propose_edit
- coding #4 ✅ total 30,500, VAT 5,500 · 4.5 s · 5 turns · list_dir, read_file, read_file, propose_edit
- coding #5 ✅ total 30,500, VAT 5,500 · 4.7 s · 5 turns · list_dir, read_file, read_file, propose_edit
- angular #1 ✅ total 30,500, VAT 5,500 · 6.5 s · 6 turns · list_dir, read_file, read_file, search, propose_edit
- angular #2 ✅ total 30,500, VAT 5,500 · 7.1 s · 7 turns · list_dir, read_file, read_file, search, read_file, propose_edit
- angular #3 ✅ total 30,500, VAT 5,500 · 7.4 s · 6 turns · list_dir, read_file, read_file, search, propose_edit
- angular #4 ✅ total 30,500, VAT 5,500 · 6.6 s · 7 turns · list_dir, read_file, read_file, read_file, read_file, propose_edit
- angular #5 ✅ total 30,500, VAT 5,500 · 5.9 s · 6 turns · list_dir, read_file, read_file, search, propose_edit

Results vary from run to run: with few attempts, a difference of one is not significant.

Same result as on 2026-11-30 (5/5 and 5/5). The bug is arithmetic, so the Angular specialist makes no difference here.
