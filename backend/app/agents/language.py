"""Riconoscimento leggero della lingua del messaggio utente (parole frequenti, nessuna dipendenza).

Serve a dire al modello in modo esplicito in che lingua rispondere: la regola generica ("rispondi
nella lingua dell'utente") non basta con alcuni modelli locali, che si lasciano trascinare dalla
lingua degli allegati o delle istruzioni.
"""

import re

# Parole brevi e frequenti, scelte per essere poco ambigue tra le lingue.
STOPWORDS: dict[str, set[str]] = {
    "Italian": {
        "il", "lo", "gli", "della", "delle", "dei", "del", "che", "non", "per", "una", "sono",
        "questo", "questa", "come", "cosa", "anche", "perché", "quale", "quali", "dove", "ciao",
        "grazie", "nel", "nella", "alla", "sul", "sulla", "mi", "ci", "è", "fai", "puoi", "dimmi",
        "riassumi", "spiegami", "voglio", "vorrei", "deve", "dovrebbe", "file", "ho", "hai",
    },
    "English": {
        "the", "and", "is", "are", "what", "this", "that", "with", "for", "you", "how", "why",
        "which", "where", "can", "could", "please", "file", "about", "in", "of", "to", "my",
        "summarize", "explain", "show", "tell", "does", "do", "it", "be", "have", "should",
    },
    "Spanish": {
        "el", "los", "las", "que", "para", "una", "por", "con", "qué", "cómo", "este", "esta",
        "es", "está", "puedes", "hola", "gracias", "dónde", "por qué", "resume", "explica",
    },
    "French": {
        "le", "les", "des", "une", "est", "que", "pour", "avec", "pas", "ce", "cette", "comment",
        "quoi", "pourquoi", "bonjour", "merci", "dans", "sur", "vous", "peux", "résume", "explique",
    },
    "German": {
        "der", "die", "das", "und", "ist", "nicht", "ein", "eine", "mit", "für", "wie", "was",
        "warum", "bitte", "danke", "diese", "dieser", "kannst", "zusammen", "erkläre", "ich",
    },
}  # fmt: skip

WORD = re.compile(r"[a-zàèéìíòóùúäöüßñç']+", re.IGNORECASE)
# Sotto queste soglie il testo è troppo corto o ambiguo: meglio non dire nulla.
MIN_HITS = 2
MIN_MARGIN = 1


def detect_language(text: str) -> str | None:
    """Nome inglese della lingua (es. "Italian"), oppure None se non è chiara."""
    # Il codice e i blocchi tra backtick non dicono nulla sulla lingua di chi scrive.
    prose = re.sub(r"```.*?```|`[^`]*`", " ", text, flags=re.S)
    words = [w.lower().strip("'") for w in WORD.findall(prose)]
    if not words:
        return None
    scores = {lang: sum(w in vocab for w in words) for lang, vocab in STOPWORDS.items()}
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    (best, top), (_, second) = ranked[0], ranked[1]
    if top >= MIN_HITS and top - second >= MIN_MARGIN:
        return best
    # Messaggi di una o due parole ("ciao", "grazie", "thanks"): basta un riscontro senza rivali.
    if len(words) <= 3 and top == 1 and second == 0:
        return best
    return None


def language_instruction(text: str) -> str | None:
    language = detect_language(text)
    if language is None:
        return None
    return f"The user's latest message is written in {language}: reply in {language}."
