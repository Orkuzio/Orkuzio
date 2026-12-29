"""Igiene della memoria (piano, evoluzione 4): un passaggio periodico sui ricordi.

1. **Controllo col codice.** Se un ricordo di un workspace cita file (`src/db/repo.ts`) o nomi di
   codice (`amountToMinutes`, `total()`), si verifica che esistano e che il nome stia nel file
   citato. Se no il ricordo torna in revisione con la nota («si trova in
   src/domain/conversion.ts, non in src/db/repo.ts»). Se il problema sparisce, la nota pure.
2. **Doppioni.** Due ricordi attivi quasi uguali (somiglianza ≥ `MERGE_SCORE`) diventano uno:
   resta il più affidabile (fissato, scritto da te, più sicuro, più usato), l'altro passa nello
   storico come sostituito.
3. **Ricordi mai usati.** Chi non entra in una risposta da più di `UNUSED_DAYS` giorni perde un po'
   di fiducia a ogni passaggio (al massimo una volta al giorno); sotto `ARCHIVE_BELOW` va in
   archivio: non entra più nel contesto, ma si può ripristinare. Profilo, preferenze, ricordi
   fissati e scritti da te non calano mai.
4. **Vettori orfani.** I vettori di Qdrant senza più la loro riga in Postgres (risposte di chat
   eliminate, ricordi tolti) vengono rimossi: Postgres è la fonte di verità.
"""

import asyncio
import logging
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from qdrant_client.http import models as qm
from sqlalchemy import select

from app.db.models import AppSetting, Fact, Workspace, utcnow
from app.workspace import files

log = logging.getLogger(__name__)

REPORT_KEY = "memory_hygiene"
MERGE_SCORE = 0.95
UNUSED_DAYS = 30
DECAY_STEP = 0.03
ARCHIVE_BELOW = 0.25
MAX_FACTS = 2000
MAX_TEXT_BYTES = 40_000_000  # testo del workspace tenuto in memoria per le ricerche
MAX_FILE_BYTES = 400_000

EXTENSIONS = (
    "py|ts|tsx|js|jsx|mjs|cjs|go|rs|java|kt|swift|rb|php|cs|c|h|cc|cpp|hpp|vue|svelte|sql|"
    "json|ya?ml|toml|md|css|scss|html|sh|ini|env|lock|txt"
)
PATH_RE = re.compile(rf"(?<![\w/.@-])((?:[\w.-]+/)*[\w-][\w.-]*\.(?:{EXTENSIONS}))(?![\w/])")
BACKTICK_RE = re.compile(r"`([A-Za-z_$][\w$.]*)(?:\(\))?`")
CALL_RE = re.compile(r"\b([A-Za-z_$][\w$]{2,})\(\)?")
# Un nome di codice: camelCase, PascalCase con più parole, snake_case.
CODEISH = re.compile(r"[a-z][A-Z]|[A-Z][a-z]+[A-Z]|[a-z0-9]_[a-z0-9]")
PLAIN_CODE = re.compile(r"^(?:[a-z][a-z0-9]*[A-Z]\w*|[a-z][a-z0-9]*_[a-z0-9_]+)$")


@dataclass
class Report:
    at: str = ""
    checked: int = 0
    flagged: int = 0
    cleared: int = 0
    merged: int = 0
    decayed: int = 0
    archived: int = 0
    revisit: int = 0  # decisioni arrivate alla data in cui rivederle
    orphans: int = 0  # vettori in Qdrant senza più la loro riga in Postgres
    notes: list[str] = field(default_factory=list)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def mentions(text: str) -> tuple[list[str], list[str]]:
    """(percorsi, nomi di codice) citati in un ricordo."""
    paths = list(dict.fromkeys(m.group(1).strip(".") for m in PATH_RE.finditer(text)))
    names: list[str] = []
    for m in BACKTICK_RE.finditer(text):
        name = m.group(1).split(".")[-1]
        if not PATH_RE.fullmatch(m.group(1)) and len(name) >= 3:
            names.append(name)
    for m in CALL_RE.finditer(text):
        if CODEISH.search(m.group(1)):
            names.append(m.group(1))
    # Parole libere: solo camelCase che inizia minuscolo o snake_case (TypeScript, GitHub e
    # simili sono nomi propri, non codice).
    for word in re.findall(r"\b[A-Za-z_][\w]{3,}\b", text):
        if PLAIN_CODE.match(word):
            names.append(word)
    exts = {p.rsplit(".", 1)[0].rsplit("/", 1)[-1] for p in paths}
    return paths, [n for n in dict.fromkeys(names) if n not in exts]


