"""Specialisti e skill (evoluzione del tavolo di lavoro).

- **Specialista** = configurazione persistente sopra un *profilo di base* (general, coding,
  debug, research, devops): istruzioni, modello, stack per cui è adatto, skill, note curate.
  Gli strumenti e i permessi vengono dal profilo di base: uno specialista non può ampliarli (e
  comunque la policy esegue solo gli strumenti offerti).
- **Skill** = file Markdown in `skills/` (versionati in git): intestazione con id, versione,
  strumenti richiesti, stack; corpo con le istruzioni. Le skill sono globali, abilitate per
  specialista.
- **Registro in memoria**: gli specialisti si leggono dal database all'avvio e dopo ogni
  modifica; `profile_of` li risolve per slug, così agenti del tavolo e chat usano lo stesso
  percorso dei profili di prima (stesso runtime, stessa policy).

I profili storici restano specialisti predefiniti con lo stesso slug, quindi gli agenti già
configurati non cambiano.
"""

import logging
import re
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import REPO_ROOT
from app.db.models import Specialist

log = logging.getLogger(__name__)

SKILLS_DIR = REPO_ROOT / "skills"
BASE_PROFILES = ("general", "coding", "debug", "research", "devops")
HISTORY_KEEP = 20


# --- skill ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    version: str
    description: str
    instructions: str
    tools: tuple[str, ...] = ()
    stacks: tuple[str, ...] = ()
    # Parole che la attivano per un incarico; vuoto = sempre attiva.
    triggers: tuple[str, ...] = ()
    path: str = ""
    commit: str = ""

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"


def _value(raw: str) -> Any:
    raw = raw.split(" #", 1)[0].strip()
    if raw.startswith("[") and raw.endswith("]"):
        return [x.strip().strip("'\"") for x in raw[1:-1].split(",") if x.strip()]
    return raw.strip("'\"")


def parse_skill(text: str, path: str = "") -> Skill | None:
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", text, re.S)
    if not match:
        return None
    meta: dict[str, Any] = {}
    for line in match.group(1).splitlines():
        if ":" in line and not line.lstrip().startswith("#"):
            key, raw = line.split(":", 1)
            meta[key.strip()] = _value(raw)
    if not meta.get("id"):
        return None
    return Skill(
        id=str(meta["id"]),
        name=str(meta.get("name") or meta["id"]),
        version=str(meta.get("version") or "1"),
        description=str(meta.get("description") or ""),
        instructions=match.group(2).strip(),
        tools=tuple(meta.get("tools") or ()),
        stacks=tuple(meta.get("stacks") or ()),
        triggers=tuple(meta.get("triggers") or ()),
        path=path,
    )


