"""Una risposta che gira a vuoto: il modello ripete lo stesso blocco invece di finire.

Visto dal vivo: mistral-small:24b ha ripetuto lo stesso HTML per 61.000 caratteri (12.288 token,
35 minuti) fino al tetto per risposta. Si riconosce mentre scrive, non alla fine.
"""

CHECK_EVERY_CHARS = 2_000
WINDOW_CHARS = 8_000
TAIL_CHARS = 300
TAIL_REPEATS = 4
MIN_LINES = 80
DISTINCT_SHARE = 0.25


def repeating(text: str) -> str | None:
    """Perché il testo sembra un ciclo (None se non lo è). Due segnali, sulla parte finale:
    lo stesso blocco finale compare più volte, o le righe sono quasi tutte uguali."""
    window = text[-WINDOW_CHARS:]
    tail = window[-TAIL_CHARS:]
    if len(window) >= TAIL_CHARS * TAIL_REPEATS and tail.strip():
        count = window.count(tail)
        if count >= TAIL_REPEATS:
            return f"ripete lo stesso blocco di testo ({count} volte di fila)"
    lines = [line.strip() for line in window.splitlines() if line.strip()]
    if len(lines) >= MIN_LINES:
        distinct = len(set(lines[-MIN_LINES:]))
        if distinct / MIN_LINES < DISTINCT_SHARE:
            return f"ripete le stesse righe ({distinct} diverse nelle ultime {MIN_LINES})"
    return None
