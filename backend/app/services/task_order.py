"""In che ordine fare le attività: priorità scelta dall'utente più urgenza della scadenza.

La priorità dice quanto conta, la scadenza quanto manca; il livello con cui l'attività si mette
in fila è il più alto tra i due:

- scaduta o in scadenza oggi: come una critica;
- scade entro `SOON_DAYS` giorni: sale di un livello (al massimo fino ad «alta»);
- altrimenti: la sua priorità.

A parità di livello viene prima chi scade prima, poi chi aspetta da più tempo. Nessun modello
coinvolto: l'ordine si può sempre spiegare, e la spiegazione sta accanto all'attività.
"""

from datetime import date

from app.db.models import Task

PRIORITIES = ("critical", "high", "normal", "low")
LABELS = {"critical": "critica", "high": "alta", "normal": "normale", "low": "bassa"}
SOON_DAYS = 3


def rank(priority: str) -> int:
    return PRIORITIES.index(priority) if priority in PRIORITIES else PRIORITIES.index("normal")


def level(task: Task, today: date | None = None) -> int:
    """0 = da fare subito … 3 = quando c'è tempo."""
    base = rank(task.priority)
    if task.due_on is None:
        return base
    left = (task.due_on - (today or date.today())).days
    if left <= 0:
        return 0
    if left <= SOON_DAYS:
        return min(base, max(1, base - 1))
    return base


def due_label(task: Task, today: date | None = None) -> str:
    """La scadenza a parole («scade domani»), vuota se non c'è."""
    if task.due_on is None:
        return ""
    left = (task.due_on - (today or date.today())).days
    if left < -1:
        return f"scaduta da {-left} giorni"
    if left == -1:
        return "scaduta ieri"
    if left == 0:
        return "scade oggi"
    if left == 1:
        return "scade domani"
    if left <= 14:
        return f"scade tra {left} giorni"
    return f"scade il {task.due_on:%d/%m/%Y}"


def in_order(tasks: list[Task], today: date | None = None) -> list[Task]:
    today = today or date.today()
    return sorted(
        tasks,
        key=lambda t: (level(t, today), t.due_on or date.max, rank(t.priority), t.created_at),
    )


def tag(task: Task) -> str:
    """Priorità e scadenza per i modelli: «[critica, scade oggi] »; niente se è tutto normale."""
    parts = [LABELS[task.priority] if task.priority != "normal" else "", due_label(task)]
    text = ", ".join(p for p in parts if p)
    return f"[{text}] " if text else ""
