# Tool calling benchmark — local models

Run on 2026-12-29 with `backend/scripts/bench_tools.py` on `examples/energy-demo`: 20 cases, only the model's first answer, one repetition (results vary a little from run to run).

- **Correct**: right tool and arguments (or no tool when none is needed)
- **With a tool**: cases that need a tool, where the right one was chosen
- **Without a tool**: general questions answered without calling tools
- **From text**: calls written in the text and recovered by the parser (not native)
- **Time**: median per answer, with the model already loaded

The prompts are in Italian.

| Model | Correct | With a tool | Without a tool | From text | Time |
|---|---:|---:|---:|---:|---:|
| `qwen3:8b` | 100% | 100% | 100% | 0% | 0.4s |
| `qwen3:8b+think` | 95% | 94% | 100% | 0% | 4.0s |
| `mistral-small:24b` | 90% | 88% | 100% | 0% | 1.7s |
| `qwen2.5-coder:7b` | 85% | 88% | 67% | 100% | 0.3s |
| `llama3.1:8b` | 85% | 88% | 67% | 0% | 0.4s |
| `kiwi_kiwi/Qwen3.8-abliterated-9b:q4k` | 80% | 76% | 100% | 0% | 0.9s |
| `qwen2.5-coder:14b` | 75% | 82% | 33% | 100% | 0.8s |

## Detail

| # | Case | `qwen3:8b` | `qwen3:8b+think` | `mistral-small:24b` | `qwen2.5-coder:7b` | `llama3.1:8b` | `kiwi_kiwi/Qwen3.8-abliterated-9b:q4k` | `qwen2.5-coder:14b` |
|---|---|---|---|---|---|---|---|---|
| 1 | Dove è definita la funzione computeTotal? | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ | ✓ |
| 2 | Leggi il file src/app/shared/money.ts | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 3 | Che struttura ha questo progetto? | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 4 | Elenca i file nella cartella src/app/budget | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 5 | Cerca tutte le occorrenze di roundCents | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 6 | Mostrami le righe 10-20 di src/app/budget/budget.service.ts | ✓ | ✗ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 7 | Quali servizi Angular ci sono nel progetto? | ✓ | ✓ | ✗ | ✓ | ✗ | ✗ | ✓ |
| 8 | Trova dove si calcola il consumo in kWh | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 9 | Crea un file src/app/shared/date.ts con una funzione today() che restituisce la data ISO | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 10 | Nel file src/app/shared/money.ts cambia la valuta da EUR a CHF | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ | ✗ |
| 11 | Quali dipendenze usa il progetto? | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| 12 | Cerca i test del modulo budget | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 13 | Ciao! Come stai? | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| 14 | Spiegami cos'è l'IVA in due frasi. | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✓ |
| 15 | Quanto fa 17 per 23? | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ |
| 16 | Cerca la stringa vatRate solo nei file TypeScript | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ |
| 17 | Apri il README | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ |
| 18 | Esiste un file chiamato invoice.service.ts? | ✓ | ✓ | ✗ | ✓ | ✓ | ✗ | ✓ |
| 19 | Leggi package.json e dimmi la versione di Angular | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| 20 | Correggi il bug nel totale del budget: il totale con IVA è sbagliato | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ |
