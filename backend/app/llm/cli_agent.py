"""Agenti CLI come provider: Claude Code (`claude -p`) e GitHub Copilot CLI (`copilot -p`).

Sono agenti, non modelli: hanno strumenti propri. Qui li usiamo in sola lettura
(decisione dell'utente): in un workspace possono leggere e cercare nei file, mai scrivere o
eseguire comandi; fuori da un workspace lavorano in una cartella temporanea vuota, senza strumenti.
Usano il login dell'utente sul binario originale (abbonamento Claude o Copilot).
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx

from app.llm.base import (
    ChatEvent,
    ChatMessage,
    ModelInfo,
    ProviderError,
    RemoteModel,
    TextDelta,
    ThinkingDelta,
    Usage,
)

AGENT_KINDS = ("claude_code", "copilot")
DEFAULT_COMMANDS = {"claude_code": "claude", "copilot": "copilot"}
LABELS = {"claude_code": "Claude Code", "copilot": "Copilot CLI"}
AGENT_CAPABILITIES = ["completion", "agent"]
# Quanto far ragionare Claude Code («low», «medium»…), deciso da chi chiama; None = il suo
# predefinito. Il ragionamento si paga come testo scritto.
EFFORT: ContextVar[str | None] = ContextVar("claude_effort", default=None)

# Suggerimenti per il form: si possono aggiungere altri id a mano.
SUGGESTED_MODELS: dict[str, list[tuple[str, str]]] = {
    "claude_code": [
        ("sonnet", "Claude Sonnet (ultima versione)"),
        ("opus", "Claude Opus (ultima versione)"),
        ("haiku", "Claude Haiku (ultima versione)"),
    ],
    "copilot": [
        ("claude-sonnet-4.5", "Claude Sonnet 4.5 via Copilot"),
        ("gpt-5.3-codex", "GPT-5.3 Codex via Copilot"),
        ("claude-haiku-4.5", "Claude Haiku 4.5 via Copilot"),
    ],
}

READ_ONLY_CLAUDE_TOOLS = ["Read", "Grep", "Glob"]
TIMEOUT_S = 600
# Linux limita un singolo argomento a 128 KiB: Copilot riceve il prompt come argomento.
MAX_PROMPT_CHARS = 100_000


# Variabili di una sessione Claude Code/desktop in cui il backend potrebbe essere stato avviato:
# se passano al processo figlio, `claude` prova ad agganciarsi a quella sessione invece di usare
# il login dell'utente (risultato visto: "Credit balance is too low").
_INHERITED_SESSION_PREFIXES = (
    "CLAUDE_CODE_",
    "CLAUDE_AGENT_SDK_",
    "CLAUDE_DESKTOP_",
    "CLAUDE_PREVIEW_",
)
_INHERITED_SESSION_VARS = {
    "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "ANTHROPIC_BASE_URL",
    "USE_LOCAL_OAUTH", "USE_STAGING_OAUTH",
}  # fmt: skip


def clean_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """Ambiente per l'agente: quello del backend senza le variabili di sessione ereditate.
    ANTHROPIC_API_KEY resta: se l'utente l'ha impostata, è una sua scelta di fatturazione."""
    source = dict(os.environ if env is None else env)
    return {
        k: v
        for k, v in source.items()
        if k not in _INHERITED_SESSION_VARS and not k.startswith(_INHERITED_SESSION_PREFIXES)
    }


def _version_key(path: Path) -> tuple[int, ...]:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(path))
    return tuple(int(x) for x in match.groups()) if match else (0,)


def resolve_command(kind: str, command: str | None) -> str:
    """Percorso dell'eseguibile. Per Claude Code, se `claude` non è nel PATH si usa quello
    dell'app desktop, che cambia cartella a ogni aggiornamento (si prende il più recente)."""
    command = (command or DEFAULT_COMMANDS[kind]).strip()
    expanded = Path(command).expanduser()
    if "/" in command:
        if expanded.is_file() and os.access(expanded, os.X_OK):
            return str(expanded)
        raise ProviderError(f"{LABELS[kind]}: comando non trovato o non eseguibile ({command})")
    if found := shutil.which(command):
        return found
    if kind == "claude_code" and command == "claude":
        home = Path.home()
        candidates = [home / ".claude/local/claude", home / ".local/bin/claude"]
        bundled = sorted(
            (home / ".config/Claude/claude-code").glob("*/*/claude"), key=_version_key, reverse=True
        )
        for path in [*candidates, *bundled]:
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    hint = {
        "claude_code": "installa Claude Code o indica il percorso del comando",
        "copilot": "installa la CLI (npm i -g @github/copilot) e accedi con 'copilot'",
    }[kind]
    raise ProviderError(f"{LABELS[kind]} non trovato: {hint}")


