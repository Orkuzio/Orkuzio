import asyncio
import hashlib
import json
import re
from collections import OrderedDict
from dataclasses import asdict
from typing import Any

from app.services.proposals import (
    ProposalError,
    propose_create,
    propose_edit,
    propose_patch,
    unified_diff,
    withdraw_last,
)
from app.tools.base import Tool, ToolContext, ToolResult, obj
from app.workspace import files
from app.workspace.sandbox import WorkspacePathError, resolve_in_workspace


def _bool(args: dict[str, Any], key: str) -> bool:
    """I modelli a volte passano i booleani come stringa: "false" deve restare False."""
    value = args.get(key, False)
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "si", "sì"}
    return bool(value)


def _int(args: dict[str, Any], key: str, default: int | None) -> int | None:
    value = args.get(key, default)
    if value in (None, ""):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def _intended(ctx: ToolContext, path: str) -> tuple[str, str]:
    """(percorso da usare, avviso per il modello): un nome scritto male si corregge, e si dice."""
    right = await asyncio.to_thread(files.intended_path, ctx.ws.root_path, path, ctx.overlay)
    if right is None:
        return path, ""
    return right, (
        f"ATTENZIONE: {path} non esiste, il percorso giusto è {right} e ho usato quello. "
        f"D'ora in poi scrivi {right}.\n"
    )


