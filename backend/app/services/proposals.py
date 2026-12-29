"""Proposte di modifica: l'agente le crea, l'utente le applica o le rifiuta (piano §3)."""

import asyncio
import difflib
import hashlib
import os
import re
import tempfile
import uuid
from contextvars import ContextVar
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import EditProposal, Workspace, utcnow
from app.workspace.sandbox import relative_to_root, resolve_in_workspace

MAX_FILE_BYTES = 1_000_000


class ProposalError(ValueError):
    """Errore pensato per essere letto dal modello: dice cosa fare per correggersi."""


class ProposalConflict(ProposalError):
    """Il file è cambiato dopo la proposta, o la proposta è già stata decisa."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def unified_diff(path: str, before: str, after: str) -> str:
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a/{path}" if before else "/dev/null",
        tofile=f"b/{path}",
    )
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)  # fmt: skip


def _read(path: Path) -> str:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ProposalError("File troppo grande per una modifica proposta")
    return path.read_text(encoding="utf-8")


# Prefisso dei numeri di riga di read_file (`f"{n:>5}  {riga}"`), che i modelli copiano spesso.
_LINE_NUMBER = re.compile(r"^ *\d+ {1,2}(?: |$)")


def _strip_line_numbers(text: str) -> str | None:
    """Il testo senza numeri di riga, se *tutte* le righe non vuote li hanno; altrimenti None."""
    lines = text.split("\n")
    filled = [line for line in lines if line.strip()]
    if not filled or not all(_LINE_NUMBER.match(line) for line in filled):
        return None
    return "\n".join(re.sub(r"^ *\d+  ?", "", line, count=1) if line.strip() else line
                     for line in lines)  # fmt: skip


def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _aligned(model_old: list[str], file_old: list[str], new_body: str) -> list[str]:
    """Le righe nuove con l'indentazione del file. `model_old` e `file_old`: le righe non vuote
    di old_text e quelle corrispondenti del file. Se le righe nuove sono tante quante le vecchie,
    ogni riga prende lo spostamento della sua; altrimenti la prima quello della prima e le altre
    il più frequente. Visto dal vivo: il modello copia la prima riga senza spazi (la incolla
    dopo il numero di riga) e le altre giuste; con un solo spostamento, preso dalla prima, le
    altre finivano 24 spazi più a destra."""
    if not new_body:
        return []
    shifts = [len(_indent(f)) - len(_indent(m)) for m, f in zip(model_old, file_old, strict=True)]
    char = "\t" if any(_indent(f).startswith("\t") for f in file_old) else " "
    common = max(set(shifts), key=shifts.count) if shifts else 0
    new_lines = new_body.split("\n")
    filled = [k for k, line in enumerate(new_lines) if line.strip()]
    pairwise = len(filled) == len(shifts)
    out = []
    for k, line in enumerate(new_lines):
        if not line.strip():
            out.append("")
            continue
        n = filled.index(k)
        shift = shifts[n] if pairwise else (shifts[0] if n == 0 and shifts else common)
        out.append(char * max(0, len(_indent(line)) + shift) + line.lstrip())
    return out


def _trim_blank(lines: list[str]) -> list[str]:
    """Senza le righe vuote (o di soli spazi) all'inizio e alla fine."""
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return lines


def _replace_ignoring_indent(content: str, old_text: str, new_text: str) -> str | None:
    """Sostituzione a righe intere che ignora gli spazi a inizio e fine riga.

    I modelli locali sbagliano spesso l'indentazione (contano male gli spazi dopo il numero di
    riga): se le righe di old_text, senza spazi ai bordi, compaiono *una sola volta* come righe
    consecutive del file, si sostituiscono e new_text prende l'indentazione del file.
    """
    old_lines = _trim_blank(old_text.split("\n"))
    key = [line.strip() for line in old_lines]
    if not any(key):
        return None
    lines = content.split("\n")
    stripped = [line.strip() for line in lines]
    n = len(key)
    hits = [i for i in range(len(lines) - n + 1) if stripped[i : i + n] == key]
    if len(hits) != 1:
        return None
    i = hits[0]
    pairs = [(m, lines[i + k]) for k, m in enumerate(old_lines) if m.strip()]
    body = "\n".join(_trim_blank(new_text.split("\n")))
    new_lines = _aligned([m for m, _ in pairs], [f for _, f in pairs], body)
    return "\n".join(lines[:i] + new_lines + lines[i + n :])


