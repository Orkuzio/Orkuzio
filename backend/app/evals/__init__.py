"""Valutazione del context engine (piano, fase 6).

Domande con risposta attesa, da rieseguire a ogni modifica al context engine:
- «dove si trova…?» → il file atteso deve stare tra i primi K pezzi della ricerca ibrida;
- «ricordi…?» → un ricordo con il testo atteso deve stare tra i primi K richiamati.

Le domande sui propri progetti si scrivono in `data/evals-cases.json`, con lo stesso formato.

Formato (JSON): [{"workspace": "nome", "question": "...", "expect_files": ["src/a.ts"]},
                 {"question": "...", "expect_facts": ["subtotal + vat"]}]
Misure: hit@K (la risposta c'è tra i primi K) e MRR (quanto in alto è, in media).

Con `"expect_answer": ["amountToMinutes", "conversion.ts"]` si valuta anche la risposta (piano,
evoluzione 7): un modello locale risponde usando i primi K risultati, e la risposta è giusta se
contiene tutte le parole attese (senza badare alle maiuscole). Misura: risposte giuste sul totale.
"""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Workspace

K = 5


@dataclass
class CaseResult:
    question: str
    kind: str  # files | facts
    workspace: str | None
    expected: list[str]
    found: list[str] = field(default_factory=list)  # i primi K risultati
    rank: int | None = None  # posizione (da 1) della prima risposta giusta
    error: str | None = None
    # Valutazione della risposta (se il caso ha "expect_answer").
    expect_answer: list[str] = field(default_factory=list)
    answer: str | None = None
    missing: list[str] = field(default_factory=list)
    context: list[str] = field(default_factory=list, repr=False)

    @property
    def correct(self) -> bool | None:
        if not self.expect_answer or self.answer is None:
            return None
        return not self.missing

    @property
    def hit(self) -> bool:
        return self.rank is not None and self.rank <= K


@dataclass
class Report:
    cases: list[CaseResult]

    @property
    def hit_rate(self) -> float:
        scored = [c for c in self.cases if c.error is None]
        return sum(c.hit for c in scored) / len(scored) if scored else 0.0

    @property
    def mrr(self) -> float:
        scored = [c for c in self.cases if c.error is None]
        return sum(1 / c.rank for c in scored if c.rank) / len(scored) if scored else 0.0

    @property
    def answer_rate(self) -> float | None:
        judged = [c.correct for c in self.cases if c.correct is not None]
        return round(sum(judged) / len(judged), 3) if judged else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "k": K,
            "hit_rate": round(self.hit_rate, 3),
            "mrr": round(self.mrr, 3),
            "answer_rate": self.answer_rate,
            "cases": [
                {k: v for k, v in asdict(c).items() if k != "context"}
                | {"hit": c.hit, "correct": c.correct}
                for c in self.cases
            ],
        }


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("Il file delle valutazioni deve contenere una lista di casi")
    return data


def private_cases_path() -> Path:
    """Le domande dell'utente sui suoi progetti: stanno con i dati, mai nel repository."""
    return history_path().with_name("evals-cases.json")


def load_all_cases(path: str | Path) -> list[dict[str, Any]]:
    """Le domande del repository (progetto demo) più quelle dell'utente, se ci sono."""
    private = private_cases_path()
    return load_cases(path) + (load_cases(private) if private.exists() else [])


