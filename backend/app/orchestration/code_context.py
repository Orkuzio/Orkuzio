"""I pezzi di codice che servono per una richiesta, trovati in automatico.

Serve a chi pianifica (un modello capace, spesso a pagamento): invece di fargli leggere il
progetto a colpi di strumenti, riceve subito le parti pertinenti con i numeri di riga.

1. La richiesta è in italiano, il codice no: un modello locale, che vede solo l'elenco dei
   file, la traduce in parole da cercare; un piccolo dizionario aggiunge quelle ovvie.
   (Con davanti anche i nomi delle funzioni il modello si limitava a ricopiarli.)
2. La ricerca è deterministica: le parole rare pesano di più, ogni riga trovata si allarga alla
   funzione che la contiene, i file corti entrano interi, fino al limite di caratteri.

Se il modello non risponde restano il dizionario e le parole della richiesta.
"""

import json
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.workspace import files
from app.workspace.sandbox import resolve_in_workspace

CODE_SUFFIXES = frozenset({
    ".php", ".js", ".jsx", ".ts", ".tsx", ".py", ".go", ".rs",
    ".java", ".kt", ".rb", ".vue", ".svelte", ".cs", ".swift",
})  # fmt: skip
# Librerie, file compressi e copie vecchie: riempirebbero il limite senza servire.
SKIPPED = re.compile(r"\.min\.|(^|/)(vendor|node_modules|dist|build)/|[._-](old|bak|backup)\.")
SYMBOL = re.compile(
    r"^\s*(?:(?:export|default|public|private|protected|static|async|abstract|final)\s+)*"
    r"(?:function\s*&?\s*(\w+)|(?:class|interface|trait)\s+(\w+)|const\s+([A-Z][A-Z0-9_]{2,})\b"
    r"|def\s+(\w+)|(?:fn|func)\s+(\w+))"
)
BUDGET_CHARS = 28_000
WHOLE_FILE_LINES = 130  # un file così corto si dà intero: a pezzi si capisce peggio
MAX_BLOCK_LINES = 60  # una funzione più lunga si taglia attorno alla riga trovata
AROUND_LINES = 15
CORE_WEIGHT = 2.0  # le parole della cosa da cambiare contano più di quelle della «simile»
PICKED_BONUS = 1.0  # il file indicato dal modello passa davanti a parità di parole
MAX_TERMS = 20
# Parole della richiesta usate come riserva: il prefisso trova anche le varianti («tariff»).
STEM_CHARS = 6
# Inizio della parola italiana → cosa si scrive di solito nel codice.
GLOSSARY: dict[str, tuple[str, ...]] = {
    "ammini": ("admin", "menu_page"),
    "carrel": ("cart",),
    "client": ("customer",),
    "email": ("mail",),
    "fattur": ("invoice",),
    "impost": ("option", "settings"),
    "ordin": ("order",),
    "pagam": ("payment",),
    "pagina": ("page",),
    "prenot": ("booking",),
    "prezz": ("price",),
    "prodot": ("product",),
    "salva": ("save", "update_option"),
    "sconto": ("discount",),
    "spediz": ("shipping",),
    "tariff": ("tariff", "price"),
    "utent": ("user",),
}


README = re.compile(r"^readme(\.(md|txt|rst|markdown))?$", re.I)
README_CHARS = 4_000
README_SCAN_CHARS = 40_000  # per cercarci le regole che riguardano la richiesta
RULE_CHARS = 300
RULE_STEM_CHARS = 5  # «sconto» e «sconti», «giorni» e «giorno»


def project_readme(root: str | Path, limit: int = README_CHARS) -> str:
    """Il README nella cartella del progetto, com'è su disco (non con le modifiche in sospeso):
    dice come il progetto deve comportarsi. Vuoto se non c'è. Senza, chi pianifica non può
    accorgersi che una richiesta segnala un difetto (benchmark del 25 dicembre, angular-2)."""
    try:
        names = sorted(p.name for p in Path(root).iterdir() if README.match(p.name))
        if not names:
            return ""
        target = resolve_in_workspace(root, names[0])
        text = target.read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return ""
    return text if len(text) <= limit else text[:limit] + "\n[… README troncato]"


def readme_rules(readme: str, request: str, limit: int = 3) -> str:
    """Le frasi del README che parlano della richiesta: almeno due parole o numeri in comune.
    Al coordinatore bastano queste: con il README intero ricopia nei compiti tutte le regole del
    progetto e divide il lavoro in più parti (misurato: da 2 a 5 compiti in media, park-6)."""

    def keys(text: str) -> set[str]:
        words = re.findall(r"[^\W\d_]{5,}|\d+", text.lower())
        return {w if w.isdigit() else w[:RULE_STEM_CHARS] for w in words}

    # Una voce di elenco o un paragrafo può andare a capo: si rimette su una riga sola.
    blocks = re.split(r"\n\s*\n|\n(?=\s*(?:[-*+]|\d+[.)])\s)|\n(?=#)", readme)
    rules = [" ".join(b.split()).lstrip("-*+ ") for b in blocks if not b.lstrip().startswith("#")]
    wanted = keys(request)
    # Una voce lunga è una descrizione (l'elenco delle cartelle), non una regola.
    scored = [(len(keys(r) & wanted), i) for i, r in enumerate(rules) if len(r) <= RULE_CHARS]
    best = sorted((x for x in scored if x[0] >= 2), key=lambda x: (-x[0], x[1]))[:limit]
    return "\n".join(f"- {rules[i]}" for i in sorted(i for _, i in best))


