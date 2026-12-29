"""Modelli consigliati: installarli dall'app, provarli con il benchmark delle modifiche e
proporre dove metterli nella scala Auto (mai senza l'OK dell'utente).

- Il catalogo viene dalla libreria pubblica di Ollama (`llm.library`), filtrato per la GPU.
- L'installazione è `POST /api/pull` del server Ollama configurato, con l'avanzamento.
- Dopo l'installazione il modello entra nei modelli del provider e parte il benchmark delle
  modifiche (scripts/bench_edits): qualche minuto di GPU, nessun modello cloud.
"""

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import load_ladder
from app.db.models import AppSetting, Provider
from app.llm.registry import discover

log = logging.getLogger(__name__)

RESULTS_KEY = "edit_bench_results"
PULL_TIMEOUT = httpx.Timeout(10.0, read=600.0)
# Benchmark in corso (modello → stato), per l'interfaccia.
_running: dict[str, str] = {}


async def local_ollama(session: AsyncSession) -> Provider | None:
    """Il provider Ollama locale attivo (quello in cui si installano i modelli)."""
    return await session.scalar(
        select(Provider).where(
            Provider.kind == "ollama", Provider.enabled.is_(True), Provider.remote.is_(False)
        )
    )


async def installed_models(provider: Provider) -> set[str]:
    """Modelli presenti sul server Ollama (nomi come `qwen3:8b`), letti dal server."""
    try:
        async with httpx.AsyncClient(base_url=provider.base_url, timeout=10) as client:
            response = await client.get("/api/tags")
            response.raise_for_status()
        return {m["name"] for m in response.json().get("models", [])}
    except (httpx.HTTPError, ValueError):
        return {str(m.get("id")) for m in provider.models or []}


async def results(session: AsyncSession) -> dict[str, Any]:
    setting = await session.get(AppSetting, RESULTS_KEY)
    return dict(setting.value) if setting and isinstance(setting.value, dict) else {}


async def save_result(session: AsyncSession, model: str, result: dict[str, Any]) -> None:
    setting = await session.get(AppSetting, RESULTS_KEY)
    value = {**(setting.value if setting and isinstance(setting.value, dict) else {}),
             model: result}  # fmt: skip
    if setting is None:
        session.add(AppSetting(key=RESULTS_KEY, value=value))
    else:
        setting.value = value
    await session.commit()


def bench_state(model: str) -> str | None:
    return _running.get(model)


async def pull(provider: Provider, model: str) -> AsyncIterator[dict[str, Any]]:
    """Avanzamento di `ollama pull`: {status, completed, total}; l'ultimo ha status «success»."""
    async with (
        httpx.AsyncClient(base_url=provider.base_url, timeout=PULL_TIMEOUT) as client,
        client.stream("POST", "/api/pull", json={"model": model, "stream": True}) as r,
    ):
        if r.status_code >= 400:
            text = (await r.aread()).decode(errors="replace")[:300]
            yield {"status": "error", "error": f"Ollama ({r.status_code}): {text}"}
            return
        async for line in r.aiter_lines():
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if data.get("error"):
                yield {"status": "error", "error": str(data["error"])}
                return
            yield {k: data.get(k) for k in ("status", "completed", "total", "digest")}


async def add_to_provider(
    session: AsyncSession, provider: Provider, model: str
) -> dict[str, Any] | None:
    """Il modello appena installato entra tra i modelli del provider (con le sue capacità).
    Ritorna la voce aggiunta, None se Ollama non lo elenca."""
    found = await discover(provider.kind, provider.name, provider.base_url, None)
    match = next((m for m in found if m.id == model), None)
    if match is None:
        return None
    entry = {"id": match.id, "capabilities": list(match.capabilities),
             "context_length": match.context_length, "remote": match.remote,
             "price_in": match.price_in, "price_out": match.price_out}  # fmt: skip
    models = [m for m in provider.models or [] if m.get("id") != model]
    provider.models = [*models, entry]
    await session.commit()
    return entry


NO_CHAT = "non fa chat: non serve agli agenti (non entra nella scala)"


def chats(provider: Provider, model: str) -> bool:
    """Il modello risponde in chat (visto dal vivo: un modello «decision», 0 su 8, «does not
    support chat»). Sconosciuto: si prova."""
    entry = next((m for m in provider.models or [] if m.get("id") == model), None)
    if entry is None:
        return True
    return bool(set(entry.get("capabilities") or []) & {"completion", "agent"})


def mark(model: str, state: str) -> None:
    _running[model] = state


def _local_scores(ladder: list[str], scores: dict[str, Any]) -> list[tuple[int, str, dict]]:
    return [
        (i, entry.removeprefix("@ollama/"), scores[entry.removeprefix("@ollama/")])
        for i, entry in enumerate(ladder)
        if entry.startswith("@ollama/") and ":cloud" not in entry
        and entry.removeprefix("@ollama/") in scores
    ]  # fmt: skip