async def run_cases(
    cases: list[dict[str, Any]],
    sessionmaker: async_sessionmaker[AsyncSession],
    indexer: Any,
    memory: Any,
) -> Report:
    async with sessionmaker() as session:
        workspaces = {w.name.lower(): w for w in await session.scalars(select(Workspace))}
    results: list[CaseResult] = []
    for case in cases:
        question = str(case.get("question") or "")
        name = case.get("workspace")
        workspace = workspaces.get(str(name).lower()) if name else None
        if case.get("expect_files"):
            expected = [str(f) for f in case["expect_files"]]
            result = CaseResult(question, "files", name, expected)
            if workspace is None:
                result.error = f"workspace «{name}» non trovato"
            else:
                try:
                    hits = await indexer.search(workspace.id, question, K * 2)
                    paths = list(dict.fromkeys(h.path for h in hits))
                    result.found = paths[:K]
                    result.rank = next((i for i, p in enumerate(paths, 1) if p in expected), None)
                    result.context = [f"{h.path}:\n{h.text[:1200]}" for h in hits[:K]]
                except Exception as exc:  # noqa: BLE001
                    result.error = str(exc)
        else:
            expected = [str(t).lower() for t in case.get("expect_facts") or []]
            result = CaseResult(question, "facts", name, expected)
            try:
                found = await memory.recall(
                    question, workspace.id if workspace else None, K, min_score=0.0
                )
                texts = [r.fact.content for r in found]
                result.found = texts
                result.context = texts
                result.rank = next(
                    (i for i, t in enumerate(texts, 1) if any(e in t.lower() for e in expected)),
                    None,
                )
            except Exception as exc:  # noqa: BLE001
                result.error = str(exc)
        result.expect_answer = [str(a) for a in case.get("expect_answer") or []]
        results.append(result)
    return Report(results)


ANSWER_SYSTEM = (
    "Rispondi alla domanda in una o due frasi, usando solo il contesto dato. Cita i nomi esatti "
    "di file, funzioni e valori che trovi nel contesto. Se il contesto non basta, dillo."
)


async def judge_answers(report: Report, provider: Any, model: str) -> Report:
    """Fa rispondere `model` ai casi con risposta attesa e controlla le parole attese."""
    from app.llm.base import ChatMessage, ProviderError, TextDelta

    for case in report.cases:
        if not case.expect_answer or case.error is not None:
            continue
        context = "\n\n".join(case.context) or "(nessun risultato)"
        messages = [
            ChatMessage("system", ANSWER_SYSTEM),
            ChatMessage("user", f"Contesto:\n{context}\n\nDomanda: {case.question}"),
        ]
        parts: list[str] = []
        try:
            async for event in provider.chat_stream(model, messages, think=False):
                if isinstance(event, TextDelta):
                    parts.append(event.text)
        except ProviderError as exc:
            case.error = f"risposta non ottenuta: {exc}"
            continue
        case.answer = "".join(parts).strip()[:2000]
        lower = case.answer.lower()
        case.missing = [w for w in case.expect_answer if w.lower() not in lower]
    return report


# --- soglie e regressioni (roadmap: valutazioni operative) ------------------------------------

METRICS = ("hit_rate", "mrr", "answer_rate")


def load_thresholds(path: str | Path) -> dict[str, float]:
    path = Path(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: float(v) for k, v in data.items() if isinstance(v, int | float)}


def history_path() -> Path:
    """Storico delle esecuzioni in data/ (fuori da git; nei test una cartella temporanea)."""
    from app.config import get_settings

    return Path(get_settings().data_dir).expanduser() / "evals-history.jsonl"


def read_history(path: str | Path, limit: int = 30) -> list[dict[str, Any]]:
    path = Path(path)
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def gate(
    metrics: dict[str, float | None], thresholds: dict[str, float], history: list[dict[str, Any]]
) -> tuple[bool, list[str]]:
    """Superata? Sotto una soglia o in calo di oltre `max_drop` dall'ultima esecuzione superata
    (sulla stessa metrica) è un fallimento, con il motivo."""
    failures: list[str] = []
    last_ok = next((h for h in reversed(history) if h.get("passed")), None)
    max_drop = thresholds.get("max_drop", 0.05)
    for name in METRICS:
        value = metrics.get(name)
        if value is None:
            continue
        minimum = thresholds.get(name)
        if minimum is not None and value < minimum:
            failures.append(f"{name} {value:.3f} sotto la soglia {minimum:.3f}")
        previous = (last_ok or {}).get("metrics", {}).get(name)
        if previous is not None and value < previous - max_drop:
            failures.append(f"{name} sceso da {previous:.3f} a {value:.3f}")
    return not failures, failures


def append_history(path: str | Path, entry: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
