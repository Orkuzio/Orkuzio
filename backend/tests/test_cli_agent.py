import json
import stat
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import ChatMessage, ProviderError, TextDelta, ThinkingDelta, ToolCall, Usage
from app.llm.cli_agent import (
    CliAgentProvider,
    build_prompt,
    clean_env,
    parse_claude_line,
    resolve_command,
)
from tests.conftest import parse_sse


def write_script(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def test_build_prompt_flattens_the_conversation() -> None:
    call = ToolCall("c1", "search", {"query": "total"})
    system, prompt = build_prompt([
        ChatMessage("system", "Regole"),
        ChatMessage("user", "Dov'è il totale?"),
        ChatMessage("assistant", "", tool_calls=(call,)),
        ChatMessage("tool", "src/a.ts:3: total", tool_name="search"),
        ChatMessage("assistant", "In src/a.ts."),
        ChatMessage("user", "E il test?"),
    ])  # fmt: skip
    assert system == "Regole"
    assert prompt.startswith("Conversation so far:\n\nUser: Dov'è il totale?")
    assert '[Assistant used tool search {"query": "total"}]' in prompt
    assert "[Tool search result]\nsrc/a.ts:3: total" in prompt
    assert prompt.endswith("User's new message:\nE il test?")
    assert build_prompt([ChatMessage("user", "ciao")]) == ("", "ciao")


def test_parse_claude_stream_json() -> None:
    state: dict = {}
    delta = {"type": "stream_event", "event": {"type": "content_block_delta",
             "delta": {"type": "text_delta", "text": "Ciao"}}}  # fmt: skip
    thinking = {"type": "stream_event", "event": {"type": "content_block_delta",
                "delta": {"type": "thinking_delta", "thinking": "uhm"}}}  # fmt: skip
    tool = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "src/a.ts"}}]}}  # fmt: skip
    result = {"type": "result", "is_error": False, "result": "Ciao", "duration_ms": 900,
              "usage": {"input_tokens": 10, "output_tokens": 3}}  # fmt: skip
    assert parse_claude_line(thinking, state) == [ThinkingDelta("uhm")]
    assert parse_claude_line(delta, state) == [TextDelta("Ciao")]
    assert parse_claude_line(tool, state) == [ThinkingDelta('\n▸ Read {"file_path": "src/a.ts"}\n')]
    # Il testo era già arrivato a pezzi: il risultato non lo ripete.
    assert parse_claude_line(result, state) == [Usage(10, 3, 900)]
    # Senza messaggi parziali si usa il testo del risultato.
    assert parse_claude_line(result, {})[0] == TextDelta("Ciao")
    with pytest.raises(ProviderError, match="Claude Code: Not logged in"):
        parse_claude_line({"type": "result", "is_error": True, "result": "Not logged in"}, {})
    with pytest.raises(ProviderError, match="«claude auth login»"):
        parse_claude_line({"type": "result", "is_error": True, "result": "Not logged in"}, {})
    with pytest.raises(ProviderError, match="chiave API della Console senza credito"):
        parse_claude_line(
            {"type": "result", "is_error": True, "result": "Credit balance is too low"}, {}
        )


def test_resolve_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    with pytest.raises(ProviderError, match="npm i -g @github/copilot"):
        resolve_command("copilot", None)
    # Claude Code dell'app desktop: vince la versione più recente.
    for version in ("2.1.9", "2.1.321", "2.1.40"):
        folder = tmp_path / ".config/Claude/claude-code" / version / "abc"
        folder.mkdir(parents=True)
        write_script(folder / "claude", "echo")
    assert "/2.1.321/" in resolve_command("claude_code", None)
    explicit = write_script(tmp_path / "my-claude", "echo")
    assert resolve_command("claude_code", str(explicit)) == str(explicit)
    with pytest.raises(ProviderError, match="non trovato o non eseguibile"):
        resolve_command("claude_code", str(tmp_path / "nope"))


# Finto `claude`: salva argomenti, cartella e stdin, poi risponde come `-p --output-format stream-json`.
FAKE_CLAUDE = """
python3 -c 'import json, os, sys; json.dump({"argv": sys.argv[2:], "cwd": os.getcwd(), "stdin": sys.stdin.read()}, open(sys.argv[1], "w"))' "$(dirname "$0")/args.json" "$@"
for line in \
  '{"type":"system","subtype":"init"}' \
  '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Letto "}}}' \
  '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"il file."}}}' \
  '{"type":"result","is_error":false,"result":"Letto il file.","duration_ms":12,"usage":{"input_tokens":5,"output_tokens":4}}'
do echo "$line"; done
"""