def build_prompt(messages: list[ChatMessage]) -> tuple[str, str]:
    """Una CLI riceve un solo prompt: (istruzioni di sistema, conversazione + ultima domanda)."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    turns = [m for m in messages if m.role != "system"]
    last_user = max((i for i, m in enumerate(turns) if m.role == "user"), default=-1)
    lines: list[str] = []
    for i, m in enumerate(turns):
        if i == last_user:
            continue
        if m.role == "user":
            lines.append(f"User: {m.content}")
        elif m.role == "assistant":
            if m.content:
                lines.append(f"Assistant: {m.content}")
            for call in m.tool_calls:
                lines.append(f"[Assistant used tool {call.name} {json.dumps(call.arguments)}]")
        elif m.role == "tool":
            lines.append(f"[Tool {m.tool_name} result]\n{m.content[:3000]}")
    question = turns[last_user].content if last_user >= 0 else ""
    if lines:
        prompt = (
            "Conversation so far:\n\n" + "\n\n".join(lines) + f"\n\nUser's new message:\n{question}"
        )
    else:
        prompt = question
    return system, prompt[-MAX_PROMPT_CHARS:]


def _short(value: Any, limit: int = 120) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _claude_hint(message: str) -> str:
    """Suggerimento per gli errori di accesso più comuni."""
    text = message.lower()
    if "credit balance" in text:
        return (
            " — Claude Code usa una chiave API della Console senza credito. Se nel provider "
            "«Claude Code» è salvata una chiave, toglila (Impostazioni → Provider → «Togli la "
            "chiave salvata»): così usa l'accesso del tuo abbonamento fatto nel terminale. "
            "Altrimenti esegui «claude auth login» e accedi con l'account Claude."
        )
    if "not logged in" in text or "authenticat" in text:
        return " — esegui «claude auth login» in un terminale."
    return ""


def parse_claude_line(raw: dict[str, Any], state: dict[str, Any]) -> list[ChatEvent]:
    """Una riga di `claude -p --output-format stream-json` → eventi."""
    kind = raw.get("type")
    if kind == "stream_event":
        delta = (raw.get("event") or {}).get("delta") or {}
        if delta.get("type") == "text_delta" and delta.get("text"):
            state["streamed"] = True
            return [TextDelta(delta["text"])]
        if delta.get("type") == "thinking_delta" and delta.get("thinking"):
            return [ThinkingDelta(delta["thinking"])]
        return []
    if kind == "assistant":
        # Uso dei suoi strumenti (in sola lettura): si mostra nel ragionamento.
        events: list[ChatEvent] = []
        for block in (raw.get("message") or {}).get("content") or []:
            if block.get("type") == "tool_use":
                events.append(
                    ThinkingDelta(f"\n▸ {block.get('name')} {_short(block.get('input'))}\n")
                )
        return events
    if kind == "result":
        if raw.get("is_error"):
            message = _short(raw.get("result") or raw.get("subtype"), 300)
            raise ProviderError(f"Claude Code: {message}{_claude_hint(message)}")
        events = []
        if not state.get("streamed") and raw.get("result"):
            events.append(TextDelta(str(raw["result"])))
        usage = raw.get("usage") or {}
        events.append(
            Usage(
                tokens_in=usage.get("input_tokens"),
                tokens_out=usage.get("output_tokens"),
                duration_ms=raw.get("duration_ms"),
                # Claude Code dice quanto costerebbe la risposta: è una spesa vera solo con una
                # chiave API a pagamento; con l'abbonamento è una stima non addebitata e non
                # conta nei budget (visto dal vivo: «costo $2,55/$2,00» e revisione saltata).
                cost_usd=raw.get("total_cost_usd") if state.get("billed") else None,
            )
        )
        state["finished"] = True
        return events
    return []


ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"
# Variabili con cui ciascun agente legge una credenziale: con una chiave nel provider si
# impostano quelle giuste e si tolgono le altre, così vince sempre la chiave configurata.
_CREDENTIAL_VARS = {
    "claude_code": ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"),
    "copilot": ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"),
}


def billed_key(kind: str, api_key: str | None) -> bool:
    """La chiave del provider fa pagare a consumo: per Claude Code solo una chiave API
    (sk-ant-api…); senza chiave (accesso fatto nel terminale) o con il token dell'abbonamento
    (sk-ant-oat…) il costo che la CLI riporta è una stima."""
    return (
        kind == "claude_code"
        and bool(api_key)
        and not str(api_key).strip().startswith("sk-ant-oat")
    )


def credential_env(kind: str, api_key: str | None) -> dict[str, str]:
    """Variabile d'ambiente per la chiave configurata nel provider.

    - Claude Code: chiave API Anthropic (sk-ant-api…) oppure token dell'abbonamento creato con
      `claude setup-token` (sk-ant-oat…).
    - Copilot CLI: token GitHub *fine-grained* (github_pat_…) con il permesso "Copilot Requests";
      i token classici (ghp_…) vengono ignorati dalla CLI senza errore, quindi li rifiutiamo qui.
    """
    if not api_key:
        return {}
    key = api_key.strip()
    if kind == "claude_code":
        if key.startswith("sk-ant-oat"):
            return {"CLAUDE_CODE_OAUTH_TOKEN": key}
        return {"ANTHROPIC_API_KEY": key}
    if key.startswith("ghp_"):
        raise ProviderError(
            "Copilot CLI non accetta i token GitHub classici (ghp_…): crea un token fine-grained "
            "(github_pat_…) con il permesso «Copilot Requests»."
        )
    return {"COPILOT_GITHUB_TOKEN": key}


def agent_env(kind: str, api_key: str | None) -> dict[str, str]:
    env = clean_env()
    credentials = credential_env(kind, api_key)
    if credentials:
        for var in _CREDENTIAL_VARS[kind]:
            env.pop(var, None)
        env.update(credentials)
    return env


async def anthropic_models(api_key: str) -> list[tuple[str, str]]:
    """Modelli reali dall'API Anthropic (solo con una chiave API, non con il token
    dell'abbonamento, per il quale non esiste un elenco ufficiale)."""
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                ANTHROPIC_MODELS_URL, headers=headers, params={"limit": 100}
            )
    except httpx.HTTPError as exc:
        raise ProviderError(f"API Anthropic non raggiungibile: {exc}") from exc
    if response.status_code >= 400:
        detail = response.json().get("error", {}).get("message", response.text[:200])
        raise ProviderError(f"Claude Code: chiave non valida ({response.status_code}: {detail})")
    return [(m["id"], m.get("display_name") or m["id"]) for m in response.json().get("data", [])]


