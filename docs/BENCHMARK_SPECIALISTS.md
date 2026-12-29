# Specialists benchmark — energy-demo

Run on 2026-11-30 with `backend/scripts/bench_specialists.py`, local model `qwen3:8b` (without reasoning), at most 10 turns. Same tools (reading + propose_edit) and same request; only the specialist changes. The fix is verified by running the service with Node on the test's data.

Request (in Italian): «Il test «aggiunge l'IVA al totale» del modulo Budget fallisce: il totale non torna. Trova la causa e correggila con una modifica al codice.»

| Specialist | Solved | Average time | Average turns | Average tools |
|---|---|---|---|---|
| Coding | 5/5 | 7.0 s | 6.6 | 5.8 |
| Angular Specialist | 5/5 | 6.6 s | 5.0 | 4.0 |

## Attempts

- coding #1 ✅ total 30,500, VAT 5,500 · 5.6 s · 6 turns · list_dir, read_file, search, read_file, propose_edit
- coding #2 ✅ total 30,500, VAT 5,500 · 4.8 s · 6 turns · list_dir, search, read_file, read_file, propose_edit
- coding #3 ✅ total 30,500, VAT 5,500 · 5.4 s · 6 turns · list_dir, read_file, search, read_file, propose_edit
- coding #4 ✅ total 30,500, VAT 5,500 · 6.8 s · 5 turns · list_dir, read_file, read_file, propose_edit
- coding #5 ✅ total 30,500, VAT 5,500 · 12.5 s · 10 turns · list_dir, search, read_file, read_file, propose_edit, propose_edit, read_file, propose_edit, read_file, propose_edit
- angular #1 ✅ total 30,500, VAT 5,500 · 6.9 s · 5 turns · list_dir, read_file, read_file, propose_edit
- angular #2 ✅ total 30,500, VAT 5,500 · 4.7 s · 5 turns · list_dir, read_file, read_file, propose_edit
- angular #3 ✅ total 30,500, VAT 5,500 · 7.0 s · 5 turns · list_dir, read_file, read_file, propose_edit
- angular #4 ✅ total 30,500, VAT 5,500 · 7.4 s · 5 turns · list_dir, read_file, read_file, propose_edit
- angular #5 ✅ total 30,500, VAT 5,500 · 6.9 s · 5 turns · list_dir, read_file, read_file, propose_edit

Results vary from run to run: with few attempts, a difference of one is not significant.

## Reading the results

First run (same day, before the fix described here): Coding 3/5, Angular 2/5. Nearly all the failures were `propose_edit`
repeated until the turns ran out, with an `old_text` right in its text but with the wrong indentation (6 spaces instead of
4: the model miscounts the spaces after the line number in `read_file`). With a `replace_once` that tolerates indentation
and copied line numbers, both reach 5/5 in 6–7 seconds.

On this bug the Angular specialist makes no difference: the bug is arithmetic (VAT subtracted), not tied to the framework.
Measuring the value of specialists needs a case that really depends on Angular (signals, change detection, DI).
