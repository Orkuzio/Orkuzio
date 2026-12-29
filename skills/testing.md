---
id: testing
name: Testing
version: 2
description: Scrivere ed eseguire test unitari e di integrazione che dimostrano il comportamento.
tools: [read_file, search, propose_edit, create_file, run_command]
stacks: []
triggers: [test, testa, testare, spec, copertura, coverage, jest, vitest, pytest, junit, unit test, regressione] # parole che la attivano
---
1. Trova il framework di test del progetto (package.json, pyproject, file *.spec.* / test_*) e
   segui le sue convenzioni: posizione, nomi, helper esistenti.
2. Un test per comportamento, con nome che dice cosa verifica. Copri il caso normale, i limiti e
   l'errore atteso.
3. Niente test che passano sempre: controlla che il test fallirebbe se il codice fosse sbagliato.
4. Lancia i test con run_command (nella sandbox girano sulle modifiche proposte) e riporta comando,
   exit code e test falliti.
5. Se un test non si può eseguire (dipendenze, servizi esterni), dillo e spiega come eseguirlo.