class WorkspaceText:
    """Testo dei file di un workspace, letto una volta per passaggio."""

    def __init__(self, root: str) -> None:
        self.root = Path(root)
        self.paths = files.list_files(root)
        self.text: dict[str, str] = {}
        total = 0
        for rel in self.paths:
            path = self.root / rel
            try:
                size = path.stat().st_size
                if size > MAX_FILE_BYTES or total + size > MAX_TEXT_BYTES:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            if files.is_probably_binary(data):
                continue
            self.text[rel] = data.decode("utf-8", errors="replace")
            total += size

    def find_path(self, mention: str) -> list[str]:
        mention = mention.lstrip("./")
        return [p for p in self.paths if p == mention or p.endswith("/" + mention)]

    def where(self, name: str) -> list[str]:
        pattern = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
        return [rel for rel, text in self.text.items() if pattern.search(text)]

    def defined_in(self, name: str) -> list[str]:
        """File che definiscono `name` (funzione, classe, costante, metodo), non che lo usano."""
        n = re.escape(name)
        pattern = re.compile(
            rf"(?:\b(?:function\*?|def|class|interface|type|enum|const|let|var|fn|func|struct)\s+{n}\b"
            rf"|^\s*(?:export\s+)?(?:async\s+)?(?:public|private|protected|static\s+)*{n}\s*\([^)]*\)\s*[:{{]"
            rf"|\b{n}\s*[:=]\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*=>)",
            re.M,
        )
        return [rel for rel, text in self.text.items() if pattern.search(text)]


def _is_test(path: str) -> bool:
    return bool(re.search(r"(^|/)(tests?|__tests__)/|[._-](test|spec)\.", path))


def check(fact_text: str, ws: WorkspaceText) -> str:
    """Nota sul ricordo se il codice lo smentisce, altrimenti ""."""
    paths, names = mentions(fact_text)
    problems: list[str] = []
    found_paths: list[str] = []
    for mention in paths:
        hits = ws.find_path(mention)
        if hits:
            found_paths += hits
        else:
            problems.append(f"il file {mention} non esiste nel workspace")
    for name in names[:8]:
        where = ws.where(name)
        if not where:
            problems.append(f"«{name}» non si trova nel codice")
        elif found_paths:
            cited = ", ".join(dict.fromkeys(found_paths[:2]))
            defined = [p for p in ws.defined_in(name) if not _is_test(p)]
            if defined and not set(defined) & set(found_paths):
                shown = ", ".join(defined[:2]) + ("…" if len(defined) > 2 else "")
                used = " (lì è solo usata)" if set(where) & set(found_paths) else ""
                problems.append(f"«{name}» è definita in {shown}, non in {cited}{used}")
            elif not set(where) & set(found_paths):
                shown = ", ".join(where[:3]) + ("…" if len(where) > 3 else "")
                problems.append(f"«{name}» si trova in {shown}, non in {cited}")
    if not problems:
        return ""
    return "Il controllo col codice dice: " + "; ".join(problems[:4]) + "."


async def _load_report(session: Any) -> dict[str, Any]:
    setting = await session.get(AppSetting, REPORT_KEY)
    return dict(setting.value) if setting and isinstance(setting.value, dict) else {}


async def last_report(sessionmaker: Any) -> dict[str, Any]:
    async with sessionmaker() as session:
        return await _load_report(session)