def _beats(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """`a` rende inutile `b`: almeno gli stessi compiti, non più lento, meglio in una delle due."""
    return (a["passed"] >= b["passed"] and a["seconds"] <= b["seconds"]
            and (a["passed"] > b["passed"] or a["seconds"] < b["seconds"]))  # fmt: skip


def suggest_position(ladder: list[str], scores: dict[str, Any], model: str) -> dict[str, Any]:
    """Dove mettere il modello nella scala, che sale dal più veloce al più capace: dopo i
    gradini locali più veloci, prima di quelli più lenti e dei modelli cloud. Se un gradino fa
    almeno gli stessi compiti ed è più veloce, il modello non serve (visto dal vivo: un 27B da
    36 s a compito suggerito come primo gradino perché faceva 8 su 8)."""
    new = scores.get(model)
    if not new:
        return {"position": None, "reason": "nessun benchmark"}
    if not new["passed"]:
        return {"position": None, "reason": "nessun compito riuscito: non serve nella scala"}
    key = f"@ollama/{model}"
    others = [(i, name, s) for i, name, s in _local_scores(ladder, scores) if name != model]
    if better := next(((name, s) for _, name, s in others if _beats(s, new)), None):
        name, s = better
        return {"position": None, "reason": f"non serve: {name} fa {s['passed']}/{s['total']} "
                f"in {s['seconds']:g} s a compito, almeno altrettanto e più veloce"}  # fmt: skip
    rest = [e for e in ladder if e != key]
    for i, entry in enumerate(rest):
        if entry.startswith("@claude") or ":cloud" in entry or not entry.startswith("@ollama/"):
            return {"position": i, "reason": "dopo i modelli locali più veloci, prima del cloud"}
        other = scores.get(entry.removeprefix("@ollama/"))
        if other is not None and other["seconds"] > new["seconds"]:
            name = entry.removeprefix("@ollama/")
            reason = (f"più veloce di {name} ({new['seconds']:g} s contro {other['seconds']:g} s "
                      f"a compito) con {new['passed']}/{new['total']}")  # fmt: skip
            return {"position": i, "reason": reason}
    return {"position": len(rest), "reason": "il più lento dei gradini provati: in cima"}


def recommended_ladder(ladder: list[str], scores: dict[str, Any]) -> dict[str, Any]:
    """La scala dai benchmark: i gradini locali che non sono superati da nessun altro (più
    veloce e almeno altrettanto bravo), dal più veloce; poi quelli senza benchmark, poi il
    cloud, nell'ordine di prima. Ritorna anche cosa toglie e perché."""
    local = _local_scores(ladder, scores)
    removed: list[dict[str, str]] = []
    keep: list[tuple[str, dict]] = []
    for _, name, s in local:
        if not s["passed"]:
            removed.append({"entry": f"@ollama/{name}", "reason": "nessun compito riuscito"})
        elif winner := next((n for _, n, o in local if n != name and _beats(o, s)), None):
            o = scores[winner]
            removed.append({"entry": f"@ollama/{name}", "reason": (
                f"{s['passed']}/{s['total']} in {s['seconds']:g} s; {winner} fa "
                f"{o['passed']}/{o['total']} in {o['seconds']:g} s"
            )})  # fmt: skip
        else:
            keep.append((name, s))
    keep.sort(key=lambda item: (item[1]["seconds"], -item[1]["passed"]))
    benched = {name for _, name, _ in local}
    unbenched = [e for e in ladder if e.startswith("@ollama/") and ":cloud" not in e
                 and e.removeprefix("@ollama/") not in benched]  # fmt: skip
    cloud = [e for e in ladder if e not in unbenched and e.removeprefix("@ollama/") not in benched]
    proposed = [f"@ollama/{name}" for name, _ in keep] + unbenched + cloud
    return {"ladder": proposed, "removed": removed, "changed": proposed != ladder}


def _short(entry: str) -> str:
    return entry.split("/", 1)[-1].replace("+think", " con ragionamento")


CHAT = {"completion", "agent"}
TOOLS = {"tools", "agent"}


def cloud_hints(
    ladder: list[str],
    caps_of: dict[str, set[str]],
    outside: dict[str, set[str]],
    remote: set[str] | None = None,
    blocked: dict[str, Any] | None = None,
) -> list[str]:
    """Suggerimenti che l'utente deve decidere (non si applicano da soli): modelli cloud nella
    scala che gli agenti non possono usare (senza «strumenti»), e provider cloud configurati
    i cui modelli non sono nella scala (Auto non li usa mai). Visto dal vivo: Gemini e Groq
    configurati, nessun modello nella scala e nessuno con «strumenti»."""
    hints: list[str] = []
    for entry in ladder:
        found = (blocked or {}).get(entry.removesuffix("+think"))
        if found is not None:
            when = time.strftime("%H:%M", time.localtime(found.until))
            hints.append(
                f"{_short(entry)} è saltato fino alle {when}: {found.reason[:200]}"
                + (" Controlla piano, pagamento o chiave del provider, oppure toglilo dalla "
                   "scala." if found.permanent else " È temporaneo.")
            )  # fmt: skip
    for entry in ladder:
        caps = caps_of.get(entry.removesuffix("+think"))
        is_remote = (
            (entry.removesuffix("+think") in remote)
            if remote is not None
            else (not entry.startswith("@ollama/"))
        )
        if caps and caps & CHAT and not caps & TOOLS and is_remote:
            hints.append(f"{_short(entry)} è nella scala ma senza «strumenti»: gli agenti che "
                         "lavorano su un progetto non lo usano. Spuntalo nel provider se li "
                         "supporta.")  # fmt: skip
    # Solo i provider senza nessun modello nella scala: uno che ne ha già uno (es. Claude Code
    # con i suoi alias) non va ripetuto modello per modello.
    used = {e[1:].split("/", 1)[0] for e in ladder if e.startswith("@")}
    by_provider: dict[str, list[str]] = {}
    for entry, caps in outside.items():
        slug = entry[1:].split("/", 1)[0] if entry.startswith("@") else ""
        if caps & CHAT and slug and slug not in used:
            by_provider.setdefault(slug, []).append(entry)
    # Con già un modello cloud API con «strumenti» nella scala (non un agente CLI), i modelli senza
    # «strumenti» lasciati fuori non servono agli agenti: non si insiste (visto dal vivo: gemma,
    # tolto di proposito perché il piano gratuito blocca gli strumenti, tornava nei consigli).
    has_cloud_tools = any(
        "tools" in caps_of.get(e.removesuffix("+think"), set())
        for e in ladder
        if (e.removesuffix("+think") in remote if remote is not None
            else not e.startswith("@ollama/"))
    )  # fmt: skip
    for slug, entries in sorted(by_provider.items()):
        if has_cloud_tools:
            entries = [e for e in entries if outside[e] & TOOLS]
            if not entries:
                continue
        names = sorted(_short(e) for e in entries)
        shown = ", ".join(names[:4]) + (f" e altri {len(names) - 4}" if len(names) > 4 else "")
        no_tools = all(not outside[e] & TOOLS for e in entries)
        hints.append(
            f"{slug}: {len(names)} modelli configurati fuori dalla scala ({shown}): Auto non li "
            "usa mai. Mettili nella scala, prima dei più cari, se vuoi usarli"
            + (" (e spunta «strumenti» su quelli che li supportano: oggi nessuno ce l'ha)."
               if no_tools else ".")
        )  # fmt: skip
    return hints


def ladder_health(
    ladder: list[str],
    scores: dict[str, Any],
    caps_of: dict[str, set[str]],
    outside: dict[str, set[str]] | None = None,
    remote: set[str] | None = None,
    blocked: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Problemi della scala Auto e la scala proposta, o None se va bene. `caps_of`: capacità dei
    modelli disponibili (voce della scala → capacità). Visto dal vivo: un modello che non fa
    chat ha fatto fallire il piano, un 27B lento era il primo gradino, metà dei gradini erano
    superati da altri; doveva dirlo l'app, non un lavoro fallito."""
    issues: list[str] = []
    local_known = any(e.startswith("@ollama/") for e in caps_of)
    drop: list[str] = []
    for entry in ladder:
        caps = caps_of.get(entry.removesuffix("+think"))
        if caps is None:
            if entry.startswith("@ollama/") and local_known:
                issues.append(f"{_short(entry)} non è installato: non si usa")
                drop.append(entry)
        elif not caps & {"completion", "agent"}:
            issues.append(f"{_short(entry)} non fa chat: non può rispondere agli agenti")
            drop.append(entry)
    clean = [e for e in ladder if e not in drop]
    rec = recommended_ladder(clean, scores)
    for removed in rec["removed"]:
        issues.append(f"{_short(removed['entry'])} non serve: {removed['reason']}")
    proposed = rec["ladder"]
    first, best_first = (clean or [None])[0], (proposed or [None])[0]
    if (
        first
        and best_first
        and first != best_first
        and first not in {r["entry"] for r in rec["removed"]}
    ):
        slow = scores.get(first.removeprefix("@ollama/"), {}).get("seconds")
        fast = scores.get(best_first.removeprefix("@ollama/"), {}).get("seconds")
        if slow is not None and fast is not None:
            issues.append(
                f"la scala parte da {_short(first)} ({slow:g} s a compito): "
                f"{_short(best_first)} è più veloce ({fast:g} s) e si sale se serve"
            )
    hints = cloud_hints(ladder, caps_of, outside or {}, remote, blocked)
    changed = bool(proposed) and proposed != ladder
    if not changed and not hints:
        return None
    return {"issues": issues if changed else [], "ladder": proposed if changed else ladder,
            "current": ladder, "changed": changed, "hints": hints}  # fmt: skip


def optimize_ladder(
    ladder: list[str],
    scores: dict[str, Any],
    caps_of: dict[str, set[str]],
    remote: set[str],
    prices: dict[str, float | None],
) -> dict[str, Any]:
    """Ordine della scala che sale dal più leggero al più capace:
    - fuori i modelli che non fanno chat o non sono installati;
    - locali dal benchmark (più veloce in basso, superati da altri fuori, non provati dopo);
    - poi il cloud dal più economico (prezzo noto) al più caro, i senza prezzo dopo, e in cima
      gli agenti in abbonamento (Claude Code, Copilot), i più capaci.
    Non si salva niente: è la proposta da rivedere. Ritorna {ladder, notes}."""
    notes: list[str] = []
    local_known = any(e.startswith("@ollama/") for e in caps_of)
    keep: list[str] = []
    for entry in ladder:
        base = entry.removesuffix("+think")
        caps = caps_of.get(base)
        if caps is None and entry.startswith("@ollama/") and local_known:
            notes.append(f"tolto {_short(entry)}: non è installato")
        elif caps is not None and not caps & CHAT:
            notes.append(f"tolto {_short(entry)}: non fa chat")
        else:
            keep.append(entry)
    is_remote = {e: e.removesuffix("+think") in remote for e in keep}
    local = [e for e in keep if not is_remote[e]]
    cloud = [e for e in keep if is_remote[e]]
    rec = recommended_ladder(local, scores)
    for removed in rec["removed"]:
        notes.append(f"tolto {_short(removed['entry'])}: {removed['reason']}")
    local_order = [e for e in rec["ladder"] if e in local]

    def cloud_key(item: tuple[int, str]) -> tuple[int, float, int]:
        index, entry = item
        caps = caps_of.get(entry.removesuffix("+think")) or set()
        if "agent" in caps:
            return (2, 0.0, index)  # agenti in abbonamento: in cima
        price = prices.get(entry.removesuffix("+think"))
        return (0, price, index) if price is not None else (1, 0.0, index)

    cloud_order = [e for _, e in sorted(enumerate(cloud), key=cloud_key)]
    if cloud_order != cloud:
        notes.append("cloud dal più economico al più caro, gli agenti in abbonamento in cima")
    proposed = local_order + cloud_order
    if proposed[: len(local_order)] != [e for e in ladder if e in local_order]:
        notes.append("locali dal più veloce al più capace (benchmark delle modifiche)")
    if proposed == ladder:
        notes = ["la scala è già in ordine"]
    return {"ladder": proposed, "notes": notes}


async def run_bench(
    sessionmaker: async_sessionmaker[AsyncSession], base_url: str, model: str
) -> None:
    """Benchmark delle modifiche sul modello, in background; il risultato resta salvato."""
    from app.llm.ollama import OllamaProvider
    from scripts.bench_edits import TASKS, run_model  # script del repository

    _running[model] = "in corso"
    provider = OllamaProvider(base_url)
    try:
        report = await run_model(provider, model, TASKS)
        outcomes = report.outcomes
        result = {
            "passed": sum(o.passed for o in outcomes), "total": len(outcomes),
            "seconds": round(sum(o.seconds for o in outcomes) / max(1, len(outcomes)), 1),
            "edits_ok": sum(o.edit_calls - o.edit_errors for o in outcomes),
            "edits": sum(o.edit_calls for o in outcomes), "told": sum(o.told for o in outcomes),
            "errors": [o.error for o in outcomes if o.error][:3], "at": time.time(),
        }  # fmt: skip
        async with sessionmaker() as session:
            await save_result(session, model, result)
        _running.pop(model, None)
    except Exception as exc:  # noqa: BLE001 — il benchmark non deve far cadere niente
        log.exception("Benchmark di %s non riuscito", model)
        _running[model] = f"errore: {exc}"[:200]
    finally:
        await provider.aclose()


def start_bench(sessionmaker: async_sessionmaker[AsyncSession], base_url: str, model: str) -> None:
    if _running.get(model) == "in corso":
        return
    asyncio.get_running_loop().create_task(run_bench(sessionmaker, base_url, model))


async def ladder_view(session: AsyncSession) -> list[str]:
    return await load_ladder(session)