def _replace_ignoring_blank_lines(content: str, old_text: str, new_text: str) -> str | None:
    """Come `_replace_ignoring_indent`, ma conta solo le righe non vuote: i modelli aggiungono o
    tolgono spesso righe vuote (o di soli spazi) quando ricopiano un blocco. Vale solo se il
    punto è unico."""
    old_lines = _trim_blank(old_text.split("\n"))
    key = [line.strip() for line in old_lines if line.strip()]
    if not key:
        return None
    lines = content.split("\n")
    filled = [i for i, line in enumerate(lines) if line.strip()]
    stripped = [lines[i].strip() for i in filled]
    n = len(key)
    hits = [k for k in range(len(filled) - n + 1) if stripped[k : k + n] == key]
    if len(hits) != 1:
        return None
    start, end = filled[hits[0]], filled[hits[0] + n - 1]
    model_old = [line for line in old_lines if line.strip()]
    file_old = [lines[filled[hits[0] + k]] for k in range(n)]
    body = "\n".join(_trim_blank(new_text.split("\n")))
    new_lines = _aligned(model_old, file_old, body)
    return "\n".join(lines[:start] + new_lines + lines[end + 1 :])


SHORT_HINT = (
    " Usa un old_text corto (3-8 righe attorno al punto da cambiare), copiato da read_file: i "
    "blocchi lunghi riscritti a memoria non coincidono quasi mai."
)


LINES_HINT = (
    " Più semplice: passa start_line ed end_line (i numeri di read_file) e in old_text solo la "
    "prima di quelle righe."
)


def _mismatch(content: str, old_text: str) -> str:
    """Dove il testo del modello smette di coincidere con il file: la prima riga diversa e
    quella vera. Confronta le righe non vuote, senza spazi ai bordi."""
    key = [line.strip() for line in old_text.split("\n") if line.strip()]
    lines = content.split("\n")
    filled = [i for i, line in enumerate(lines) if line.strip()]
    stripped = [lines[i].strip() for i in filled]
    best: tuple[int, int] | None = None  # (righe coincidenti, posizione in filled)
    for k, line in enumerate(stripped):
        if not key or line != key[0]:
            continue
        same = 0
        while same < len(key) and k + same < len(stripped) and stripped[k + same] == key[same]:
            same += 1
        if best is None or same > best[0]:
            best = (same, k)
    if best is None or best[0] < 1 or best[0] >= len(key):
        return _closest(content, old_text) + SHORT_HINT
    same, k = best
    start = filled[k] + 1
    if k + same >= len(filled):
        return (f" Le prime {same} righe del tuo old_text coincidono con il file dalla riga "
                f"{start}, ma poi il file finisce: la tua riga «{key[same][:120]}» non c'è."
                + SHORT_HINT)  # fmt: skip
    real = filled[k + same]
    return (
        f" Le prime {same} righe del tuo old_text coincidono con il file dalla riga {start}; "
        f"poi la tua riga «{key[same][:120]}» nel file (riga {real + 1}) è "
        f"«{lines[real].strip()[:120]}»." + SHORT_HINT
    )


def _closest(content: str, old_text: str) -> str:
    first = next((line.strip() for line in old_text.split("\n") if line.strip()), "")
    candidates = [line.strip() for line in content.split("\n") if line.strip()]
    close = difflib.get_close_matches(first, candidates, n=2, cutoff=0.6)
    return (" Righe simili nel file: " + " | ".join(close)) if close else ""


DUPLICATE_MIN_CHARS = 15
# Spento dalla scrittura ibrida, che ha la sintassi controllata e la rilettura: lì aggiungere un
# blocco simile a uno esistente è normale (visto dal vivo: una seconda voce di menu, rifiutata
# perché ripeteva lo slug del menu padre).
REPEATS_ALLOWED: ContextVar[bool] = ContextVar("repeats_allowed", default=False)


DEFINITION = re.compile(r"(async def|def|class|(export )?(async )?function)\b")


def _duplicated(old_text: str, new_text: str) -> str | None:
    """Una riga di old_text che new_text scrive due volte per sbaglio: il modello voleva tenerla.
    Visto dal vivo: `wp_nonce_field(...)` duplicato sulla stessa riga del form.

    Vale solo dove l'errore è chiaro: due volte sulla stessa riga, due righe uguali di seguito, la
    stessa definizione due volte nello stesso blocco. Altrove ripetere è normale: due cicli «for x
    in righe:» sono due passate (misurato: la soluzione giusta rifiutata fino a fermare il lavoro).
    """
    if REPEATS_ALLOWED.get():
        return None
    old = [line for line in old_text.split("\n") if line.strip()]
    new = [line for line in new_text.split("\n") if line.strip()]
    for key in dict.fromkeys(line.strip() for line in old):
        if len(key) < DUPLICATE_MIN_CHARS or new_text.count(key) <= old_text.count(key):
            continue
        if max(line.count(key) for line in new) > max(line.count(key) for line in old):
            return key
        at = [i for i, line in enumerate(new) if line.strip() == key]
        for first, second in zip(at, at[1:], strict=False):
            if second == first + 1 or (
                DEFINITION.match(key) and _same_block(new[first : second + 1])
            ):
                return key
    return None