async def run(memory: Any, *, decay: bool | None = None) -> Report:
    """Un passaggio completo. `decay=None`: cala la fiducia solo se non lo si è fatto oggi."""
    report = Report(at=utcnow().isoformat())
    sessionmaker = memory.sessionmaker
    async with sessionmaker() as session:
        previous = await _load_report(session)
        rows = list(
            await session.scalars(
                select(Fact)
                .where(Fact.status.in_(("active", "pending")))
                .order_by(Fact.updated_at.desc())
                .limit(MAX_FACTS)
            )
        )
        workspaces = {w.id: w for w in await session.scalars(select(Workspace))}
        for f in rows:
            session.expunge(f)

    # 1. Controllo col codice (un workspace alla volta, in un thread).
    by_workspace: dict[uuid.UUID, list[Fact]] = {}
    for f in rows:
        if f.workspace_id in workspaces:
            by_workspace.setdefault(f.workspace_id, []).append(f)  # type: ignore[arg-type]
    notes: dict[uuid.UUID, str] = {}
    for workspace_id, facts in by_workspace.items():
        root = workspaces[workspace_id].root_path
        candidates = [f for f in facts if any(mentions(f"{f.subject} {f.content}"))]
        if not candidates or not await asyncio.to_thread(Path(root).is_dir):
            continue
        text = await asyncio.to_thread(WorkspaceText, root)
        for f in candidates:
            report.checked += 1
            notes[f.id] = await asyncio.to_thread(check, f"{f.subject} {f.content}", text)

    async with sessionmaker() as session:
        for fact_id, note in notes.items():
            fact = await session.get(Fact, fact_id)
            if fact is None:
                continue
            if note and note != fact.review_note:
                fact.review, fact.review_note = "flagged", note
                report.flagged += 1
            elif not note and fact.review == "flagged":
                fact.review = "new" if fact.status == "pending" else ""
                fact.review_note = ""
                report.cleared += 1
        await session.commit()

    # Decisioni arrivate alla data di revisione: tornano da rivalutare.
    report.revisit = await _due_decisions(sessionmaker)

    # 2. Doppioni tra i ricordi attivi.
    report.merged = await _merge_duplicates(memory, [f for f in rows if f.status == "active"])

    # Vettori rimasti senza la loro riga (chat eliminate, ricordi tolti): Postgres decide.
    try:
        removed = await memory.indexer.prune_orphans()
        report.orphans = sum(removed.values())
    except Exception:  # noqa: BLE001 — Qdrant giù: si riprova al prossimo passaggio
        log.warning("Vettori orfani non controllati", exc_info=True)

    # 3. Ricordi mai usati.
    last_decay = previous.get("decayed_at")
    due = (
        decay
        if decay is not None
        else (not last_decay or utcnow() - datetime.fromisoformat(last_decay) > timedelta(hours=20))
    )
    if due:
        report.decayed, report.archived = await _decay(sessionmaker)

    async with sessionmaker() as session:
        value = asdict(report) | {"decayed_at": utcnow().isoformat() if due else last_decay}
        setting = await session.get(AppSetting, REPORT_KEY)
        if setting is None:
            session.add(AppSetting(key=REPORT_KEY, value=value))
        else:
            setting.value = value
        await session.commit()
    log.info("Igiene della memoria: %s", asdict(report))
    return report


async def _due_decisions(sessionmaker: Any) -> int:
    today = utcnow().date().isoformat()
    count = 0
    async with sessionmaker() as session:
        rows = await session.scalars(
            select(Fact).where(Fact.kind == "decision", Fact.status == "active")
        )
        for fact in rows:
            details = dict(fact.details or {})
            due = details.get("revisit_on")
            if due and due <= today and details.get("state") != "revisit":
                details["state"] = "revisit"
                fact.details = details
                fact.review = "revisit"  # resta nel contesto, segnata da rivalutare
                fact.review_note = (
                    f"Decisione da rivalutare: era previsto di rivederla il {due}"
                    + (f" ({details['revisit']})" if details.get("revisit") else "")
                    + "."
                )
                count += 1
        await session.commit()
    return count