_HELP_CHOICES = re.compile(r"--model[^\n]*?(?:\n\s+[^-\n][^\n]*)*?choices:\s*([^)]*)\)", re.S)


def copilot_models_from_help(help_text: str) -> list[str]:
    """La CLI di Copilot elenca i modelli disponibili nell'aiuto di --model (choices: "a", "b")."""
    match = _HELP_CHOICES.search(help_text)
    return re.findall(r'"([^"]+)"', match.group(1)) if match else []


class CliAgentProvider:
    def __init__(
        self,
        kind: str,
        command: str | None,
        name: str | None = None,
        api_key: str | None = None,
    ) -> None:
        if kind not in AGENT_KINDS:
            raise ValueError(f"Agente sconosciuto: {kind}")
        self.kind = kind
        self.command = command
        self.name = name or LABELS[kind]
        self.api_key = api_key

    async def aclose(self) -> None:
        pass

    async def list_models(self) -> list[ModelInfo]:
        return []

    async def _run(self, *args: str) -> tuple[int | None, str]:
        executable = resolve_command(self.kind, self.command)
        proc = await asyncio.create_subprocess_exec(
            executable,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=agent_env(self.kind, self.api_key),
        )
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=20)
        except TimeoutError as exc:
            proc.kill()
            raise ProviderError(f"{self.name}: nessuna risposta a {' '.join(args)}") from exc
        return proc.returncode, (out or err).decode(errors="replace").strip()

    async def version(self) -> str:
        code, text = await self._run("--version")
        if code != 0 or not text:
            raise ProviderError(f"{self.name}: {text or 'comando non funzionante'}"[:300])
        return text.splitlines()[0]

    async def discover(self) -> list[RemoteModel]:
        """Verifica che il comando (e la chiave) funzionino e restituisce i modelli usabili:
        - Claude Code: alias sempre validi (sonnet/opus/haiku) + modelli reali con chiave API;
        - Copilot: i modelli che la CLI installata dichiara in --help, altrimenti quelli noti."""
        version = await self.version()
        credential_env(self.kind, self.api_key)  # valida il formato della chiave
        models: list[tuple[str, str]] = list(SUGGESTED_MODELS[self.kind])
        if (
            self.kind == "claude_code"
            and self.api_key
            and not self.api_key.startswith("sk-ant-oat")
        ):
            models += await anthropic_models(self.api_key)
        if self.kind == "copilot":
            _, help_text = await self._run("--help")
            listed = copilot_models_from_help(help_text)
            if listed:
                models = [(m, f"{m} via Copilot") for m in listed]
        seen: set[str] = set()
        unique = [(i, label) for i, label in models if not (i in seen or seen.add(i))]
        return [
            RemoteModel(
                id, list(AGENT_CAPABILITIES), description=f"{label} · {version}", remote=True
            )
            for id, label in unique
        ]

    def _args(
        self, executable: str, model: str, system: str, prompt: str, in_workspace: bool
    ) -> list[str]:
        if self.kind == "claude_code":
            effort = EFFORT.get()
            return [
                executable, "-p",
                *(["--effort", effort] if effort else []),
                "--output-format", "stream-json", "--verbose", "--include-partial-messages",
                "--no-session-persistence", "--strict-mcp-config",
                "--model", model,
                "--append-system-prompt", system,
                # Sola lettura: niente Edit/Write/Bash. Fuori dal workspace nessuno strumento.
                "--tools", ",".join(READ_ONLY_CLAUDE_TOOLS) if in_workspace else "",
            ]  # fmt: skip
        full_prompt = f"{system}\n\n{prompt}" if system else prompt
        return [
            executable, "-p", full_prompt[-MAX_PROMPT_CHARS:], "-s", "--no-ask-user",
            "--model", model,
            # La modalità non interattiva richiede --allow-all-tools; i deny hanno la precedenza.
            "--allow-all-tools", "--deny-tool", "shell", "--deny-tool", "write",
        ]  # fmt: skip

    async def chat_stream(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        think: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int | None = None,
        workdir: str | None = None,
    ) -> AsyncIterator[ChatEvent]:
        executable = resolve_command(self.kind, self.command)
        system, prompt = build_prompt(messages)
        start = time.perf_counter()
        with contextlib.ExitStack() as stack:
            cwd = workdir or stack.enter_context(
                tempfile.TemporaryDirectory(prefix="aiorch-agent-")
            )
            proc = await asyncio.create_subprocess_exec(
                *self._args(executable, model, system, prompt, in_workspace=workdir is not None),
                cwd=cwd,
                env=agent_env(self.kind, self.api_key),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=8 * 1024 * 1024,
            )
            try:
                assert proc.stdin and proc.stdout and proc.stderr
                if self.kind == "claude_code":
                    proc.stdin.write(prompt.encode())
                await proc.stdin.drain()
                proc.stdin.close()
                state: dict[str, Any] = {"billed": billed_key(self.kind, self.api_key)}
                async with asyncio.timeout(TIMEOUT_S):
                    if self.kind == "claude_code":
                        async for line in proc.stdout:
                            text = line.decode(errors="replace").strip()
                            if not text:
                                continue
                            try:
                                raw = json.loads(text)
                            except json.JSONDecodeError:
                                continue
                            for event in parse_claude_line(raw, state):
                                yield event
                    else:
                        while chunk := await proc.stdout.read(512):
                            yield TextDelta(chunk.decode(errors="replace"))
                    stderr = (await proc.stderr.read()).decode(errors="replace").strip()
                    code = await proc.wait()
                if code != 0 and not state.get("finished"):
                    raise ProviderError(f"{self.name} (uscita {code}): {stderr[-400:] or 'errore'}")
                if self.kind == "copilot":
                    yield Usage(None, None, int((time.perf_counter() - start) * 1000))
            except TimeoutError as exc:
                raise ProviderError(f"{self.name}: nessuna risposta entro {TIMEOUT_S}s") from exc
            finally:
                if proc.returncode is None:
                    # Stop dall'interfaccia o errore: il processo non deve restare vivo.
                    proc.kill()
                    await proc.wait()
