"""Orchestration Engine: i pezzi generali dell'orchestrazione, senza il tavolo dentro.

Concetti (sulle tabelle esistenti, vedi docs/RUNTIME_MAP.md):

- **Run**: il lavoro complessivo (`team_runs`): richiesta, piano, stato per riprendere, sintesi;
- **Task**: un obiettivo del piano (`team_tasks`): agente, istruzione, dipendenze, giro di
  revisione, esito;
- **Execution**: un tentativo di un compito (un giro dell'agente sul runtime): la sua
  conversazione e il suo `execution_id`; lo storico dei tentativi è in `team_tasks.attempts`.

`graph.TaskGraph` decide cosa può partire (dipendenze), raccoglie i risultati e accetta compiti
aggiunti durante il lavoro (revisione, ripianificazione). `lanes.Lanes` decide cosa può andare
in parallelo (modelli cloud sì, locali in fila per server). Pianificazione, revisione e sintesi
restano del coordinatore del tavolo (`services/team/`).
"""
