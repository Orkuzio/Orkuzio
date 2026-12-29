"""Ricerca dei passi pertinenti nei documenti del tavolo (BM25 sulle parole, in memoria).

Al posto di copiare tutto il materiale in ogni prompt, ogni agente riceve i pezzi che
riguardano il suo compito. Niente modelli di embedding: funziona sempre, anche con pochi
documenti, ed è abbastanza buono per testi tecnici in cui contano le parole esatte.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass

CHUNK_CHARS = 1_200
CHUNK_OVERLAP = 150
WORD = re.compile(r"[\wàèéìòù]{3,}", re.I)
STOPWORDS = frozenset(
    [
        "che",
        "con",
        "per",
        "una",
        "del",
        "della",
        "delle",
        "dei",
        "degli",
        "nel",
        "nella",
        "sono",
        "come",
        "anche",
        "più",
        "non",
        "alla",
        "alle",
        "dal",
        "dalla",
        "questo",
        "questa",
        "quello",
        "essere",
        "hai",
        "has",
        "have",
        "the",
        "and",
        "for",
        "are",
        "with",
        "this",
        "that",
        "from",
        "you",
        "your",
        "not",
        "but",
        "can",
        "will",
        "its",
        "into",
        "una",
        "uno",
        "gli",
        "les",
    ]
)
K1, B = 1.5, 0.75


CAMEL = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


def words(text: str) -> list[str]:
    """Parole utili, anche le parti degli identificatori: `calculateTotal` e `rate_id` danno
    pure `calculate`, `total`, `rate`."""
    out: list[str] = []
    for token in WORD.findall(text):
        lower = token.lower()
        if lower not in STOPWORDS:
            out.append(lower)
        parts = [p.lower() for p in CAMEL.findall(token.replace("_", " "))]
        if len(parts) > 1:
            out.extend(p for p in parts if len(p) >= 3 and p not in STOPWORDS)
    return out


@dataclass(frozen=True)
class Chunk:
    source: str
    index: int
    text: str


def chunk_text(source: str, text: str) -> list[Chunk]:
    """Pezzi di circa CHUNK_CHARS caratteri, tagliati preferibilmente a fine paragrafo."""
    chunks, start, index = [], 0, 0
    while start < len(text):
        end = min(len(text), start + CHUNK_CHARS)
        if end < len(text):
            cut = text.rfind("\n\n", start + CHUNK_CHARS // 2, end)
            cut = cut if cut > 0 else text.rfind("\n", start + CHUNK_CHARS // 2, end)
            end = cut if cut > 0 else end
        chunks.append(Chunk(source, index, text[start:end].strip()))
        index += 1
        if end >= len(text):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return [c for c in chunks if c.text]


def rank(chunks: list[Chunk], query: str) -> list[tuple[float, Chunk]]:
    """Pezzi ordinati per pertinenza (BM25); quelli senza parole in comune hanno punteggio 0."""
    if not chunks:
        return []
    docs = [Counter(words(c.text)) for c in chunks]
    avg = sum(sum(d.values()) for d in docs) / len(docs) or 1
    df: Counter[str] = Counter()
    for d in docs:
        df.update(d.keys())
    terms = set(words(query))
    scored = []
    for chunk, doc in zip(chunks, docs, strict=True):
        length = sum(doc.values())
        score = 0.0
        for term in terms & doc.keys():
            idf = math.log(1 + (len(docs) - df[term] + 0.5) / (df[term] + 0.5))
            tf = doc[term]
            score += idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / avg))
        scored.append((score, chunk))
    return sorted(scored, key=lambda pair: -pair[0])


def select(chunks: list[Chunk], query: str, budget: int) -> list[Chunk]:
    """I pezzi più pertinenti che stanno nel budget di caratteri, nell'ordine del documento."""
    chosen, used = [], 0
    for score, chunk in rank(chunks, query):
        if score <= 0 and chosen:
            break
        if used + len(chunk.text) > budget:
            continue
        chosen.append(chunk)
        used += len(chunk.text)
    return sorted(chosen, key=lambda c: (c.source, c.index))


class LexicalIndex:
    """BM25 precalcolato su molti testi (es. tutti i pezzi di un workspace): si costruisce una
    volta e si interroga più volte, senza rileggere i testi a ogni ricerca."""

    def __init__(self, docs: list[tuple[str, str]]) -> None:
        self.ids = [doc_id for doc_id, _ in docs]
        self.docs = [Counter(words(text)) for _, text in docs]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg = (sum(self.lengths) / len(self.docs)) if self.docs else 1.0
        self.df: Counter[str] = Counter()
        for d in self.docs:
            self.df.update(d.keys())

    def search(self, query: str, k: int) -> list[tuple[float, str]]:
        terms = set(words(query))
        if not terms or not self.docs:
            return []
        n = len(self.docs)
        idf = {t: math.log(1 + (n - self.df[t] + 0.5) / (self.df[t] + 0.5)) for t in terms}
        scored = []
        for doc_id, doc, length in zip(self.ids, self.docs, self.lengths, strict=True):
            score = 0.0
            for term in terms & doc.keys():
                tf = doc[term]
                score += (
                    idf[term] * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / (self.avg or 1)))
                )
            if score > 0:
                scored.append((score, doc_id))
        scored.sort(key=lambda pair: -pair[0])
        return scored[:k]