def _same_block(lines: list[str]) -> bool:
    """Prima e ultima riga allo stesso livello, senza uscire dal blocco in mezzo (due classi
    possono avere tutte e due `def __init__(self) -> None:`)."""
    indents = [len(line) - len(line.lstrip()) for line in lines]
    return indents[0] == indents[-1] and min(indents) == indents[0]


# Dove una riga che comincia con «+» è testo normale, non il segno di un diff.
_PLUS_IS_TEXT = {".md", ".mdx", ".markdown", ".rst", ".txt", ".csv", ".diff", ".patch"}
# «+codice» o «+    codice»: con un solo spazio può essere un'espressione («+ altro») o un elenco.
_DIFF_MARK = re.compile(r"^\+(?! \S)")


def without_diff_marks(path: str, content: str, new_text: str) -> str:
    """new_text senza i «+» copiati da un diff (e senza le righe «-» del file che toglierebbe).

    Visto dal vivo: gpt-oss:20b trova la correzione giusta e scrive «+filtered = …»; il «+»
    finiva nel file e il codice non partiva più. Se il file ha già righe così, non si tocca."""
    if Path(path).suffix.lower() in _PLUS_IS_TEXT:
        return new_text
    lines = new_text.split("\n")
    plus = [line for line in lines if line.startswith("+")]
    if not plus or not all(_DIFF_MARK.match(line) for line in plus):
        return new_text
    existing = content.replace("\r\n", "\n").split("\n")
    if any(line.startswith("+") for line in existing):
        return new_text
    known = {line.strip() for line in existing if line.strip()}
    return "\n".join(
        line.removeprefix("+")
        for line in lines
        if not (line.startswith("-") and line[1:].strip() in known)
    )


_ESCAPED = re.compile(r'\\([ntr"\\])')
_UNESCAPED = {"n": "\n", "t": "\t", "r": "", '"': '"', "\\": "\\"}


def _splits_a_string(text: str) -> bool:
    """Vero se un a capo cade forse dentro una stringa: due righe di seguito con le virgolette
    spaiate, come `"` e `".join(x)`."""
    lines = text.replace('"""', "").replace("'''", "").split("\n")
    return any(
        first.count(quote) % 2 and second.count(quote) % 2
        for first, second in zip(lines, lines[1:], strict=False)
        for quote in "\"'`"
    )


def with_real_newlines(content: str, old_text: str, new_text: str) -> tuple[str, str]:
    """old_text e new_text con gli a capo veri, se il modello li ha scritti come «\\n».

    Visto dal vivo: qwen3 con ragionamento manda la correzione giusta su una riga sola, con «\\n»
    al posto degli a capo, e ripete la stessa chiamata a ogni rifiuto. Vale solo se il testo
    rimesso a posto è davvero nel file; nel dubbio resta tutto com'è."""
    if "\n" in old_text or "\\n" not in old_text or old_text in content:
        return old_text, new_text
    in_file = [line.strip() for line in content.splitlines() if line.strip()]
    # Tutto con una barra di troppo (anche virgolette e barre), oppure soltanto gli a capo.
    for restore in (
        lambda text: _ESCAPED.sub(lambda m: _UNESCAPED[m[1]], text),
        lambda text: text.replace("\\n", "\n"),
    ):
        old = restore(old_text)
        key = [line.strip() for line in (_strip_line_numbers(old) or old).split("\n")]
        key = [line for line in key if line]
        n = len(key)
        if not key or not any(in_file[i : i + n] == key for i in range(len(in_file) - n + 1)):
            continue
        new = new_text if "\n" in new_text else restore(new_text)
        if new != new_text and _splits_a_string(new):
            continue
        return old, new
    return old_text, new_text


def replace_once(content: str, old_text: str, new_text: str) -> str:
    """Sostituisce `old_text`, che deve comparire esattamente una volta.

    Se il testo esatto non c'è, prova (in ordine) senza i fine riga Windows, senza i numeri di
    riga copiati da read_file, ignorando l'indentazione e poi anche le righe vuote; ognuno vale
    solo se il punto è unico. Se non lo trova, l'errore dice dove il testo smette di coincidere.
    """
    if not old_text:
        raise ProposalError("old_text è vuoto: per un file nuovo usa create_file")
    if (line := _duplicated(old_text, new_text)) is not None:
        raise ProposalError(
            f"new_text ripete una riga che c'è già: «{line[:120]}». In new_text scrivi il testo "
            "come deve diventare, con quella riga una volta sola."
        )
    count = content.count(old_text)
    if count == 1:
        return content.replace(old_text, new_text, 1)
    if count > 1:
        raise ProposalError(
            f"old_text compare {count} volte. Includi qualche riga di contesto in più "
            "così che identifichi un solo punto."
        )
    crlf = "\r\n" in content
    text = content.replace("\r\n", "\n") if crlf else content
    attempts = [(old_text, new_text)]
    if (old_plain := _strip_line_numbers(old_text)) is not None:
        attempts.append((old_plain, _strip_line_numbers(new_text) or new_text))
    result: str | None = None
    for old, new in attempts:
        if text.count(old) == 1:
            result = text.replace(old, new, 1)
            break
        if text.count(old) == 0 and (
            (result := _replace_ignoring_indent(text, old, new))
            or (result := _replace_ignoring_blank_lines(text, old, new))
        ):
            break
    if result is None:
        raise ProposalError(
            "old_text non trovato nel file. Rileggi il file con read_file e copia il testo "
            "esatto, senza i numeri di riga." + _mismatch(text, old_text) + LINES_HINT
        )
    return result.replace("\n", "\r\n") if crlf else result


