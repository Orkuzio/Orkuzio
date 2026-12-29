"""Strumenti della fase 5: comandi (con approvazione), attività aperte e ricerca sul web."""

import asyncio
import ipaddress
import re
import socket
import uuid
from datetime import date
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting, CommandRun, Task, utcnow
from app.security.secrets import decrypt
from app.services import task_order
from app.tools import command_names, commands
from app.tools.base import Tool, ToolContext, ToolResult, obj

# --- comandi ---------------------------------------------------------------------------------


MAX_RENAMED = 6  # nomi corretti in un comando: oltre, si lascia al modello


async def _in_sandbox(
    ctx: ToolContext, command: str, *, shell: bool, may_rename: bool
) -> tuple[str, Any, str]:
    """(comando eseguito, esito, avviso per il modello). Se il comando non trova un file o un
    modulo perché il nome è scritto male, con `may_rename` si corregge e si rilancia; un comando
    approvato dall'utente resta com'era e il modello riceve solo il nome giusto."""
    from app.sandbox import runner

    asked, renamed, spent, installed = command, {}, 0, False
    while True:
        argv = commands.shell_argv(command) if shell else commands.parse_command(command)
        result = await runner.run(str(ctx.ws.id), ctx.ws.root_path, argv, ctx.overlay)
        spent, installed = spent + result.duration_ms, installed or result.installed
        wrong = await asyncio.to_thread(
            command_names.misnamed, result.output, ctx.ws.root_path, ctx.overlay
        )
        renamed |= wrong
        fixed = command_names.rename(command, wrong)
        if (
            fixed == command
            or not may_rename
            or result.exit_code is None
            or len(renamed) > MAX_RENAMED
        ):
            break
        command = fixed
    result.duration_ms, result.installed = spent, installed
    warning = ""
    if renamed:
        names = ", ".join(f"{right} e non {wrong}" for wrong, right in renamed.items())
        done = "Ho corretto il comando così:" if command != asked else "Correggilo dov'è scritto."
        warning = f"ATTENZIONE: nel progetto si scrive {names}. {done}\n"
    return command, result, warning