def _commit(path: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%h", "--", str(path)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


@lru_cache(maxsize=1)
def _skills_cache(stamp: tuple[tuple[str, float], ...]) -> dict[str, Skill]:
    skills: dict[str, Skill] = {}
    for name, _mtime in stamp:
        path = SKILLS_DIR / name
        skill = parse_skill(path.read_text(encoding="utf-8"), str(path.relative_to(REPO_ROOT)))
        if skill is None:
            log.warning("Skill non valida (manca l'intestazione o l'id): %s", path)
            continue
        skills[skill.id] = Skill(**{**skill.__dict__, "commit": _commit(path)})
    return skills


def load_skills() -> dict[str, Skill]:
    """Skill dai file (rilette se un file cambia)."""
    if not SKILLS_DIR.is_dir():
        return {}
    stamp = tuple(
        sorted(
            (p.name, p.stat().st_mtime)
            for p in SKILLS_DIR.glob("*.md")
            if p.name.lower() != "readme.md"
        )
    )
    return _skills_cache(stamp)


# --- specialisti predefiniti --------------------------------------------------------------------

BUILTIN: list[dict[str, Any]] = [
    {
        "slug": "general",
        "name": "Generale",
        "base_profile": "general",
        "description": "Legge il progetto e risponde; modifica solo con il permesso esplicito.",
    },
    {
        "slug": "coding",
        "name": "Coding",
        "base_profile": "coding",
        "skills": ["testing"],
        "description": "Implementa con diff da approvare, aggiorna e lancia i test.",
    },
    {
        "slug": "debug",
        "name": "Debug",
        "base_profile": "debug",
        "skills": ["analisi-debugging"],
        "description": "Trova la causa con prove e test, senza modificare file.",
    },
    {
        "slug": "research",
        "name": "Research",
        "base_profile": "research",
        "description": "Cerca fonti aggiornate sul web e le cita.",
    },
    {
        "slug": "devops",
        "name": "DevOps",
        "base_profile": "devops",
        "description": "Build, test, dipendenze e git con i comandi ammessi.",
    },
    {
        "slug": "angular",
        "name": "Angular Specialist",
        "base_profile": "coding",
        "stacks": ["Angular"],
        "skills": ["analisi-debugging", "code-review", "testing"],
        "description": "Sviluppo e manutenzione di applicazioni Angular (TypeScript, RxJS, test).",
        "instructions": (
            "Sei uno specialista Angular. Prima di proporre codice verifica la versione di Angular "
            "in package.json e segui le convenzioni del progetto (standalone o NgModule, signals o "
            "RxJS, struttura delle cartelle). Preferisci tipi stretti, OnPush dove il progetto lo "
            "usa, niente subscribe senza gestione della fine (takeUntilDestroyed, async pipe). I "
            "test sono nei file *.spec.ts accanto al codice: aggiornali insieme al codice. Per le "
            "migrazioni indica le breaking change della versione di arrivo."
        ),
    },
    {
        "slug": "react",
        "name": "React Specialist",
        "base_profile": "coding",
        "stacks": ["React", "Next.js"],
        "skills": ["analisi-debugging", "code-review", "testing"],
        "description": "Componenti, hook, stato e test in React e Next.js (TypeScript).",
        "instructions": (
            "Sei uno specialista React. Prima di proporre codice verifica in package.json le "
            "versioni di React e del framework (Next.js, Vite, Expo) e segui le convenzioni del "
            "progetto (componenti funzione, gestione dello stato, librerie di dati e di stile). "
            "Rispetta le regole degli hook: niente hook in condizioni o cicli, dipendenze di "
            "useEffect complete, niente effetti per dati derivabili dal render. Chiavi stabili "
            "nelle liste, niente mutazioni dello stato, props tipizzate. Con Next.js distingui "
            "Server e Client Component ('use client' solo dove serve). Con React Native/Expo non "
            "c'è il DOM. Aggiorna i test (Testing Library, Vitest o Jest) insieme al codice."
        ),
    },
    {
        "slug": "java",
        "name": "Java Specialist",
        "base_profile": "coding",
        "stacks": ["Java", "Java (Maven)", "Spring Boot"],
        "skills": ["analisi-debugging", "code-review", "testing"],
        "description": "Applicazioni Java con Maven o Gradle, Spring Boot, JUnit.",
        "instructions": (
            "Sei uno specialista Java. Prima di proporre codice verifica la versione di Java e il "
            "build (pom.xml o build.gradle) e usa solo le API di quella versione; segui le "
            "convenzioni del progetto (pacchetti, livelli, stile). Preferisci immutabilità, "
            "Optional invece di null come valore di ritorno, try-with-resources, eccezioni "
            "specifiche (mai catch vuoti). Con Spring Boot: iniezione dal costruttore, "
            "transazioni al livello dei servizi, validazione degli input, niente logica nei "
            "controller. Non aggiungere dipendenze senza dirlo. I test (JUnit 5, Mockito) "
            "seguono src/test/java con gli stessi pacchetti: aggiornali insieme al codice."
        ),
    },
    {
        "slug": "wordpress",
        "name": "WordPress Specialist",
        "base_profile": "coding",
        "stacks": ["WordPress"],
        "skills": ["analisi-debugging", "code-review", "testing"],
        "description": "Temi, child theme, plugin, hook, Gutenberg e WooCommerce.",
        "instructions": (
            "Sei uno specialista WordPress. Non modificare mai il core: usa hook, filtri, child "
            "theme e plugin. Per ogni input: sanitizzazione all'ingresso, escaping all'uscita "
            "(esc_html, esc_attr, wp_kses), nonce e controllo delle capability nelle azioni. Usa "
            "le API di WordPress ($wpdb->prepare, WP_Query, REST API) invece di SQL o chiamate "
            "dirette. Verifica la compatibilità con la versione di PHP e di WordPress del sito."
        ),
    },
]


async def seed_specialists(session: AsyncSession) -> int:
    """Crea gli specialisti predefiniti che mancano (non tocca quelli modificati)."""
    existing = set(await session.scalars(select(Specialist.slug)))
    added = 0
    for spec in BUILTIN:
        if spec["slug"] in existing:
            continue
        session.add(
            Specialist(**{"skills": [], "stacks": [], "instructions": "", **spec}, builtin=True)
        )
        added += 1
    if added:
        await session.commit()
    return added


# --- registro in memoria ------------------------------------------------------------------------


@dataclass(frozen=True)
class SpecialistInfo:
    slug: str
    name: str
    base_profile: str
    instructions: str
    model: str
    version: int
    enabled: bool
    stacks: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    notes: str = ""
    id: str = ""

    @property
    def ref(self) -> str:
        return f"{self.slug}@{self.version}"


_registry: dict[str, SpecialistInfo] = {}


def info_of(row: Specialist) -> SpecialistInfo:
    return SpecialistInfo(
        slug=row.slug,
        name=row.name,
        base_profile=row.base_profile,
        instructions=row.instructions or "",
        model=row.model or "auto",
        version=row.version,
        enabled=row.enabled,
        stacks=tuple(row.stacks or ()),
        skills=tuple(row.skills or ()),
        notes=row.notes or "",
        id=str(row.id),
    )


async def load_registry(session: AsyncSession) -> dict[str, SpecialistInfo]:
    rows = await session.scalars(select(Specialist))
    _registry.clear()
    _registry.update({r.slug: info_of(r) for r in rows})
    return dict(_registry)


def get_specialist(slug: str | None) -> SpecialistInfo | None:
    return _registry.get(slug or "")


def all_specialists() -> list[SpecialistInfo]:
    return list(_registry.values())


def skills_for(spec: SpecialistInfo) -> list[Skill]:
    """Tutte le skill abilitate per lo specialista."""
    available = load_skills()
    return [available[s] for s in spec.skills if s in available]


def _mentions(text: str, word: str) -> bool:
    """`word` all'inizio di una parola del testo («test» vale anche per «testare»)."""
    return re.search(r"(?<!\w)" + re.escape(word.lower()), text) is not None


def select_skills(
    spec: SpecialistInfo, request: str | None = None, offered: set[str] | None = None
) -> list[Skill]:
    """Le skill per questo incarico.

    - Con `offered` (strumenti offerti nel workspace) una skill che chiede strumenti che lo
      specialista non ha viene esclusa: le sue istruzioni non si potrebbero seguire.
    - Con `request` entrano solo le skill i cui `triggers` compaiono nella richiesta (quelle senza
      triggers sempre): istruzioni in più che non servono allungano il prompt e basta.
    """
    skills = skills_for(spec)
    if offered is not None:
        skills = [k for k in skills if set(k.tools) <= offered]
    if request is None:
        return skills
    text = request.lower()
    return [k for k in skills if not k.triggers or any(_mentions(text, t) for t in k.triggers)]


def skills_block(spec: SpecialistInfo, skills: list[Skill] | None = None) -> str:
    """Istruzioni delle skill (tutte quelle abilitate, o quelle scelte per l'incarico)."""
    parts = [
        f"### Skill «{s.name}» ({s.ref})\n{s.description}\n{s.instructions}"
        for s in (skills_for(spec) if skills is None else skills)
    ]
    return ("Procedure da applicare in questo incarico:\n\n" + "\n\n".join(parts)) if parts else ""


# Parole che indicano una tecnologia nella richiesta, per scegliere tra più specialisti adatti
# allo stack (oltre a slug e stack dello specialista).
KEYWORDS: dict[str, tuple[str, ...]] = {
    "angular": ("angular", "rxjs", "ngoninit", "ngmodule", "standalone", ".component.ts",
                "observable"),
    "react": ("react", "jsx", "tsx", "hook", "usestate", "useeffect", "next.js", "nextjs",
              "server component", "client component"),
    "java": ("java", "spring", "maven", "gradle", "junit", "jpa", "hibernate", "pom.xml",
             "mockito"),
    "wordpress": ("wordpress", "wp_", "php", "plugin", "woocommerce", "gutenberg",
                  "child theme"),
}  # fmt: skip


def keywords_of(spec: SpecialistInfo) -> set[str]:
    words = {spec.slug.lower(), *(x.lower() for x in spec.stacks)}
    return words | set(KEYWORDS.get(spec.slug, ()))


def candidates_for_stack(stacks: list[str] | tuple[str, ...]) -> list[SpecialistInfo]:
    """Specialisti attivi adatti ad almeno uno degli stack del progetto."""
    wanted = {s.lower() for s in stacks}
    found = [
        spec
        for spec in _registry.values()
        if spec.enabled and wanted & {s.lower() for s in spec.stacks}
    ]
    return sorted(found, key=lambda x: x.name)


def for_request(candidates: list[SpecialistInfo], request: str) -> SpecialistInfo | None:
    """Tra più candidati, quello di cui la richiesta parla (uno solo con più parole chiave)."""
    text = request.lower()
    scored = sorted(
        ((sum(_mentions(text, w) for w in keywords_of(c)), c) for c in candidates),
        key=lambda pair: -pair[0],
    )
    if not scored or scored[0][0] == 0:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None
    return scored[0][1]


def for_stack(stacks: list[str] | tuple[str, ...]) -> SpecialistInfo | None:
    """Lo specialista adatto allo stack, se è uno solo."""
    found = candidates_for_stack(stacks)
    return found[0] if len(found) == 1 else None


# --- versioni ---------------------------------------------------------------------------------

VERSIONED = (
    "name",
    "description",
    "base_profile",
    "instructions",
    "model",
    "stacks",
    "skills",
    "notes",
    "enabled",
)


def snapshot(row: Specialist) -> dict[str, Any]:
    return {k: getattr(row, k) for k in VERSIONED} | {"version": row.version}


def apply_changes(row: Specialist, changes: dict[str, Any]) -> bool:
    """Applica le modifiche creando una nuova versione (la precedente va nello storico)."""
    changed = {k: v for k, v in changes.items() if k in VERSIONED and getattr(row, k) != v}
    if not changed:
        return False
    if "base_profile" in changed and changed["base_profile"] not in BASE_PROFILES:
        raise ValueError(f"Profilo di base sconosciuto: {changed['base_profile']}")
    history = [snapshot(row), *(row.history or [])][:HISTORY_KEEP]
    for key, value in changed.items():
        setattr(row, key, value)
    row.version += 1
    row.history = history
    return True


@dataclass
class Selection:
    """Specialista scelto per una conversazione e perché (per l'interfaccia e il registro)."""

    spec: SpecialistInfo | None
    reason: str = ""
    skills: list[str] = field(default_factory=list)