def _true_end(lines: list[str], old_text: str, start: int, end: int) -> int:
    """L'ultima riga da sostituire. Se il modello ha copiato in old_text un blocco che nel file
    c'è davvero da `start` in poi, vale il blocco: visto dal vivo un `end_line` più corto, che
    lasciava nel file le ultime righe due volte."""
    old = [line.strip() for line in _trim_blank(old_text.split("\n"))]
    stop = start - 1 + len(old)
    if stop > end and [line.strip() for line in lines[start - 1 : stop]] == old:
        return stop
    return end


def _repeated_tail(lines: list[str], new_text: str, start: int, end: int) -> int:
    """Quante righe alla fine di new_text ci sono già, uguali, subito dopo `end`: resterebbero
    due volte. 0 se non è chiaro (righe troppo comuni, come una parentesi)."""
    if REPEATS_ALLOWED.get():
        return 0
    new = [line.strip() for line in _trim_blank(new_text.split("\n"))]
    old = [line.strip() for line in lines[start - 1 : end]]
    after = [line.strip() for line in lines[end : end + len(new)]]
    for n in range(min(len(new), len(after)), 0, -1):
        tail = new[-n:]
        if tail == after[:n] and sum(map(len, tail)) >= DUPLICATE_MIN_CHARS and old[-n:] != tail:
            return n
    return 0


def _with_file_indent(first: str, file_line: str, new_text: str) -> str:
    """new_text con l'indentazione del file, se il modello l'ha persa copiando la prima riga o
    ne ha messa di più."""
    lines = new_text.split("\n")
    filled = [i for i, line in enumerate(lines) if line.strip()]
    if not filled or first.strip() != file_line.strip():
        return new_text
    given, real = _indent(first), _indent(file_line)
    if given == real or _indent(lines[filled[0]]) != given:
        return new_text
    if given.startswith(real):  # rientro di troppo, uguale per tutto il blocco
        if not all(_indent(lines[i]).startswith(given) for i in filled):
            return new_text
        return "\n".join(line.removeprefix(given[len(real) :]) for line in lines)
    if not real.startswith(given):
        return new_text
    missing = real[len(given) :]
    rest = [len(_indent(lines[i])) for i in filled[1:]]
    opens = lines[filled[0]].rstrip().endswith((":", "{", "(", "["))
    # Le altre righe sono già al posto giusto: è saltato solo il rientro della prima.
    only_first = bool(rest) and min(rest) >= len(real) + opens
    shifted = filled[:1] if only_first else filled
    for i in shifted:
        lines[i] = missing + lines[i]
    return "\n".join(lines)


def replace_lines(content: str, first_line: str, new_text: str, start: int, end: int) -> str:
    """Sostituisce le righe da `start` a `end` (comprese), coi numeri che mostra read_file.

    Ai modelli piccoli ricopiare un blocco carattere per carattere riesce di rado (dal vivo:
    qwen3 1 modifica riuscita su 7); indicare le righe sì. `first_line` è la riga `start` come
    la ricorda il modello: se non coincide i numeri sono vecchi o sbagliati e non si tocca niente.
    """
    crlf = "\r\n" in content
    lines = content.replace("\r\n", "\n").split("\n")
    total = len(lines) - (lines[-1] == "")
    if not 1 <= start <= end <= total:
        raise ProposalError(
            f"Righe {start}-{end} fuori dal file, che ha {total} righe. Rileggilo con read_file."
        )
    first = first_line.strip("\n").split("\n")[0]
    # I numeri di riga si tolgono dal testo nuovo solo se il modello li ha copiati anche qui.
    numbered = _strip_line_numbers(first)
    first = numbered or first
    if not first.strip() and lines[start - 1].strip():
        raise ProposalError(f"In old_text copia la riga {start}, la prima da sostituire.")
    if first.strip() != lines[start - 1].strip():
        found = [i + 1 for i, line in enumerate(lines) if line.strip() == first.strip()]
        where = f" Quella riga è alla {', '.join(map(str, found[:5]))}." if found else ""
        raise ProposalError(
            f"La riga {start} del file è «{lines[start - 1].strip()[:120]}», non "
            f"«{first.strip()[:120]}».{where} Rileggi il punto con read_file e correggi i numeri."
        )
    old_text = first_line.replace("\r\n", "\n")
    end = _true_end(lines, _strip_line_numbers(old_text) or old_text, start, end)
    replaced = "\n".join(lines[start - 1 : end])
    new_text = new_text.replace("\r\n", "\n")
    if numbered is not None:
        new_text = _strip_line_numbers(new_text) or new_text
    new_text = _with_file_indent(first, lines[start - 1], new_text)
    if (line := _duplicated(replaced, new_text)) is not None:
        raise ProposalError(
            f"new_text ripete una riga che c'è già: «{line[:120]}». In new_text scrivi il testo "
            "come deve diventare, con quella riga una volta sola."
        )
    if again := _repeated_tail(lines, new_text, start, end):
        raise ProposalError(
            f"Le ultime righe di new_text ci sono già nel file dopo la riga {end} (fino alla "
            f"{end + again}): resterebbero due volte. Usa end_line={end + again}, oppure toglile "
            "da new_text."
        )
    lines[start - 1 : end] = new_text.removesuffix("\n").split("\n") if new_text else []
    result = "\n".join(lines)
    return result.replace("\n", "\r\n") if crlf else result