def _keeper(a: Fact, b: Fact) -> tuple[Fact, Fact]:
    def score(f: Fact) -> tuple[Any, ...]:
        return (f.pinned, f.source == "user", f.confidence, f.use_count, _aware(f.updated_at))

    return (a, b) if score(a) >= score(b) else (b, a)


async def _merge_duplicates(memory: Any, facts: list[Fact]) -> int:
    if len(facts) < 2:
        return 0
    try:
        collection = await memory._collection()  # noqa: SLF001
        qdrant = memory.indexer.qdrant
    except Exception:  # noqa: BLE001 — senza vettori niente unione
        return 0
    by_id = {str(f.id): f for f in facts}
    gone: set[str] = set()
    merged = 0
    ids = list(by_id)
    for start in range(0, len(ids), 128):
        try:
            points = await qdrant.retrieve(
                collection, ids=ids[start : start + 128], with_vectors=True
            )
        except Exception:  # noqa: BLE001
            return merged
        for point in points:
            fact_id = str(point.id)
            if fact_id in gone or point.vector is None:
                continue
            fact = by_id[fact_id]
            found = await qdrant.query_points(
                collection,
                query=point.vector,  # type: ignore[arg-type]
                limit=4,
                query_filter=qm.Filter(
                    must=[
                        qm.FieldCondition(
                            key="workspace_id",
                            match=qm.MatchValue(value=str(fact.workspace_id or "")),
                        )
                    ]
                ),
            )
            for other in found.points:
                other_id = str(other.id)
                if other_id == fact_id or other_id in gone or other_id not in by_id:
                    continue
                if other.score < MERGE_SCORE:
                    continue
                keep, drop = _keeper(fact, by_id[other_id])
                if await _merge(memory, keep, drop):
                    gone.add(str(drop.id))
                    merged += 1
                if str(drop.id) == fact_id:
                    break
    return merged


async def _merge(memory: Any, keep: Fact, drop: Fact) -> bool:
    async with memory.sessionmaker() as session:
        k, d = await session.get(Fact, keep.id), await session.get(Fact, drop.id)
        if k is None or d is None or k.status != "active" or d.status != "active":
            return False
        d.status, d.superseded_by = "superseded", k.id
        k.confidence = max(k.confidence, d.confidence)
        k.use_count += d.use_count
        k.pinned = k.pinned or d.pinned
        await session.commit()
    await memory._drop_vector(drop.id)  # noqa: SLF001
    return True


async def _decay(sessionmaker: Any) -> tuple[int, int]:
    cutoff = utcnow() - timedelta(days=UNUSED_DAYS)
    decayed = archived = 0
    async with sessionmaker() as session:
        rows = await session.scalars(
            select(Fact).where(
                Fact.status == "active",
                Fact.pinned.is_(False),
                Fact.source != "user",
                Fact.kind.not_in(("profile", "preference")),
            )
        )
        for fact in rows:
            last = _aware(fact.last_used_at or fact.created_at)
            if last > cutoff:
                continue
            fact.confidence = round(max(0.0, fact.confidence - DECAY_STEP), 3)
            decayed += 1
            if fact.confidence < ARCHIVE_BELOW:
                fact.status = "archived"
                archived += 1
        await session.commit()
    return decayed, archived


def schedule_next(jobs: Any, report: dict[str, Any]) -> None:
    """Il prossimo passaggio: un giorno dopo l'ultimo (o tra 10 minuti se non c'è mai stato)."""
    delay = 600.0
    if at := report.get("at"):
        elapsed = (utcnow() - datetime.fromisoformat(at)).total_seconds()
        delay = max(600.0, 86_400 - elapsed)
    jobs.schedule("memory_hygiene", {}, key="daily", delay_s=delay, max_attempts=2)