async def run_command(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    workspace = ctx.ws
    command = str(args.get("command") or "").strip()
    settings = await commands.load_command_settings(ctx.session)
    in_sandbox = settings.sandbox and await asyncio.to_thread(commands.sandbox_ready)
    command = commands.from_root(command, workspace.root_path, bool(in_sandbox))
    shell = settings.sandbox_shell and in_sandbox and commands.needs_shell(command)
    if not shell and commands.uses_shell(command):
        return ToolResult(
            commands.NO_SHELL, {"command": command, "status": "refused"}, is_error=True
        )
    if shell:
        # La lista ammette un comando, non quello che una shell gli mette attorno.
        argv, entry = commands.shell_argv(command), None
    else:
        argv = commands.parse_command(command)
        entry = commands.allowed(argv, settings.allowlist)
    if entry is None and not in_sandbox:
        return ToolResult(
            f"Comando non ammesso: {command!r}. Sono ammessi solo quelli che iniziano come: "
            + ", ".join(settings.allowlist[:30])
            + ". Chiedi all'utente di aggiungerlo nelle impostazioni se serve.",
            {"command": command, "status": "refused"},
            is_error=True,
        )
    run = CommandRun(
        workspace_id=workspace.id,
        conversation_id=ctx.conversation_id,
        command=command,
        reason=str(args.get("reason") or "")[:500],
    )
    ctx.session.add(run)
    await ctx.session.commit()
    # Nella sandbox (copia isolata, senza rete) partono da soli i comandi ammessi e, con
    # «sandbox_all», anche gli altri; fuori dalla sandbox aspettano l'utente (salvo «approva da
    # sé» per quelli ammessi).
    auto = (in_sandbox and (entry is not None or settings.sandbox_all)) or (
        settings.auto_approve and entry is not None
    )
    if ctx.unattended and (ctx.force_approval or not auto):
        await commands.mark(ctx.session, run, status="rejected")
        return ToolResult(
            "Questo comando va confermato dall'utente e in una routine non c'è nessuno: non "
            "eseguito."
            + (
                " (Nella conversazione è entrato un contenuto esterno.)"
                if ctx.force_approval
                else ""
            ),
            {"command": command, "status": "rejected", "command_id": str(run.id)},
            is_error=True,
        )
    if auto and not ctx.force_approval:
        approved = True
        await commands.mark(ctx.session, run, status="approved")
    else:
        future = commands.broker.wait_for(run.id)
        if ctx.emit is not None:
            await ctx.emit(
                "command_request",
                {
                    "id": str(run.id),
                    "command": command,
                    "reason": run.reason,
                    "cwd": workspace.root_path,
                    "allowed_by": entry,
                    "sandbox": in_sandbox,
                },
            )
        try:
            approved = await asyncio.wait_for(future, commands.APPROVAL_TIMEOUT_S)
        except TimeoutError:
            commands.broker.forget(run.id)
            await commands.mark(ctx.session, run, status="timeout")
            return ToolResult(
                "Nessuna risposta dall'utente: comando non eseguito.",
                {"command": command, "status": "timeout", "command_id": str(run.id)},
                is_error=True,
            )
        await commands.mark(ctx.session, run, status="approved" if approved else "rejected")
    if not approved:
        return ToolResult(
            "L'utente non ha approvato il comando: non è stato eseguito. Prosegui senza o "
            "chiedi come preferisce procedere.",
            {"command": command, "status": "rejected", "command_id": str(run.id)},
            is_error=True,
        )
    if ctx.emit is not None:
        await ctx.emit(
            "command_started", {"id": str(run.id), "command": command, "sandbox": in_sandbox}
        )
    note = warning = ""
    if in_sandbox:
        command, result, warning = await _in_sandbox(
            ctx, command, shell=shell, may_rename=auto and not ctx.force_approval
        )
        run.command = command
        code, output, duration = result.exit_code, result.output, result.duration_ms
        note = " · sandbox: copia del workspace con le modifiche proposte, senza rete"
        if shell:
            note += "; i file scritti da qui non restano"
        if result.installed:
            note += " · dipendenze appena installate"
    else:
        code, output, duration = await commands.execute(argv, workspace.root_path)
    status = "done" if code == 0 else "failed"
    await commands.mark(
        ctx.session, run, status=status, exit_code=code, output=output, duration_ms=duration
    )
    head = "tempo scaduto" if code is None else f"uscita {code}"
    return ToolResult(
        f"{warning}$ {command}\n[{head}, {duration / 1000:.1f} s{note}]\n{output}",
        {
            "command": command,
            "status": status,
            "exit_code": code,
            "command_id": str(run.id),
            "duration_ms": duration,
            "sandbox": in_sandbox,
        },
    )


SHELL_NOTE = (
    "C'è una shell (bash): pipe, redirezioni, `&&` e heredoc funzionano. I file che scrivi così "
    "stanno nella copia e spariscono al comando dopo: il progetto si cambia solo con propose_edit "
    "e create_file."
)
NO_SHELL_NOTE = "Niente shell: niente pipe, redirezioni o `&&`."


async def with_shell_note(session: AsyncSession, schemas: list[dict[str, Any]]) -> None:
    """Dice al modello che la shell c'è, dove l'utente l'ha abilitata."""
    found = [s["function"] for s in schemas if s["function"]["name"] == "run_command"]
    if not found:
        return
    settings = await commands.load_command_settings(session)
    if settings.sandbox_shell and settings.sandbox and await asyncio.to_thread(
        commands.sandbox_ready
    ):  # fmt: skip
        for function in found:
            function["description"] = function["description"].replace(NO_SHELL_NOTE, SHELL_NOTE)


RUN_COMMAND = Tool(
    "run_command",
    "Esegue un comando dalla root del progetto, senza bisogno di `cd` (es. i test: `npm test`, "
    "`pytest`, `uv run pytest`; "
    "oppure `git diff`). Con la sandbox gira su una copia del progetto con le modifiche già "
    "proposte applicate e senza rete: usalo per verificare un fix prima di consegnarlo. I "
    f"comandi fuori dalla lista ammessa aspettano l'approvazione dell'utente. {NO_SHELL_NOTE} "
    "Restituisce exit code e output.",
    obj(
        {
            "command": {"type": "string", "description": "Il comando, es. 'npm test -- budget'"},
            "reason": {
                "type": "string",
                "description": "Perché serve, in una frase (lo vede l'utente)",
            },
        },
        ["command"],
    ),
    run_command,
    writes=True,
)

# --- attività ------------------------------------------------------------------------------


def _scope(ctx: ToolContext) -> Any:
    if ctx.workspace is None:
        return Task.workspace_id.is_(None)
    return or_(Task.workspace_id == ctx.workspace.id, Task.workspace_id.is_(None))


async def add_task(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    title = str(args.get("title") or "").strip()
    if len(title) < 3:
        return ToolResult("Titolo troppo corto", is_error=True)
    priority = str(args.get("priority") or "normal").strip().lower()
    if priority not in task_order.PRIORITIES:
        return ToolResult(
            f"Priorità non valida: {priority!r} (critical, high, normal, low)", is_error=True
        )
    try:
        due_on = date.fromisoformat(str(args["due_on"])) if args.get("due_on") else None
    except ValueError:
        return ToolResult("Scadenza non valida: usa il formato AAAA-MM-GG", is_error=True)
    task = Task(
        priority=priority,
        due_on=due_on,
        workspace_id=ctx.workspace.id if ctx.workspace else None,
        conversation_id=ctx.conversation_id,
        title=title[:300],
        detail=str(args.get("detail") or "")[:2000],
        source="agent",
    )
    ctx.session.add(task)
    await ctx.session.commit()
    return ToolResult(f"Attività aggiunta ({task.id}): {task.title}", {"task_id": str(task.id)})


async def list_tasks(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    status = str(args.get("status") or "open")
    found = await ctx.session.scalars(select(Task).where(_scope(ctx), Task.status == status))
    rows = task_order.in_order(list(found))[:50]
    if not rows:
        return ToolResult(f"Nessuna attività {status}.", {"count": 0})
    lines = [
        f"- {t.id}: {task_order.tag(t)}{t.title}" + (f" — {t.detail[:200]}" if t.detail else "")
        for t in rows
    ]
    return ToolResult("\n".join(lines), {"count": len(rows)})


async def complete_task(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    ref = str(args.get("task_id") or args.get("id") or "").strip()
    task = None
    try:
        task = await ctx.session.get(Task, uuid.UUID(ref))
    except ValueError:
        task = await ctx.session.scalar(
            select(Task).where(_scope(ctx), Task.status == "open", Task.title.ilike(f"%{ref}%"))
        )
    if task is None or task.status != "open":
        return ToolResult(f"Attività aperta non trovata: {ref!r}. Usa list_tasks.", is_error=True)
    task.status, task.done_at = "done", utcnow()
    await ctx.session.commit()
    return ToolResult(f"Fatto: {task.title}", {"task_id": str(task.id)})


TASK_TOOLS = [
    Tool(
        "add_task",
        "Aggiunge un'attività da fare (resta aperta anche nelle prossime "
        "conversazioni del workspace): un passo che rimane da fare, un bug da sistemare dopo.",
        obj(
            {
                "title": {"type": "string"},
                "detail": {"type": "string"},
                "priority": {
                    "type": "string",
                    "description": "critical, high, normal (predefinita) o low",
                },
                "due_on": {"type": "string", "description": "scadenza AAAA-MM-GG, se c'è"},
            },
            ["title"],
        ),
        add_task,
    ),
    Tool(
        "list_tasks",
        "Elenca le attività (aperte di default), nell'ordine in cui farle.",
        obj({"status": {"type": "string", "description": "open, done o cancelled"}}, []),
        list_tasks,
    ),
    Tool(
        "complete_task",
        "Segna un'attività come fatta (per id o per parte del titolo).",
        obj({"task_id": {"type": "string"}}, ["task_id"]),
        complete_task,
    ),
]

# --- web -------------------------------------------------------------------------------------

WEB_KEY = "web_search"
FETCH_CHARS = 12_000
USER_AGENT = "Mozilla/5.0 (compatible; ORKUZIO/0.1; personal research assistant)"


async def web_settings(session: Any) -> dict[str, Any]:
    setting = await session.get(AppSetting, WEB_KEY)
    value = dict(setting.value) if setting and isinstance(setting.value, dict) else {}
    value.setdefault("provider", "none")
    return value


async def search_web(settings: dict[str, Any], query: str, k: int = 6) -> list[dict[str, str]]:
    """Risultati [{title, url, snippet}] dal servizio configurato."""
    provider = settings.get("provider")
    key = decrypt(settings["api_key_encrypted"]) if settings.get("api_key_encrypted") else ""
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as http:
        if provider == "searxng":
            r = await http.get(
                f"{str(settings.get('url', '')).rstrip('/')}/search",
                params={"q": query, "format": "json"},
            )
            r.raise_for_status()
            items = r.json().get("results", [])
            return [
                {
                    "title": i.get("title", ""),
                    "url": i.get("url", ""),
                    "snippet": i.get("content", ""),
                }
                for i in items[:k]
            ]
        if provider == "brave":
            r = await http.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": k},
                headers={"X-Subscription-Token": key, "Accept": "application/json"},
            )
            r.raise_for_status()
            items = (r.json().get("web") or {}).get("results", [])
            return [
                {
                    "title": i.get("title", ""),
                    "url": i.get("url", ""),
                    "snippet": i.get("description", ""),
                }
                for i in items[:k]
            ]
        if provider == "tavily":
            r = await http.post(
                "https://api.tavily.com/search",
                json={"query": query, "max_results": k},
                headers={"Authorization": f"Bearer {key}"},
            )
            r.raise_for_status()
            items = r.json().get("results", [])
            return [
                {
                    "title": i.get("title", ""),
                    "url": i.get("url", ""),
                    "snippet": i.get("content", ""),
                }
                for i in items[:k]
            ]
    raise ValueError("Ricerca web non configurata: impostala in Impostazioni → Ricerca web")


async def web_search(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    from app.tools.workspace_tools import missing_query, query_of

    query = query_of(args).strip()
    if not query:
        return missing_query("prezzi parcheggio aeroporto")
    try:
        results = await search_web(await web_settings(ctx.session), query)
    except httpx.HTTPError as exc:
        return ToolResult(f"Ricerca non riuscita: {exc}", is_error=True)
    if not results:
        return ToolResult("Nessun risultato.", {"query": query, "count": 0})
    lines = [
        f"{i}. {r['title']}\n   {r['url']}\n   {r['snippet'][:300]}"
        for i, r in enumerate(results, 1)
    ]
    return ToolResult(
        "\n".join(lines),
        {"query": query, "count": len(results), "urls": [r["url"] for r in results]},
    )


class _Text(HTMLParser):
    """Testo leggibile di una pagina: senza script, stili e navigazione."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "form"}
    BLOCK = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "pre", "section", "article"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.skipping = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skipping += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self.skipping:
            self.parts.append(data)

    def text(self) -> str:
        joined = re.sub(r"[ \t]+", " ", "".join(self.parts))
        return re.sub(r"\n\s*\n+", "\n\n", joined).strip()


def public_host(url: str) -> bool:
    """Solo indirizzi pubblici: niente localhost, rete di casa o metadati del cloud (SSRF)."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443)
    except OSError:
        return False
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            return False
    return True


async def fetch_url(ctx: ToolContext, args: dict[str, Any]) -> ToolResult:
    url = str(args.get("url") or "").strip()
    if not await asyncio.to_thread(public_host, url):
        return ToolResult("Indirizzo non ammesso: solo pagine pubbliche http(s).", is_error=True)
    try:
        async with httpx.AsyncClient(
            timeout=20, follow_redirects=False, headers={"User-Agent": USER_AGENT}
        ) as http:
            response = await http.get(url)
            hops = 0
            while response.is_redirect and hops < 5:
                target = str(response.next_request.url) if response.next_request else ""
                if not await asyncio.to_thread(public_host, target):
                    return ToolResult(
                        "Il reindirizzamento porta a un indirizzo non ammesso.", is_error=True
                    )
                response = await http.get(target)
                hops += 1
    except httpx.HTTPError as exc:
        return ToolResult(f"Pagina non raggiungibile: {exc}", is_error=True)
    if response.status_code >= 400:
        return ToolResult(f"La pagina risponde {response.status_code}", is_error=True)
    kind = response.headers.get("content-type", "")
    if "html" in kind:
        parser = _Text()
        parser.feed(response.text[:2_000_000])
        title, text = parser.title.strip(), parser.text()
    elif kind.startswith("text/") or "json" in kind:
        title, text = "", response.text
    else:
        return ToolResult(f"Contenuto non testuale ({kind})", is_error=True)
    if len(text) > FETCH_CHARS:
        text = text[:FETCH_CHARS] + "\n[… pagina tagliata]"
    return ToolResult(f"{title}\n{url}\n\n{text}".strip(), {"url": url, "title": title})


WEB_TOOLS = [
    Tool(
        "web_search",
        "Cerca sul web (fonti aggiornate, documentazione, versioni). "
        "Restituisce titoli, indirizzi ed estratti; poi leggi le pagine con fetch_url.",
        obj({"query": {"type": "string"}}, ["query"]),
        web_search,
    ),
    Tool(
        "fetch_url",
        "Legge il testo di una pagina web pubblica (http/https).",
        obj({"url": {"type": "string"}}, ["url"]),
        fetch_url,
    ),
]