async def propose_edit(
    session: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID | None,
    path: str,
    old_text: str,
    new_text: str,
    explanation: str = "",
    *,
    overlay: dict[str, str] | None = None,
    lines: tuple[int, int] | None = None,
) -> EditProposal:
    """Con `lines` si sostituiscono quelle righe (`old_text` è la prima), altrimenti `old_text`.

    Con `overlay` (tavolo di lavoro) si parte dal file come l'hanno già modificato i colleghi:
    le proposte vanno poi applicate nell'ordine in cui sono state fatte."""
    target = resolve_in_workspace(workspace.root_path, path, must_exist=False)
    rel = relative_to_root(workspace.root_path, target)
    pending = overlay.get(rel) if overlay else None
    if pending is None and not target.is_file():
        raise ProposalError(f"Non è un file: {path}")
    before = pending if pending is not None else _read(target)
    old_text, new_text = with_real_newlines(before, old_text, new_text)
    new_text = without_diff_marks(rel, before, new_text)
    after = (
        replace_lines(before, old_text, new_text, *lines)
        if lines
        else replace_once(before, old_text, new_text)
    )
    if after == before:
        raise ProposalError("La modifica non cambia nulla")
    proposal = EditProposal(
        workspace_id=workspace.id,
        conversation_id=conversation_id,
        path=rel,
        # Anche su un file creato da un collega: si applica dopo la sua creazione.
        kind="edit",
        explanation=explanation,
        base_sha256=sha256_text(before),
        new_content=after,
        diff=unified_diff(rel, before, after),
    )
    session.add(proposal)
    await session.flush()
    return proposal


async def _own_new_file(
    session: AsyncSession, workspace: Workspace, conversation_id: uuid.UUID | None, rel: str
) -> list[EditProposal]:
    """Le proposte in attesa con cui questo stesso lavoro sta creando `rel`, dall'ultima: chi
    riscrive da zero un proprio file nuovo le sostituisce, senza doverle prima ritirare una a una
    (visto dal vivo: al terzo ritiro il modello veniva fermato, con il file già tolto)."""
    if conversation_id is None:
        return []
    found = await session.scalars(
        select(EditProposal)
        .where(
            EditProposal.workspace_id == workspace.id,
            EditProposal.conversation_id == conversation_id,
            EditProposal.path == rel,
            EditProposal.status == "pending",
        )
        .order_by(EditProposal.created_at.desc())
    )
    mine = list(found)
    return mine if any(p.kind == "create" for p in mine) else []


async def propose_create(
    session: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID | None,
    path: str,
    content: str,
    explanation: str = "",
    *,
    overlay: dict[str, str] | None = None,
) -> EditProposal:
    target = resolve_in_workspace(workspace.root_path, path, must_exist=False)
    rel = relative_to_root(workspace.root_path, target)
    if target.exists():
        raise ProposalError(f"Il file esiste già: {path}. Per modificarlo usa propose_edit")
    mine = await _own_new_file(session, workspace, conversation_id, rel)
    if overlay and rel in overlay and not (mine and mine[0].new_content == overlay[rel]):
        raise ProposalError(f"Un collega ha già proposto {path}: per cambiarlo usa propose_edit")
    for replaced in mine:
        reject_proposal(replaced)
    proposal = EditProposal(
        workspace_id=workspace.id,
        conversation_id=conversation_id,
        path=rel,
        kind="create",
        explanation=explanation,
        base_sha256=None,
        new_content=content,
        diff=unified_diff(rel, "", content),
    )
    session.add(proposal)
    await session.flush()
    return proposal