async def list_dir(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path, fixed = await _intended(ctx, str(args.get("path") or "."))
    depth = max(1, min(_int(args, "depth", 2) or 2, 4))
    entries = await asyncio.to_thread(files.list_dir, ctx.ws.root_path, path, depth)
    if not entries:
        return ToolResult(f"{path}: nessun file (o tutti ignorati da .gitignore)", {"path": path})
    lines = [f"{e['path']}/" if e["type"] == "dir" else f"{e['path']}  ({e['size']} B)"
             for e in entries[:400]]  # fmt: skip
    if len(entries) > 400:
        lines.append(f"[… altre {len(entries) - 400} voci: usa un path più specifico]")
    return ToolResult(fixed + "\n".join(lines), {"path": path, "count": len(entries)})


SHORT_FILE_LINES = 400


async def read_file(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path, fixed = await _intended(ctx, str(args.get("path") or ""))
    start = _int(args, "start_line", 1) or 1
    end = _int(args, "end_line", None)
    if end is not None and end < start:
        # Visto dal vivo: «righe 148-142» tre volte di fila, con un risultato vuoto ogni volta.
        return ToolResult(
            f"ERRORE: end_line ({end}) è prima di start_line ({start}). Per leggere dalla riga "
            f"{start} usa end_line maggiore, oppure ometti end_line.",
            {"path": path},
            is_error=True,
        )
    try:
        content = await asyncio.to_thread(
            files.read_text, ctx.ws.root_path, path, start, end, ctx.overlay
        )
    except files.WorkspacePathError as exc:
        # Visto dal vivo: lo stesso file inventato letto 8 volte da tre modelli. Si dice cosa
        # c'è davvero, così il modello si corregge.
        near = await asyncio.to_thread(files.nearby_files, ctx.ws.root_path, path)
        listing = ("\nFile che esistono qui vicino: " + ", ".join(near)) if near else ""
        return ToolResult(f"{exc}.{listing}\nNon inventare percorsi: usa uno di questi, "
                          "list_dir o search.", {"path": path}, is_error=True)  # fmt: skip
    whole = False
    if content.total_lines <= SHORT_FILE_LINES and (
        content.start_line > 1 or content.end_line < content.total_lines
    ):
        # File corto: si legge intero una volta sola, invece di dieci pezzi (visto dal vivo:
        # un file di 383 righe letto a pezzi dieci volte, «righe 1-1» quattro volte).
        content = await asyncio.to_thread(
            files.read_text, ctx.ws.root_path, path, 1, None, ctx.overlay
        )
        whole = True
    numbered = "\n".join(
        f"{n:>5}  {line}" for n, line in enumerate(content.text.splitlines(), content.start_line)
    )
    header = (
        f"{content.path} (righe {content.start_line}-{content.end_line} di {content.total_lines})"
    )
    if content.truncated:
        header += " [file molto grande: letta solo la prima parte]"
    if whole:
        header += " [file corto: letto intero, non serve rileggerlo a pezzi]"
    if ctx.overlay and content.path in ctx.overlay:
        header += " [con le modifiche proposte finora, non ancora approvate]"
    return ToolResult(
        f"{fixed}{header}\n{numbered}",
        {"path": content.path, "start": content.start_line, "end": content.end_line,
         "total": content.total_lines},
    )  # fmt: skip


# Nomi che i modelli usano al posto di «query» (visto dal vivo: mistral-small:24b passa «text»
# e ripeteva la chiamata fino al limite di passi).
QUERY_ALIASES = ("query", "text", "pattern", "q", "term", "keyword", "search", "string")


def query_of(args: dict[str, Any]) -> str:
    return next((str(args[k]) for k in QUERY_ALIASES if str(args.get(k) or "").strip()), "")


def missing_query(example: str) -> ToolResult:
    return ToolResult(
        f'manca il parametro «query» con il testo da cercare, es. {{"query": "{example}"}}',
        is_error=True,
    )


async def search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    query = query_of(args)
    if not query:
        return missing_query("checkTariffa")
    regex = _bool(args, "regex")
    glob = args.get("path_glob") or None
    try:
        hits, truncated = await asyncio.to_thread(
            files.search,
            ctx.ws.root_path,
            query,
            regex=regex,
            path_glob=glob,
            overlay=ctx.overlay,
        )
    except re.error as exc:
        return ToolResult(
            f"Regex non valida ({exc}). Usa regex=false per cercare testo letterale.",
            is_error=True,
        )
    display = {"query": query, "count": len(hits), "truncated": truncated}
    if not hits:
        hint = ""
        if glob and await asyncio.to_thread(files.glob_matches, ctx.ws.root_path, glob) == 0:
            hint = (
                f" Attenzione: il filtro path_glob {glob!r} non corrisponde a nessun file. I "
                "percorsi partono dalla root del progetto (senza il nome della sua cartella): "
                "es. 'views/*.php', '*.js', oppure ometti path_glob."
            )
        elif not regex and len(query.split()) > 1:
            hint = (
                " search cerca il testo esatto: prova una sola parola, come compare nel codice "
                "(nomi di funzioni o variabili, spesso in inglese), oppure regex=true con "
                "alternative, es. 'minute|rate|convert'."
            )
        return ToolResult(f"Nessun risultato per {query!r}.{hint}", display)
    lines = [f"{h.path}:{h.line}: {h.text}" for h in hits]
    if truncated:
        lines.append("[… altri risultati: restringi con path_glob o una query più precisa]")
    return ToolResult("\n".join(lines), display)


async def project_summary(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    summary = await asyncio.to_thread(files.project_summary, ctx.ws.root_path)
    data = {k: v for k, v in asdict(summary).items() if v}
    return ToolResult(
        json.dumps(data, ensure_ascii=False, indent=1),
        {"stack": summary.stack, "files": summary.file_count},
    )


# old_text già falliti per conversazione e file: i modelli piccoli ripetono la stessa chiamata
# sbagliata più volte di fila. Tenuti in memoria, con un tetto.
_FAILED: OrderedDict[tuple[str, str, str], None] = OrderedDict()
_FAILED_MAX = 2_000
REPEATED = (
    "Hai già provato questo stesso old_text su questo file e non è stato trovato: ripeterlo "
    "non serve. Rileggi il punto con read_file (start_line/end_line) e cambia old_text. "
)


async def propose_edit_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path, fixed = await _intended(ctx, str(args.get("path") or ""))
    old_text = str(args.get("old_text") or "")
    start = _int(args, "start_line", None)
    lines = (start, _int(args, "end_line", None) or start) if start else None
    attempt = f"{lines}{old_text}"
    key = (str(ctx.conversation_id), path, hashlib.sha256(attempt.encode()).hexdigest())
    try:
        proposal = await propose_edit(
            ctx.session,
            ctx.ws,
            ctx.conversation_id,
            path,
            old_text,
            str(args.get("new_text") or ""),
            str(args.get("explanation") or ""),
            overlay=ctx.overlay,
            lines=lines,
        )
    except ProposalError as exc:
        repeated = key in _FAILED
        _FAILED[key] = None
        _FAILED.move_to_end(key)
        while len(_FAILED) > _FAILED_MAX:
            _FAILED.popitem(last=False)
        if repeated:
            raise ProposalError(REPEATED + str(exc)) from exc
        raise
    before = await asyncio.to_thread(_current, ctx, proposal.path)
    if ctx.overlay is not None:
        ctx.overlay[proposal.path] = proposal.new_content
    return ToolResult(
        f"{fixed}Proposta {proposal.id} creata per {proposal.path}. NON è ancora applicata: "
        "l'utente la vedrà come diff e deciderà se applicarla. Per te il file è già cambiato: "
        f"{_after_edit(before, proposal.new_content)}",
        {"proposal_id": str(proposal.id), "path": proposal.path},
    )


SHOWN_LINES = 40  # righe del file mostrate dopo una proposta o un ritiro


def _after_edit(before: str, after: str) -> str:
    """Il punto appena cambiato, con i numeri di riga nuovi: chi propone vede com'è il file
    adesso, senza rileggerlo né riproporre quello che c'è già."""
    old, new = before.splitlines(), after.splitlines()
    top = 0
    while top < min(len(old), len(new)) and old[top] == new[top]:
        top += 1
    tail = 0
    while tail < min(len(old), len(new)) - top and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    first, last = max(0, top - 2), min(len(new), len(new) - tail + 2)
    shown = [f"{n:>5}  {line}" for n, line in enumerate(new[first:last], first + 1)]
    if len(shown) > SHOWN_LINES:
        half = SHOWN_LINES // 2
        shown = [*shown[:half], f"[… altre {len(shown) - 2 * half} righe]", *shown[-half:]]
    return f"ora le righe {first + 1}-{last} sono\n" + "\n".join(shown)


def _on_disk(ctx: ToolContext, path: str) -> str:
    target = resolve_in_workspace(ctx.ws.root_path, path, must_exist=False)
    return target.read_text("utf-8", "replace") if target.is_file() else ""


def _current(ctx: ToolContext, path: str) -> str:
    pending = (ctx.overlay or {}).get(path)
    return pending if pending is not None else _on_disk(ctx, path)


def _still_pending(ctx: ToolContext, path: str) -> str:
    """Com'è il file dopo un ritiro: quello su disco, o quello con le proposte rimaste."""
    if ctx.overlay is None:
        return ""
    if path not in ctx.overlay:
        return "Il file è tornato com'è su disco: non ha più modifiche in attesa."
    diff = unified_diff(path, _on_disk(ctx, path), ctx.overlay[path]).splitlines()
    if len(diff) > SHOWN_LINES:
        diff = [*diff[:SHOWN_LINES], f"[… altre {len(diff) - SHOWN_LINES} righe]"]
    return (
        "Ce ne sono altre in attesa sullo stesso file: se vanno bene lasciale, altrimenti "
        "richiamami per ritirare anche quelle. Restano queste modifiche:\n" + "\n".join(diff)
    )


async def withdraw_edit_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    path, fixed = await _intended(ctx, str(args.get("path") or ""))
    proposal = await withdraw_last(
        ctx.session, ctx.ws, ctx.conversation_id, path, overlay=ctx.overlay
    )
    left = await asyncio.to_thread(_still_pending, ctx, proposal.path)
    return ToolResult(
        f"{fixed}Ritirata l'ultima modifica proposta per {proposal.path}. {left}".strip(),
        {"proposal_id": str(proposal.id), "path": proposal.path, "withdrawn": True},
    )


async def propose_patch_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    """Non offerto ai modelli: lo chiama il sistema con i diff che un agente CLI (sola lettura)
    scrive nella risposta."""
    proposal = await propose_patch(
        ctx.session, ctx.ws, ctx.conversation_id, str(args.get("path") or ""),
        str(args.get("diff") or ""), str(args.get("explanation") or ""), overlay=ctx.overlay,
    )  # fmt: skip
    if ctx.overlay is not None:
        ctx.overlay[proposal.path] = proposal.new_content
    return ToolResult(
        f"Proposta {proposal.id} creata per {proposal.path} dal diff nella risposta. NON è "
        "ancora applicata: l'utente la vedrà come diff e deciderà se applicarla.",
        {"proposal_id": str(proposal.id), "path": proposal.path, "source": "diff"},
    )


async def create_file_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    asked = str(args.get("path") or "")
    # Qui non si corregge da soli: una cartella nuova dal nome simile può essere voluta. Il
    # parametro new_folder non è nello schema, altrimenti i modelli lo metterebbero sempre.
    if not _bool(args, "new_folder") and (
        right := await asyncio.to_thread(
            files.intended_path, ctx.ws.root_path, asked, ctx.overlay, new=True
        )
    ):
        folder, real = asked.rpartition("/")[0], right.rpartition("/")[0]
        raise ProposalError(
            f"La cartella {folder}/ non esiste: nel progetto c'è {real}/. Il file NON è stato "
            f"creato. Richiama create_file con path {right}. Solo se vuoi davvero una cartella "
            f"nuova {folder}/, aggiungi new_folder: true."
        )
    proposal = await propose_create(
        ctx.session,
        ctx.ws,
        ctx.conversation_id,
        str(args.get("path") or ""),
        str(args.get("content") or ""),
        str(args.get("explanation") or ""),
        overlay=ctx.overlay,
    )
    if ctx.overlay is not None:
        ctx.overlay[proposal.path] = proposal.new_content
    return ToolResult(
        f"Proposta {proposal.id} creata: nuovo file {proposal.path}. NON è ancora creato: "
        "l'utente deciderà se applicarla. Per correggerlo usa propose_edit, oppure di nuovo "
        "create_file con il contenuto intero: sostituisce questa proposta.",
        {"proposal_id": str(proposal.id), "path": proposal.path},
    )


async def semantic_search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from app.indexer.service import get_indexer

    query = query_of(args).strip()
    if not query:
        return missing_query("dove si calcola il prezzo")
    indexer = get_indexer()
    if indexer is None:
        return ToolResult("Indice non disponibile: usa search", is_error=True)
    try:
        hits = await indexer.search(ctx.ws.id, query, 6)
    except Exception as exc:  # noqa: BLE001 — Qdrant o embedding non raggiungibili
        return ToolResult(f"Indice non raggiungibile ({exc}): usa search", is_error=True)
    if not hits:
        return ToolResult(
            "Nessun risultato: il progetto non è ancora indicizzato o la domanda non trova "
            "nulla. Usa search per cercare testo esatto.",
            {"query": query, "count": 0},
        )
    blocks = []
    for h in hits:
        title = f"{h.path}:{h.start_line}-{h.end_line}" + (f" ({h.symbol})" if h.symbol else "")
        blocks.append(f"--- {title}\n{h.text}")
    return ToolResult("\n".join(blocks), {"query": query, "count": len(hits)})


async def recall_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from app.memory.service import get_memory

    query = str(args.get("query") or "").strip()
    memory = get_memory()
    if memory is None or not query:
        return ToolResult("Memoria non disponibile o domanda vuota", is_error=True)
    try:
        found = await memory.recall(query, ctx.ws.id, 8, min_score=0.3)
    except Exception as exc:  # noqa: BLE001
        return ToolResult(f"Memoria non raggiungibile: {exc}", is_error=True)
    if not found:
        return ToolResult("Nessun ricordo su questo.", {"query": query, "count": 0})
    lines = [f"- [{r.fact.kind}] {r.fact.subject + ': ' if r.fact.subject else ''}"
             f"{r.fact.content}" for r in found]  # fmt: skip
    links = await memory.graph_lines([r.fact.id for r in found])
    if links:
        lines.append("Collegamenti: " + "; ".join(f"{g.source} —{g.kind}→ {g.target}"
                                                  for g in links))  # fmt: skip
    return ToolResult("\n".join(lines), {"query": query, "count": len(found)})


async def remember_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from app.memory.extraction import FACT_KINDS
    from app.memory.service import get_memory

    content = str(args.get("content") or "").strip()
    memory = get_memory()
    if memory is None or len(content) < 8:
        return ToolResult("Memoria non disponibile o ricordo troppo corto", is_error=True)
    kind = str(args.get("kind") or "fact")
    fact = await memory.add_fact(
        content, kind=kind if kind in FACT_KINDS else "fact",
        subject=str(args.get("subject") or ""),
        workspace_id=None if kind in ("profile", "preference") else ctx.ws.id,
        conversation_id=ctx.conversation_id, source="agent", confidence=0.8,
    )  # fmt: skip
    if fact is None:
        return ToolResult("Lo sapevo già: ricordo rafforzato.", {"saved": False})
    return ToolResult(f"Ricordato: {fact.content}", {"saved": True, "fact_id": str(fact.id)})


async def git_log_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from app.workspace import git

    path = str(args.get("path") or "") or None
    limit = _int(args, "limit", 15) or 15
    try:
        commits = await asyncio.to_thread(git.log, ctx.ws.root_path, min(limit, 50), path=path)
    except git.GitError as exc:
        return ToolResult(f"git: {exc}", is_error=True)
    if not commits:
        return ToolResult("Nessun commit (o non è un repository git).", {"count": 0})
    lines = [f"{c.short} {c.date[:10]} {c.author}: {c.subject}"
             + (f" [{', '.join(c.files[:6])}{'…' if len(c.files) > 6 else ''}]" if c.files else "")
             for c in commits]  # fmt: skip
    return ToolResult("\n".join(lines), {"count": len(commits), "path": path})


async def git_show_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from app.workspace import git

    ref = str(args.get("commit") or args.get("ref") or "").strip()
    if not ref:
        return ToolResult("Indica il commit (hash) da mostrare", is_error=True)
    try:
        text = await asyncio.to_thread(git.show, ctx.ws.root_path, ref)
    except git.GitError as exc:
        return ToolResult(f"git: {exc}", is_error=True)
    return ToolResult(text, {"commit": ref})


async def search_history_tool(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from app.indexer.service import get_indexer

    query = str(args.get("query") or "").strip()
    indexer = get_indexer()
    if indexer is None or not query:
        return ToolResult("Indice non disponibile o domanda vuota: usa git_log", is_error=True)
    hits = await indexer.search_history(ctx.ws.id, query, 8)
    if not hits:
        return ToolResult("Nessun commit trovato (storia non indicizzata?): usa git_log.",
                          {"count": 0})  # fmt: skip
    lines = [f"{h.hash[:8]} {h.date[:10]} {h.author}: {h.subject}"
             + (f" [{', '.join(h.files[:6])}]" if h.files else "") for h in hits]  # fmt: skip
    return ToolResult("\n".join(lines), {"count": len(hits)})


PATH = {"type": "string", "description": "Percorso relativo alla root del workspace"}

WORKSPACE_TOOLS: list[Tool] = [
    Tool(
        "project_summary",
        "Panoramica del progetto: stack, pacchetti principali, script, linguaggi, cartelle di "
        "primo livello, README e note per agenti. Usalo per primo se non conosci il progetto.",
        obj({}, []),
        project_summary,
    ),
    Tool(
        "list_dir",
        "Elenca file e cartelle (rispetta .gitignore).",
        obj(
            {"path": PATH, "depth": {"type": "integer", "description": "Livelli, 1-4 (default 2)"}},
            [],
        ),  # fmt: skip
        list_dir,
    ),
    Tool(
        "search",
        "Cerca testo in tutti i file del progetto. Restituisce file:riga: testo.",
        obj(
            {
                "query": {"type": "string", "description": "Testo da cercare"},
                "regex": {"type": "boolean", "description": "Interpreta query come regex"},
                "path_glob": {"type": "string", "description": "Filtro file, es. '*.ts'"},
            },
            ["query"],
        ),
        search,
    ),
    Tool(
        "semantic_search",
        "Cerca nel progetto per significato (indice): trova il codice che riguarda un concetto "
        "anche senza conoscerne i nomi (descrivi in parole cosa fa il codice che cerchi). "
        "Restituisce i pezzi con file e righe; poi usa read_file per i dettagli.",
        obj({"query": {"type": "string", "description": "Cosa cerchi, in parole"}}, ["query"]),
        semantic_search,
    ),
    Tool(
        "recall",
        "Richiama dalla memoria a lungo termine ciò che si sa su un argomento: decisioni, "
        "problemi già visti e soluzioni, preferenze dell'utente. Usalo quando l'utente dice "
        "«ricordi…», «come avevamo fatto…» o quando un problema sembra già discusso.",
        obj({"query": {"type": "string", "description": "Argomento o domanda"}}, ["query"]),
        recall_tool,
    ),
    Tool(
        "remember",
        "Salva nella memoria a lungo termine un fatto durevole e utile in futuro (una frase "
        "autosufficiente con progetto, modulo e file): una decisione, la causa di un bug e la "
        "sua soluzione, una preferenza dell'utente.",
        obj(
            {
                "content": {"type": "string", "description": "Il ricordo, in una frase"},
                "kind": {
                    "type": "string",
                    "description": "profile, preference, decision, "
                    "problem, solution, project o fact",
                },
                "subject": {"type": "string", "description": "Progetto o argomento, breve"},
            },
            ["content"],
        ),
        remember_tool,
    ),
    Tool(
        "git_log",
        "Storia git: ultimi commit (hash, data, autore, messaggio, file), anche solo per un file.",
        obj({"path": PATH, "limit": {"type": "integer", "description": "Quanti, max 50"}}, []),
        git_log_tool,
    ),
    Tool(
        "git_show",
        "Mostra un commit: messaggio, file cambiati e diff.",
        obj({"commit": {"type": "string", "description": "Hash del commit"}}, ["commit"]),
        git_show_tool,
    ),
    Tool(
        "search_history",
        "Cerca nella storia git per significato (descrivi in parole il cambiamento che cerchi: "
        "quando è cambiato un comportamento, chi ha introdotto una funzione). Poi usa git_show "
        "per i dettagli.",
        obj({"query": {"type": "string"}}, ["query"]),
        search_history_tool,
    ),
    Tool(
        "read_file",
        "Legge un file di testo con i numeri di riga. Per file lunghi indica start_line/end_line.",
        obj(
            {"path": PATH, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
            ["path"],
        ),  # fmt: skip
        read_file,
    ),
    Tool(
        "propose_patch",
        "Trasforma in proposta il diff unificato di un file (usato dal sistema per i diff "
        "scritti dagli agenti CLI).",
        obj(
            {"path": PATH, "diff": {"type": "string"}, "explanation": {"type": "string"}},
            ["path", "diff"],
        ),  # fmt: skip
        propose_patch_tool,
        writes=True,
    ),
    Tool(
        "withdraw_edit",
        "Ritira l'ultima modifica proposta e non ancora applicata su un file (tua o di un "
        "collega). Usalo quando una proposta è di troppo o sbagliata, invece di proporne "
        "un'altra che la annulla.",
        obj({"path": PATH}, ["path"]),
        withdraw_edit_tool,
        writes=True,
    ),
    Tool(
        "propose_edit",
        "Propone una modifica a un file esistente sostituendo old_text con new_text. old_text "
        "deve essere copiato esattamente dal file (senza numeri di riga) e comparire una sola "
        "volta. Se un blocco lungo non viene trovato, usa start_line ed end_line. La modifica "
        "NON viene applicata: l'utente la approva.",
        obj(
            {
                "path": PATH,
                "old_text": {"type": "string", "description": "Testo esatto da sostituire"},
                "new_text": {"type": "string", "description": "Testo nuovo"},
                "start_line": {
                    "type": "integer",
                    "description": "Solo se old_text non si trova: prima riga da sostituire",
                },
                "end_line": {"type": "integer", "description": "Ultima riga da sostituire"},
                "explanation": {"type": "string", "description": "Perché, in una frase"},
            },
            ["path", "old_text", "new_text"],
        ),
        propose_edit_tool,
        writes=True,
    ),
    Tool(
        "create_file",
        "Propone la creazione di un file nuovo. Non viene creato finché l'utente non approva. "
        "Richiamato su un file nuovo che hai già proposto tu, ne sostituisce il contenuto.",
        obj(
            {
                "path": PATH,
                "content": {"type": "string"},
                "explanation": {"type": "string"},
            },
            ["path", "content"],
        ),
        create_file_tool,
        writes=True,
    ),
]


def registry() -> dict[str, Tool]:
    """Tutti gli strumenti interni per nome (gli offerti si scelgono dalle capacità)."""
    return _all_tools()


def _all_tools() -> dict[str, Tool]:
    from app.tools.extra_tools import RUN_COMMAND, TASK_TOOLS, WEB_TOOLS

    return {tool.name: tool for tool in [*WORKSPACE_TOOLS, RUN_COMMAND, *TASK_TOOLS, *WEB_TOOLS]}


class _Registry(dict[str, Tool]):
    """Tutti gli strumenti per nome (caricati alla prima richiesta: evita import circolari)."""

    def _load(self) -> None:
        if not self:
            self.update(_all_tools())

    def get(self, key: str, default: Tool | None = None) -> Tool | None:  # type: ignore[override]
        self._load()
        return super().get(key, default)

    def __iter__(self):  # noqa: ANN204
        self._load()
        return super().__iter__()


TOOLS_BY_NAME = _Registry()

# Errori previsti: il messaggio torna al modello perché possa correggersi.
EXPECTED_ERRORS = (WorkspacePathError, ProposalError, ValueError, IsADirectoryError, OSError)


async def run_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> ToolResult:
    tool = TOOLS_BY_NAME.get(name)
    if tool is None and "__" in name and isinstance(args, dict):
        from app.mcp_client.tools import run_mcp_tool  # strumenti dei server MCP collegati

        return await run_mcp_tool(ctx, args, name=name)
    if tool is None:
        available = ", ".join(TOOLS_BY_NAME)
        return ToolResult(
            f"Strumento sconosciuto {name!r}. Disponibili: {available}", is_error=True
        )
    if not isinstance(args, dict):
        return ToolResult("Gli argomenti devono essere un oggetto JSON", is_error=True)
    if tool.writes:
        # Visto dal vivo: create_file senza «path» rispondeva «Il file esiste già: .» e il modello
        # cercava un file che non c'entrava, invece di rimandare la chiamata.
        missing = [k for k in tool.parameters.get("required", []) if args.get(k) is None]
        if missing:
            return ToolResult(
                f"La chiamata a {name} è incompleta: manca {', '.join(missing)}. Rimandala intera, "
                f"con {', '.join(tool.parameters['required'])}.",
                is_error=True,
            )
    try:
        return await tool.handler(ctx, args)
    except EXPECTED_ERRORS as exc:
        return ToolResult(str(exc), is_error=True)
