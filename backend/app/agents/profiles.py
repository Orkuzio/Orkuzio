"""Profili degli agenti (piano, fase 5): strumenti e istruzioni per ruolo.

- general: legge il progetto; modifica solo con il permesso «può proporre modifiche».
- coding: implementa con diff da approvare, aggiorna i test e li lancia.
- debug: trova la causa (stack trace, codice, test) senza modificare file.
- research: cerca sul web e cita le fonti.
- devops: build, test, dipendenze e git con i comandi ammessi.
Con la sandbox Docker i comandi girano su una copia del workspace con le modifiche proposte e
senza rete (quelli della lista ammessa partono da soli); senza, servono lista e approvazione.
"""

from dataclasses import dataclass

# Capacità comuni a ogni profilo (sul workspace): leggere, attività, memoria. Le altre le dà il
# profilo. Gli strumenti si ricavano dalle capacità in `runtime/capabilities.py`.
COMMON = frozenset({"read", "tasks", "memory"})


@dataclass(frozen=True)
class Profile:
    label: str
    instructions: str
    capabilities: frozenset[str] = COMMON

    @property
    def edit(self) -> bool:  # modifica anche senza il permesso esplicito
        return "edit" in self.capabilities

    @property
    def commands(self) -> bool:
        return "commands" in self.capabilities

    @property
    def web(self) -> bool:
        return "web" in self.capabilities


PROFILES: dict[str, Profile] = {
    "general": Profile("Generale", "", COMMON | {"mcp"}),
    "coding": Profile(
        "Coding",
        "Profilo Coding: leggi il codice prima di toccarlo, proponi modifiche piccole e precise "
        "con propose_edit e aggiungi o aggiorna i test che dimostrano la correzione. Poi "
        "verifica: lancia i test con run_command (girano su una copia del progetto con le tue "
        "modifiche proposte già applicate). Se falliscono, leggi l'errore, correggi con un'altra "
        "propose_edit e rilancia, al massimo 3 volte. Non dire che i test passano se non li hai "
        "visti passare: riporta il comando e l'exit code.",
        COMMON | {"edit", "commands"},
    ),
    "debug": Profile(
        "Debug",
        "Profilo Debug: parti dallo stack trace o dal sintomo, individua il punto esatto "
        "(file, funzione, riga) cercando e leggendo il codice, riproduci con i test se puoi "
        "(run_command: girano su una copia isolata del progetto) e spiega la causa con le "
        "prove, citando l'output. Indica il fix da fare: non modificare "
        "file tu, lo fa chi scrive il codice.",
        COMMON | {"commands"},
    ),
    "research": Profile(
        "Research",
        "Profilo Research: cerca fonti aggiornate con web_search, leggi le pagine rilevanti "
        "con fetch_url e cita sempre gli indirizzi. Distingui ciò che dicono le fonti dalle "
        "tue deduzioni.",
        COMMON | {"web", "mcp"},
    ),
    "devops": Profile(
        "DevOps",
        "Profilo DevOps: build, test, dipendenze, configurazione e git. Verifica con "
        "run_command (solo comandi ammessi, l'utente li approva) e spiega cosa fa ogni comando "
        "prima di chiederlo.",
        COMMON | {"commands", "mcp"},
    ),
}


def profile_of(
    name: str | None, request: str | None = None, offered: set[str] | None = None
) -> Profile:
    """Profilo effettivo: da uno specialista (istruzioni + skill sopra il profilo di base, di cui
    eredita strumenti e permessi), altrimenti dai profili storici. Con `request` (e `offered`)
    entrano solo le skill utili a quell'incarico (vedi `select_skills`)."""
    from app.agents.specialists import get_specialist, select_skills, skills_block

    spec = get_specialist(name)
    if spec is not None:
        base = PROFILES.get(spec.base_profile, PROFILES["general"])
        skills = select_skills(spec, request, offered)
        instructions = "\n\n".join(
            p for p in (base.instructions, spec.instructions, skills_block(spec, skills)) if p
        )
        return Profile(spec.name, instructions, base.capabilities)
    return PROFILES.get(name or "general", PROFILES["general"])