def _atomic_write(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = target.stat().st_mode if target.exists() else None
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def apply_proposal(proposal: EditProposal, workspace: Workspace) -> None:
    if proposal.status != "pending":
        raise ProposalConflict(f"Proposta già {proposal.status}")
    target = resolve_in_workspace(workspace.root_path, proposal.path, must_exist=False)
    if proposal.kind == "create":
        if target.exists():
            raise ProposalConflict("Il file è stato creato nel frattempo")
    else:
        if not target.is_file() or sha256_text(_read(target)) != proposal.base_sha256:
            raise ProposalConflict(
                "Il file è cambiato dopo la proposta: chiedi all'agente di rifarla"
            )
    before = None if proposal.kind == "create" else _read(target)
    _atomic_write(target, proposal.new_content)
    proposal.status = "applied"
    proposal.decided_at = utcnow()
    proposal.previous_content = before
    proposal.revertible = True


def _check_revert(proposal: EditProposal, current: str | None) -> None:
    """Si annulla solo una modifica applicata con lo stato precedente salvato, su un file che è
    ancora come l'ha lasciato (altrimenti si perderebbero modifiche fatte dopo)."""
    if proposal.status != "applied":
        raise ProposalConflict(f"Proposta {proposal.status}: si annullano solo quelle applicate")
    if not proposal.revertible:
        raise ProposalConflict(
            "Applicata prima che si potesse annullare: manca lo stato precedente"
        )
    if current is None or sha256_text(current) != sha256_text(proposal.new_content):
        raise ProposalConflict(
            f"{proposal.path} è cambiato dopo l'applicazione: annullare cancellerebbe quelle "
            "modifiche"
        )


def _current(workspace: Workspace, path: str) -> str | None:
    target = resolve_in_workspace(workspace.root_path, path, must_exist=False)
    return _read(target) if target.is_file() else None


def restore(target: Path, content: str | None) -> None:
    """Il file com'era prima di una modifica (None: non c'era)."""
    if content is None:
        target.unlink(missing_ok=True)
    else:
        _atomic_write(target, content)


def revert_proposals(proposals: list[EditProposal], workspace: Workspace) -> None:
    """Annulla modifiche applicate, dall'ultima alla prima: prima controlla che si possano
    annullare *tutte* (simulando i file passo per passo), poi scrive. Tutto o niente."""
    ordered = sorted(proposals, key=lambda p: p.decided_at or p.created_at, reverse=True)
    simulated: dict[str, str | None] = {}
    for proposal in ordered:
        current = (
            simulated[proposal.path]
            if proposal.path in simulated
            else _current(workspace, proposal.path)
        )
        _check_revert(proposal, current)
        simulated[proposal.path] = proposal.previous_content  # None = file tolto
    for proposal in ordered:
        target = resolve_in_workspace(workspace.root_path, proposal.path, must_exist=False)
        restore(target, proposal.previous_content)
        proposal.status = "reverted"
        proposal.reverted_at = utcnow()


def fits(proposal: EditProposal, current: str | None) -> bool:
    if proposal.kind == "create":
        return current is None
    return current is not None and sha256_text(current) == proposal.base_sha256


def _chain_before(
    proposal: EditProposal, pending: list[EditProposal], current: str | None
) -> list[EditProposal]:
    """Le modifiche in attesa sullo stesso file da applicare prima di questa, in ordine. Vuota
    se si applica già così, o se nessuna catena la collega al file com'è ora."""
    chain: list[EditProposal] = []
    step = proposal
    while not fits(step, current):
        previous = [
            p
            for p in pending
            if p is not proposal
            and p not in chain
            and p.path == proposal.path
            and p.created_at <= step.created_at
            and sha256_text(p.new_content) == step.base_sha256
        ]
        if step.kind == "create" or not previous:
            return []
        step = max(previous, key=lambda p: p.created_at)
        chain.insert(0, step)
    return chain


def apply_in_order(
    proposal: EditProposal, pending: list[EditProposal], workspace: Workspace
) -> list[EditProposal]:
    """Applica la proposta e, prima, quelle in attesa da cui parte. Restituisce queste ultime."""
    before: list[EditProposal] = []
    if proposal.status == "pending":
        before = _chain_before(proposal, pending, _current(workspace, proposal.path))
    for step in [*before, proposal]:
        apply_proposal(step, workspace)
    return before


async def apply_with_chain(
    session: AsyncSession, proposal: EditProposal, workspace: Workspace
) -> list[EditProposal]:
    """Come dal pannello Modifiche: applica la proposta e, prima, quelle in attesa sullo stesso
    file da cui parte. Restituisce queste ultime; chi chiama fa il commit."""
    pending = list(
        await session.scalars(
            select(EditProposal).where(
                EditProposal.workspace_id == workspace.id,
                EditProposal.path == proposal.path,
                EditProposal.status == "pending",
            )
        )
    )
    return await asyncio.to_thread(apply_in_order, proposal, pending, workspace)


async def run_proposals(
    session: AsyncSession, state: dict | None, conversation_ids: list[uuid.UUID]
) -> list[EditProposal]:
    """Le modifiche di un lavoro al tavolo (le conversazioni dei suoi compiti). Per una
    correzione vengono prima quelle non rifiutate del lavoro da cui parte: si approvano insieme."""
    from app.sandbox import user_tests

    seeds = await user_tests.seed_conversations(session, state)
    found: list[EditProposal] = []
    if seeds:
        found += await session.scalars(
            select(EditProposal)
            .where(EditProposal.conversation_id.in_(seeds), EditProposal.status != "rejected")
            .order_by(EditProposal.created_at)
        )
    if conversation_ids:
        found += await session.scalars(
            select(EditProposal)
            .where(EditProposal.conversation_id.in_(conversation_ids))
            .order_by(EditProposal.created_at)
        )
    return found


def reject_proposal(proposal: EditProposal) -> None:
    if proposal.status != "pending":
        raise ProposalConflict(f"Proposta già {proposal.status}")
    proposal.status = "rejected"
    proposal.decided_at = utcnow()


async def withdraw_last(
    session: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID | None,
    path: str,
    *,
    overlay: dict[str, str] | None = None,
) -> EditProposal:
    """Ritira l'ultima modifica in attesa su un file, anche di un collega, e riporta `overlay` a
    com'era prima. Solo l'ultima: le precedenti fanno da base a quelle venute dopo."""
    rel = relative_to_root(
        workspace.root_path, resolve_in_workspace(workspace.root_path, path, must_exist=False)
    )
    query = select(EditProposal).where(
        EditProposal.workspace_id == workspace.id,
        EditProposal.path == rel,
        EditProposal.status == "pending",
    )
    pending = list(await session.scalars(query.order_by(EditProposal.created_at.desc())))
    # La cima della catena che questo lavoro vede: quella che ha prodotto il file in sospeso.
    seen = overlay.get(rel) if overlay is not None else None
    last = next(
        (
            p
            for p in pending
            if (p.new_content == seen if seen is not None else p.conversation_id == conversation_id)
        ),
        None,
    )
    if last is None:
        raise ProposalError(f"Non ci sono modifiche in attesa da ritirare su {rel}")
    reject_proposal(last)
    await session.flush()
    if overlay is not None:
        previous = next(
            (
                p
                for p in pending
                if p is not last and sha256_text(p.new_content) == last.base_sha256
            ),
            None,
        )
        if previous is None:
            overlay.pop(rel, None)
        else:
            overlay[rel] = previous.new_content
    return last


# --- diff degli agenti CLI ---------------------------------------------------------------
# Claude Code e Copilot lavorano in sola lettura: le modifiche le scrivono come diff unificato
# nella risposta. Qui il diff diventa una proposta normale (diff, Applica/Rifiuta): ogni hunk è
# una sostituzione «righe vecchie → righe nuove», con le stesse tolleranze di propose_edit.

_FILE_HEADER = re.compile(r"^--- (?:a/)?(?P<old>\S+).*\n\+\+\+ (?:b/)?(?P<new>\S+)", re.M)
_HUNK = re.compile(r"^@@[^@]*@@.*$", re.M)
DEV_NULL = "/dev/null"


def extract_diffs(text: str) -> list[tuple[str, str]]:
    """(percorso, diff di quel file) per ogni file del diff unificato nel testo, nell'ordine.
    Un file nuovo ha il percorso vecchio /dev/null: lo dice la prima riga del suo diff."""
    out: list[tuple[str, str]] = []
    headers = list(_FILE_HEADER.finditer(text))
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        body = text[header.end() : end]
        fence = body.find("\n```")
        if fence != -1:
            body = body[:fence]  # fine del blocco di codice: il resto è testo della risposta
        path = header.group("new")
        if path == DEV_NULL:
            continue  # file cancellato: non lo proponiamo
        old = header.group("old")
        out.append((path, (f"{DEV_NULL}\n" if old == DEV_NULL else "") + body.strip("\n")))
    return out


_WITHDRAW = re.compile(r"^[ \t>*_-]*RITIRA:\**[ \t]*`?(?P<path>[^\s`*]+)", re.M)


def extract_withdrawals(text: str) -> list[tuple[str, bool]]:
    """(percorso, tutto il file) per le proposte che la risposta chiede di ritirare: una riga
    «RITIRA: percorso» toglie l'ultima modifica in attesa; un diff che cancella il file (verso
    /dev/null) toglie tutto ciò che lo ha creato. Un agente CLI non ha altro modo di dirlo."""
    out = [(m.group("path").removeprefix("./"), False) for m in _WITHDRAW.finditer(text)]
    out += [
        (m.group("old").removeprefix("./"), True)
        for m in _FILE_HEADER.finditer(text)
        if m.group("new") == DEV_NULL
    ]
    return out


async def withdraw_requested(
    session: AsyncSession, workspace: Workspace, overlay: dict[str, str], text: str
) -> list[EditProposal]:
    """Esegue i ritiri che una revisione chiede (vedi extract_withdrawals), prima del giro di
    correzione: chi corregge lavora in scrittura ibrida e non ha lo strumento per farlo."""
    root = Path(workspace.root_path)
    taken: list[EditProposal] = []
    for path, whole in extract_withdrawals(text):
        # Un file già su disco non si cancella con un ritiro: solo ciò che esiste tra le proposte.
        tries = 20 if whole and not (root / path).is_file() else 0 if whole else 1
        for _ in range(tries):
            if path not in overlay:
                break
            try:
                taken.append(await withdraw_last(session, workspace, None, path, overlay=overlay))
            except ProposalError:
                break
    return taken


def _hunks(diff: str) -> list[tuple[str, str]]:
    """(righe vecchie, righe nuove) per ogni hunk. Senza intestazioni @@ è un solo hunk."""
    parts = _HUNK.split(diff) if _HUNK.search(diff) else [diff]
    out: list[tuple[str, str]] = []
    for part in parts:
        old: list[str] = []
        new: list[str] = []
        for line in part.split("\n"):
            if line.startswith("\\"):
                continue  # «\ No newline at end of file»
            if line.startswith("-"):
                old.append(line[1:])
            elif line.startswith("+"):
                new.append(line[1:])
            else:
                # Contesto: i modelli tolgono spesso lo spazio iniziale delle righe vuote.
                context = line[1:] if line.startswith(" ") else line
                old.append(context)
                new.append(context)
        if any(line.strip() for line in old) or any(line.strip() for line in new):
            out.append(("\n".join(_trim_blank(old)), "\n".join(_trim_blank(new))))
    return out


def _patched(content: str, diff: str) -> str:
    crlf = "\r\n" in content
    after = apply_patch(content.replace("\r\n", "\n") if crlf else content, diff)
    return after.replace("\n", "\r\n") if crlf else after


def apply_patch(content: str, diff: str) -> str:
    """Applica gli hunk in ordine; un hunk che non si ritrova dice quale e perché."""
    hunks = _hunks(diff)
    if not hunks:
        raise ProposalError("Il diff non contiene modifiche")
    for n, (old, new) in enumerate(hunks, 1):
        if not old.strip():
            raise ProposalError(
                f"Hunk {n}: nessuna riga di contesto, non si sa dove inserirlo. Ripeti il diff "
                "con almeno 3 righe di contesto copiate esatte dal file."
            )
        try:
            content = replace_once(content, old, new)
        except ProposalError as exc:
            raise ProposalError(f"Hunk {n} di {len(hunks)}: {exc}") from exc
    return content


async def propose_patch(
    session: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID | None,
    path: str,
    diff: str,
    explanation: str = "",
    *,
    overlay: dict[str, str] | None = None,
) -> EditProposal:
    """Un diff unificato di un file → una proposta (modifica, o creazione se il file è nuovo)."""
    if diff.startswith(f"{DEV_NULL}\n"):
        added = [line[1:] for line in diff.split("\n")[1:] if line.startswith("+")]
        return await propose_create(
            session, workspace, conversation_id, path, "\n".join(added) + "\n", explanation,
            overlay=overlay,
        )  # fmt: skip
    target = resolve_in_workspace(workspace.root_path, path, must_exist=False)
    rel = relative_to_root(workspace.root_path, target)
    pending = overlay.get(rel) if overlay else None
    if pending is None and not target.is_file():
        raise ProposalError(f"Non è un file: {path}")
    before = pending if pending is not None else _read(target)
    try:
        after = _patched(before, diff)
    except ProposalError:
        if pending is None or not target.is_file():
            raise
        # Scritto sul file com'è su disco, senza le modifiche ancora in sospeso dei colleghi
        # (un agente CLI legge dal disco): proposta sul file originale, detta chiaramente.
        before = _read(target)
        after = _patched(before, diff)
        explanation = (
            f"{explanation} — scritta sul file originale: un collega ha già una modifica in "
            "sospeso su questo file; applicane una sola, o rifai l'altra dopo"
        ).strip(" —")
    if after == before:
        raise ProposalError("La modifica non cambia nulla")
    proposal = EditProposal(
        workspace_id=workspace.id, conversation_id=conversation_id, path=rel, kind="edit",
        explanation=explanation, base_sha256=sha256_text(before), new_content=after,
        diff=unified_diff(rel, before, after),
    )  # fmt: skip
    session.add(proposal)
    await session.flush()
    return proposal