async def _collect(provider: CliAgentProvider, **kwargs: object) -> list:
    messages = [ChatMessage("system", "Sistema"), ChatMessage("user", "Leggi a.ts")]
    return [e async for e in provider.chat_stream("sonnet", messages, **kwargs)]  # type: ignore[arg-type]


async def test_claude_code_runs_read_only_in_the_workspace(tmp_path: Path) -> None:
    script = write_script(tmp_path / "claude", FAKE_CLAUDE)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    events = await _collect(CliAgentProvider("claude_code", str(script)), workdir=str(workspace))
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Letto ", "il file."]
    assert events[-1] == Usage(5, 4, 12)
    seen = json.loads((tmp_path / "args.json").read_text())
    argv = seen["argv"]
    assert seen["cwd"] == str(workspace) and seen["stdin"] == "Leggi a.ts"
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--append-system-prompt") + 1] == "Sistema"


async def test_claude_code_without_workspace_has_no_tools(tmp_path: Path) -> None:
    script = write_script(tmp_path / "claude", FAKE_CLAUDE)
    await _collect(CliAgentProvider("claude_code", str(script)))
    seen = json.loads((tmp_path / "args.json").read_text())
    assert seen["argv"][seen["argv"].index("--tools") + 1] == ""
    assert "aiorch-agent-" in seen["cwd"]  # cartella temporanea vuota


async def test_copilot_denies_shell_and_write(tmp_path: Path) -> None:
    script = write_script(
        tmp_path / "copilot",
        'printf "%s\\n" "$@" > "$(dirname "$0")/args.txt"; printf "Risposta "; printf "da Copilot"',
    )
    events = await _collect(CliAgentProvider("copilot", str(script)), workdir=str(tmp_path))
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "Risposta da Copilot"
    argv = (tmp_path / "args.txt").read_text().splitlines()
    assert argv[0] == "-p" and argv[1].startswith("Sistema")
    assert "--deny-tool" in argv and "shell" in argv and "write" in argv
    assert argv[argv.index("--model") + 1] == "sonnet"


async def test_failure_and_version(tmp_path: Path) -> None:
    broken = write_script(tmp_path / "claude", 'echo "boom" >&2; exit 3')
    with pytest.raises(ProviderError, match=r"uscita 3\): boom"):
        await _collect(CliAgentProvider("claude_code", str(broken)))
    versioned = write_script(tmp_path / "copilot", 'echo "1.2.3"')
    models = await CliAgentProvider("copilot", str(versioned)).discover()
    assert models[0].capabilities == ["completion", "agent"] and models[0].remote
    assert "1.2.3" in (models[0].description or "")


async def test_agent_provider_in_a_workspace(
    client: httpx.AsyncClient, tmp_path: Path, settings: Settings
) -> None:
    script = write_script(tmp_path / "claude", FAKE_CLAUDE)
    created = await client.post("/providers", json={
        "name": "Claude Code", "slug": "claude-code", "kind": "claude_code",
        "base_url": str(script), "remote": False,
        "models": [{"id": "sonnet", "capabilities": ["completion", "agent"]}],
    })  # fmt: skip
    assert created.status_code == 201, created.text
    assert created.json()["remote"] is True  # gli agenti CLI sono sempre remoti

    root = tmp_path / "proj"
    root.mkdir()
    settings.workspace_roots = [str(tmp_path)]
    local = await client.post("/workspaces", json={"name": "L", "root_path": str(root)})
    blocked = await client.post(
        "/chat", json={"workspace_id": local.json()["id"], "model": "@claude-code/sonnet",
                       "content": "ciao"})  # fmt: skip
    assert blocked.status_code == 422 and "solo locale" in blocked.json()["detail"]

    ws = await client.post("/workspaces", json={"name": "C", "root_path": str(root),
                                                "privacy_policy": "cloud_allowed"})  # fmt: skip
    response = await client.post(
        "/chat", json={"workspace_id": ws.json()["id"], "model": "@claude-code/sonnet",
                       "content": "Leggi a.ts"})  # fmt: skip
    events = parse_sse(response.text)
    assert events[-1][0] == "done"
    assert "".join(d["text"] for n, d in events if n == "token") == "Letto il file."
    seen = json.loads((tmp_path / "args.json").read_text())
    assert seen["cwd"] == str(root)
    system = seen["argv"][seen["argv"].index("--append-system-prompt") + 1]
    assert "non modificarli" in system and "propose_edit" not in system


async def test_http_providers_still_need_a_url(client: httpx.AsyncClient) -> None:
    bad = await client.post(
        "/providers", json={"name": "X", "kind": "openai", "base_url": "claude"}
    )
    assert bad.status_code == 422


