"""Shared Agent Runtime: un solo modo di preparare ed eseguire un agente.

Chat, compiti del tavolo e routine usano gli stessi pezzi:

- `context.build_context`: istruzioni di sistema (workspace, servizi collegati, lingua,
  specialista e skill, progetto, memoria) e strumenti offerti;
- `capabilities.resolve`: le capacità effettive (read, edit, commands, web, tasks, memory, mcp)
  di chi agisce, con i motivi; `capabilities.tools_for` ne ricava gli strumenti, e nessun altro
  modulo compone elenchi di strumenti;
- `models.choose_models`: da quale modello partire in Auto (difficoltà, memoria della
  conversazione, lunghezza, cloud) e il modello preferito dello specialista;
- `run.run_agent`: il ciclo modello-strumenti (`stream_reply`) con i limiti (`Limits`) e un
  risultato strutturato (`AgentResult`), oltre agli eventi per chi li mostra.

Quello che resta proprio di ogni modalità: la chat crea la conversazione e trasmette gli eventi
al browser; il tavolo pianifica, assegna e rivede; la routine apre la sua chat dei rapporti e
la rimette in calendario. Mappa completa: docs/RUNTIME_MAP.md.
"""
