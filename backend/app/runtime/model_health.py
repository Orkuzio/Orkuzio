"""Modelli in errore: chi fallisce per un motivo che non passa da solo non si riprova a ogni
compito. Visto dal vivo, in un solo lavoro: lo stesso «Tool calling is restricted on your plan»
sei volte, «413 Request too large» e «429 rate limit» di Groq a ogni compito.

- errori che non passano da soli (piano, pagamento, chiave, richiesta troppo grande per il
  piano, modello sconosciuto): il modello si salta per un'ora;
- errori temporanei (limite al minuto, servizio sovraccarico): per 2 minuti, e il doppio a ogni
  nuovo errore entro un'ora, fino a 30 minuti. Visto dal vivo (benchmark del 16 dicembre): Groq
  dava 429 e Gemini non rispondeva a ogni revisione, ciascuna qualche minuto dopo la precedente,
  e ogni volta si perdevano fino a 110 s prima di arrivare a un modello che rispondeva.
- In locale si ricordano solo gli errori di caricamento, sempre per 2 minuti: la memoria della
  GPU può liberarsi già alla richiesta successiva.
In memoria: al riavvio dell'app si riprova tutto.
"""

import re
import time
from dataclasses import dataclass

PERMANENT_S = 3600
TRANSIENT_S = 120
TRANSIENT_MAX_S = 1800
STRIKE_WINDOW_S = 3600  # un errore temporaneo dopo un'ora tranquilla riparte da 2 minuti

PERMANENT = re.compile(
    r"restricted on your plan|billing|add credits|insufficient[_ ]quota|credit balance|"
    r"\b40[13]\b|invalid api key|api key not valid|unauthori[sz]ed|permission denied|"
    r"\b413\b|request too large|does not support|model[_ ]not[_ ]found|\b404\b|"
    # La quota del giorno finita (Gemini: «429 You exceeded your current quota»): un 429 che
    # non passa in pochi minuti.
    r"exceeded your current quota",
    re.I,
)
TRANSIENT = re.compile(
    r"\b429\b|rate limit|\b50[23]\b|overloaded|high demand|try again later|timeout", re.I
)
LOCAL_LOAD = re.compile(
    r"\b(?:unable to load model|failed to load model|error loading model|model failed to load|"
    r"model runner has unexpectedly stopped|llama runner process has terminated|"
    r"model requires more (?:system )?memory|out of memory)\b",
    re.I,
)


@dataclass(frozen=True)
class Blocked:
    until: float
    reason: str
    permanent: bool


_blocked: dict[str, Blocked] = {}
_strikes: dict[str, tuple[int, float]] = {}  # modello → (errori temporanei di fila, ultimo)


def classify(error: str) -> bool | None:
    """True: non passa da solo; False: temporaneo; None: non si sa (non si blocca)."""
    if PERMANENT.search(error):
        return True
    if TRANSIENT.search(error):
        return False
    return None


def record(model: str, error: str, now: float | None = None) -> Blocked | None:
    """Registra l'errore di un modello; ritorna il blocco, se l'errore lo giustifica."""
    kind = classify(error)
    if kind is None:
        return None
    now = time.time() if now is None else now
    if kind:
        seconds = PERMANENT_S
    else:
        count, last = _strikes.get(model, (0, 0.0))
        count = count + 1 if now - last < STRIKE_WINDOW_S else 1
        _strikes[model] = (count, now)
        seconds = min(TRANSIENT_S * 2 ** (count - 1), TRANSIENT_MAX_S)
    blocked = Blocked(now + seconds, error.strip()[:300], kind)
    _blocked[model] = blocked
    return blocked


def record_local_load(model: str, error: str, now: float | None = None) -> Blocked | None:
    """Salto breve anche se l'errore si ripete, senza accumulare penalità come per il cloud."""
    match = LOCAL_LOAD.search(error)
    if match is None:
        return None
    now = time.time() if now is None else now
    # Nei messaggi di Ollama dopo il motivo può esserci il percorso locale del modello.
    blocked = Blocked(now + TRANSIENT_S, match.group(), False)
    _blocked[model] = blocked
    return blocked


def blocked(model: str, now: float | None = None) -> Blocked | None:
    now = time.time() if now is None else now
    found = _blocked.get(model)
    if found is not None and found.until <= now:
        _blocked.pop(model, None)
        return None
    return found


def all_blocked(now: float | None = None) -> dict[str, Blocked]:
    now = time.time() if now is None else now
    return {m: b for m in list(_blocked) if (b := blocked(m, now)) is not None}


def clear() -> None:
    _blocked.clear()
    _strikes.clear()