def test_clean_env_drops_inherited_claude_session() -> None:
    env = {
        "PATH": "/usr/bin", "HOME": "/home/x", "ANTHROPIC_API_KEY": "sk-user",
        "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_ENTRYPOINT": "desktop",
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:9999", "CLAUDE_AGENT_SDK_VERSION": "1",
    }  # fmt: skip
    assert clean_env(env) == {"PATH": "/usr/bin", "HOME": "/home/x", "ANTHROPIC_API_KEY": "sk-user"}


async def test_agent_process_gets_the_clean_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sessione-di-qualcun-altro")
    script = write_script(tmp_path / "copilot", 'printf "%s" "${CLAUDE_CODE_SESSION_ID:-assente}"')
    events = await _collect(CliAgentProvider("copilot", str(script)))
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "assente"


def test_credential_env_by_key_type() -> None:
    from app.llm.cli_agent import credential_env

    assert credential_env("claude_code", None) == {}
    assert credential_env("claude_code", "sk-ant-api03-x") == {
        "ANTHROPIC_API_KEY": "sk-ant-api03-x"
    }
    assert credential_env("claude_code", " sk-ant-oat01-y ") == {
        "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-y"
    }
    assert credential_env("copilot", "github_pat_z") == {"COPILOT_GITHUB_TOKEN": "github_pat_z"}
    with pytest.raises(ProviderError, match="fine-grained"):
        credential_env("copilot", "ghp_classico")


async def test_configured_key_wins_over_other_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.llm.cli_agent import agent_env

    # Credenziali già presenti nell'ambiente (es. il login di un altro account) non passano.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api-di-altri")
    monkeypatch.setenv("GH_TOKEN", "token-di-altri")
    env = agent_env("claude_code", "sk-ant-oat01-abbonamento")
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-abbonamento"
    assert "ANTHROPIC_API_KEY" not in env

    script = write_script(
        tmp_path / "copilot", 'printf "%s|%s" "${COPILOT_GITHUB_TOKEN:-}" "${GH_TOKEN:-}"'
    )
    events = await _collect(CliAgentProvider("copilot", str(script), api_key="github_pat_mio"))
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "github_pat_mio|"
    # Senza chiave nel provider resta il login esistente.
    events = await _collect(CliAgentProvider("copilot", str(script)))
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "|token-di-altri"


async def test_claude_discovery_with_api_key_lists_real_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.llm import cli_agent

    calls: list[str] = []

    async def fake_models(key: str) -> list[tuple[str, str]]:
        calls.append(key)
        return [("claude-sonnet-4-5", "Claude Sonnet 4.5"), ("haiku", "dup")]

    monkeypatch.setattr(cli_agent, "anthropic_models", fake_models)
    script = write_script(tmp_path / "claude", 'echo "2.1.330 (Claude Code)"')
    with_key = await CliAgentProvider(
        "claude_code", str(script), api_key="sk-ant-api03-k"
    ).discover()
    assert [m.id for m in with_key] == ["sonnet", "opus", "haiku", "claude-sonnet-4-5"]
    assert calls == ["sk-ant-api03-k"]
    # Con il token dell'abbonamento non esiste un elenco ufficiale: solo gli alias.
    token = await CliAgentProvider("claude_code", str(script), api_key="sk-ant-oat01-t").discover()
    assert [m.id for m in token] == ["sonnet", "opus", "haiku"] and calls == ["sk-ant-api03-k"]


def test_copilot_models_from_help() -> None:
    from app.llm.cli_agent import copilot_models_from_help

    help_text = (
        "Options:\n"
        '  --model <model>   Set the AI model to use (choices: "claude-sonnet-4.5",\n'
        '                    "gpt-5.3-codex", "gemini-3-pro")\n'
        "  -p, --prompt <text>  Run a prompt\n"
    )
    assert copilot_models_from_help(help_text) == [
        "claude-sonnet-4.5",
        "gpt-5.3-codex",
        "gemini-3-pro",
    ]
    assert copilot_models_from_help("no models here") == []


async def test_copilot_discovery_uses_installed_cli_models(tmp_path: Path) -> None:
    script = write_script(
        tmp_path / "copilot",
        'if [ "$1" = "--version" ]; then echo "0.0.400"; else '
        'printf "  --model <model>  Model (choices: \\"gpt-5.3-codex\\", \\"claude-opus-4.6\\")\\n"; fi',
    )
    models = await CliAgentProvider("copilot", str(script)).discover()
    assert [m.id for m in models] == ["gpt-5.3-codex", "claude-opus-4.6"]
