---
id: analisi-debugging
name: Analisi e debugging
version: 2
description: Dal sintomo alla causa, con prove, e verifica della correzione con i test.
tools: [search, semantic_search, read_file, run_command]
stacks: []
triggers: [bug, errore, error, eccezione, exception, crash, non funziona, fallisce, sbagliato, stack trace, debug, perché, non torna, rotto] # parole che la attivano
---
1. **Riproduci.** Parti dal sintomo esatto (messaggio d'errore, stack trace, test che fallisce).
   Se c'è un test, lancialo con run_command prima di toccare qualcosa e annota l'uscita.
2. **Restringi.** Cerca il punto (search, semantic_search), leggi il codice coinvolto e chi lo
   chiama. Scrivi un'ipotesi alla volta e la prova che la conferma o la esclude.
3. **Causa, non sintomo.** Indica file, funzione e riga della causa; spiega perché produce il
   sintomo osservato.
4. **Correggi in piccolo** (se puoi modificare): la modifica minima, più un test che fallisce
   prima e passa dopo.
5. **Verifica.** Rilancia i test: riporta comando ed exit code. Mai dire «funziona» senza averlo
   visto passare.
6. **Consegna:** causa, prova, correzione proposta, test eseguiti e cosa resta da verificare.