def readme_context(root: str | Path, request: str, limit: int = README_CHARS) -> str:
    """Il README per chi lavora in chat: intero se ci sta, altrimenti l'inizio e le frasi che
    parlano della richiesta. Misurato il 28 dicembre: dove le regole erano solo lì, 13 lavori
    riusciti su 17 se il modello le aveva viste, 1 su 7 altrimenti."""
    text = project_readme(root, README_SCAN_CHARS)
    if len(text) <= limit:
        return text
    start = text[: limit // 2].rsplit("\n", 1)[0]
    rules = readme_rules(text[len(start) :], request, limit=8)[: limit - len(start)]
    more = f"\nPiù avanti dice anche:\n{rules}" if rules else ""
    return f"{start}\n[… README troncato: leggilo se serve]{more}"


@dataclass(frozen=True)
class Source:
    path: str
    lines: list[str]

    def symbols(self) -> list[tuple[int, str]]:
        """(riga, nome) di funzioni, classi e costanti."""
        found = []
        for number, line in enumerate(self.lines, 1):
            if match := SYMBOL.match(line):
                found.append((number, next(g for g in match.groups() if g)))
        return found


@dataclass(frozen=True)
class Snippet:
    path: str
    ranges: list[tuple[int, int]]  # righe incluse, in ordine


def load_sources(root: str | Path, overlay: dict[str, str] | None = None) -> list[Source]:
    sources = []
    for rel in sorted(set(files.list_files(root)) | set(overlay or {})):
        if PurePosixPath(rel).suffix.lower() not in CODE_SUFFIXES or SKIPPED.search(rel):
            continue
        text = (overlay or {}).get(rel)
        if text is None:
            try:
                text = (Path(root) / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        lines = [line.rstrip("\r") for line in text.split("\n")]
        # L'a capo finale non è una riga in più: chi pianifica la indicava («righe 88-127» di un
        # file che ne ha 126) e la modifica, giusta, veniva rifiutata.
        if len(lines) > 1 and not lines[-1]:
            lines.pop()
        sources.append(Source(rel, lines))
    return sources


def terms_prompt(request: str, sources: list[Source]) -> str:
    listing = "\n".join(f"{s.path} ({len(s.lines)} righe)" for s in sources[:200])
    return (
        f"Richiesta: {request}\n\nFile del progetto:\n{listing}\n\n"
        "Bisogna trovare nel codice le parti da leggere per fare la richiesta. Rispondi solo con "
        'un JSON: {"cosa": ["..."], "simile": ["..."], "file": ["..."]}\n'
        "Ogni voce è UNA sola parola o un solo identificatore, senza spazi, in inglese come la "
        "scriverebbe un programmatore (per «numero di fattura» → invoice, invoice_number).\n"
        "- cosa: da 3 a 6 voci per il dato o il comportamento da cambiare.\n"
        "- simile: da 4 a 8 voci per trovare una funzione già esistente da imitare e i punti "
        "dove si collega: come si registrano le pagine e i menu, come si salvano e si leggono "
        "le impostazioni.\n"
        "- file: i percorsi dell'elenco che vanno sicuramente letti."
    )


def parse_terms(answer: str) -> tuple[list[str], list[str], list[str]]:
    """(parole della cosa da cambiare, parole della funzione simile, file) dalla risposta del
    modello; vuoti se non è un JSON usabile. Le voci di più parole si spezzano: «product id
    admin» nel codice non compare mai."""
    try:
        data = json.loads(answer[answer.index("{") : answer.rindex("}") + 1])
    except ValueError:
        return [], [], []

    def strings(key: str) -> list[str]:
        value = data.get(key) if isinstance(data, dict) else None
        return [v.strip() for v in value if isinstance(v, str)] if isinstance(value, list) else []

    def words(key: str) -> list[str]:
        found = [w for term in strings(key) for w in term.split() if len(w) >= 4]
        return list(dict.fromkeys(found))[:MAX_TERMS]

    return words("cosa"), words("simile"), strings("file")


def request_terms(request: str) -> list[str]:
    """Parole utili senza modello: quelle del dizionario e le radici lunghe della richiesta."""
    words = [w.lower() for w in re.findall(r"[A-Za-z_]{4,}", request)]
    known = [t for w in words for stem, terms in GLOSSARY.items() if w.startswith(stem)
             for t in terms]  # fmt: skip
    stems = [w[:STEM_CHARS] for w in words if len(w) >= STEM_CHARS]
    return list(dict.fromkeys([*known, *stems]))


def _block(source: Source, line: int, starts: list[int]) -> tuple[int, int]:
    """Le righe da mostrare attorno a `line`: la funzione che la contiene, se non è enorme."""
    total = len(source.lines)
    if total <= WHOLE_FILE_LINES:
        return 1, total
    start = max((s for s in starts if s <= line), default=1)
    end = min((s - 1 for s in starts if s > line), default=total)
    if end - start + 1 > MAX_BLOCK_LINES:
        start, end = max(start, line - AROUND_LINES), min(end, line + AROUND_LINES)
    return max(1, start - 2), end


def _merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for a, b in sorted(ranges):
        if merged and a <= merged[-1][1] + 3:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def find_snippets(
    sources: list[Source],
    terms: list[str],
    picked: list[str],
    budget: int = BUDGET_CHARS,
    core: list[str] | None = None,
) -> list[Snippet]:
    """`core`: le parole (anche tra `terms`) che indicano proprio la cosa da cambiare."""
    main = {t.lower() for t in core or []}
    wanted = list(dict.fromkeys(t.lower() for t in [*(core or []), *terms]))
    hits: dict[str, list[tuple[str, int]]] = {t: [] for t in wanted}
    for source in sources:
        for number, line in enumerate(source.lines, 1):
            lowered = line.lower()
            for term in wanted:
                if term in lowered:
                    hits[term].append((source.path, number))
    # Una parola che sta ovunque dice poco, una che sta in tre righe indica il punto.
    weight = {
        t: (CORE_WEIGHT if t in main else 1.0) / math.sqrt(len(found))
        for t, found in hits.items()
        if found
    }
    by_path = {s.path: s for s in sources}
    starts = {s.path: [n for n, _ in s.symbols()] for s in sources}
    blocks: dict[tuple[str, int, int], set[str]] = {}
    for term in weight:
        for path, number in hits[term]:
            a, b = _block(by_path[path], number, starts[path])
            blocks.setdefault((path, a, b), set()).add(term)
    # Il modello scrive a volte solo il nome del file, senza la cartella.
    asked = {p.removeprefix("./") for p in picked}
    chosen_files = {
        path for path in by_path if any(path == p or path.endswith(f"/{p}") for p in asked)
    }
    for path in chosen_files:
        total = len(by_path[path].lines)
        if total <= WHOLE_FILE_LINES:
            blocks.setdefault((path, 1, total), set())
    ranked = sorted(
        blocks,
        key=lambda k: (-(sum(weight[t] for t in blocks[k]) + PICKED_BONUS * (k[0] in chosen_files)),
                       k),
    )  # fmt: skip
    # Prima tutti i punti che nominano la cosa da cambiare: chi pianifica deve vedere ogni
    # posto dove si usa. Poi il punto migliore di ogni file (se no il file più lungo si prende
    # tutto lo spazio), poi il resto.
    first = [k for k in ranked if blocks[k] & main]
    best = {path: (path, a, b) for path, a, b in reversed(ranked)}
    order = dict.fromkeys([*first, *(k for k in ranked if k == best[k[0]]), *ranked])
    taken: dict[str, list[tuple[int, int]]] = {}
    used = 0
    for path, a, b in order:
        have = taken.get(path, [])
        new = [n for n in range(a, b + 1) if not any(x <= n <= y for x, y in have)]
        size = sum(len(by_path[path].lines[n - 1]) + 6 for n in new)
        if not new or used + size > budget:
            continue
        taken[path] = _merge([*have, (a, b)])
        used += size
    return [Snippet(path, taken[path]) for path in sorted(taken)]


def render(sources: list[Source], snippets: list[Snippet]) -> str:
    """I pezzi con i numeri di riga veri del file (chi pianifica li usa per indicare dove)."""
    by_path = {s.path: s for s in sources}
    out = []
    for snippet in snippets:
        lines = by_path[snippet.path].lines
        parts = [f"### {snippet.path} ({len(lines)} righe)"]
        for a, b in snippet.ranges:
            if a > 1:
                parts.append("...")
            parts += [f"{n}: {lines[n - 1].rstrip()}" for n in range(a, b + 1)]
        if snippet.ranges[-1][1] < len(lines):
            parts.append("...")
        out.append("\n".join(parts))
    return "\n\n".join(out)


async def relevant_code(
    root: str | Path,
    request: str,
    ask: Callable[[str], Awaitable[str]],
    *,
    overlay: dict[str, str] | None = None,
    budget: int = BUDGET_CHARS,
) -> tuple[str, list[Snippet]]:
    """(testo da dare a chi pianifica, pezzi scelti). `ask` interroga il modello locale."""
    sources = load_sources(root, overlay)
    if not sources:
        return "", []
    try:
        core, related, picked = parse_terms(await ask(terms_prompt(request, sources)))
    except Exception:  # noqa: BLE001 - senza modello si cerca con le parole della richiesta
        core, related, picked = [], [], []
    terms = [*related, *request_terms(request)]
    snippets = find_snippets(sources, terms, picked, budget, core)
    return render(sources, snippets), snippets
