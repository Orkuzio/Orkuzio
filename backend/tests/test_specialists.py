"""Specialisti: registro, versioni, skill, contesto di progetto e isolamento tra progetti."""

import json
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.profiles import profile_of
from app.agents.specialists import get_specialist, load_skills, parse_skill, select_skills
from app.config import Settings
from app.db.models import AuditEvent
from app.llm.base import TextDelta, Usage
from app.memory.service import get_memory
from app.runtime import capabilities
from tests.conftest import FakeProvider, parse_sse, tool_turn


def _angular(root: Path, name: str) -> Path:
    project = root / name
    (project / "src").mkdir(parents=True)
    (project / "package.json").write_text(
        json.dumps({"dependencies": {"@angular/core": "^19.0.0"}})
    )
    (project / "src" / "app.ts").write_text("export const app = 1;\n")
    return project


async def _upload(client: httpx.AsyncClient, name: str, text: str) -> str:
    files = {"file": (name, text.encode(), "text/markdown")}
    return (await client.post("/attachments", files=files)).json()["id"]


def _system(provider: FakeProvider) -> str:
    return "\n".join(m.content for m in provider.calls[-1]["messages"] if m.role == "system")


def test_skills_are_markdown_files_with_versions() -> None:
    skills = load_skills()
    assert {"analisi-debugging", "code-review", "testing"} <= set(skills)
    assert skills["testing"].ref == "testing@2" and skills["testing"].path == "skills/testing.md"
    assert "test" in skills["testing"].triggers
    parsed = parse_skill("---\nid: x\nversion: 3\ntools: [read_file, search]\n---\nFai così.")
    assert parsed and parsed.ref == "x@3" and parsed.tools == ("read_file", "search")
    assert parse_skill("senza intestazione") is None


async def test_builtin_specialists_keep_old_profiles_and_add_skills(
    client: httpx.AsyncClient,
) -> None:
    listed = {s["slug"]: s for s in (await client.get("/specialists")).json()}
    assert {
        "general", "coding", "debug", "research", "devops", "angular", "wordpress", "react", "java"
    } <= set(listed)  # fmt: skip
    angular = profile_of("angular")
    assert angular.edit and angular.commands  # strumenti del profilo di base (coding)
    assert (
        "specialista Angular" in angular.instructions
        and "Skill «Code review»" in angular.instructions
    )
    # Debug resta senza modifiche anche come specialista.
    debug = {
        t.name for t in capabilities.tools_for(capabilities.resolve(
            mode="agent", profile="debug", workspace=True, web_enabled=False
        ))
    }  # fmt: skip
    assert "propose_edit" not in debug


async def test_versioning_restore_clone_and_protection(client: httpx.AsyncClient) -> None:
    angular = next(s for s in (await client.get("/specialists")).json() if s["slug"] == "angular")
    body = {
        k: angular[k]
        for k in (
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
    }
    v2 = (
        await client.put(f"/specialists/{angular['id']}", json={**body, "instructions": "Nuove"})
    ).json()
    assert v2["version"] == 2 and v2["history"][0]["version"] == 1
    assert "Nuove" in profile_of("angular").instructions  # il registro si aggiorna subito
    restored = (await client.post(f"/specialists/{angular['id']}/restore/1")).json()
    assert restored["version"] == 3 and restored["instructions"] == angular["instructions"]
    clone = await client.post(
        f"/specialists?clone_of={angular['id']}", json={**body, "name": "Angular legacy"}
    )
    assert clone.status_code == 201 and clone.json()["slug"] == "angular-legacy"
    assert "cloned_from" in clone.json()["history"][0]
    assert (await client.delete(f"/specialists/{angular['id']}")).status_code == 409  # predefinito
    bad = await client.put(f"/specialists/{angular['id']}", json={**body, "skills": ["non-esiste"]})
    assert bad.status_code == 422


async def test_projects_do_not_contaminate_each_other(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    tmp_path: Path,
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    a = (
        await client.post(
            "/workspaces", json={"name": "crm", "root_path": str(_angular(tmp_path, "crm"))}
        )
    ).json()
    b = (
        await client.post(
            "/workspaces", json={"name": "shop", "root_path": str(_angular(tmp_path, "shop"))}
        )
    ).json()
    info = (await client.get(f"/workspaces/{a['id']}/project")).json()
    assert (
        info["stack_detected"] == ["Angular", "Node.js"]
        and info["suggested_specialist"] == "angular"
    )

    # Progetto A: convenzioni, un documento e un ricordo, tutti con parole riconoscibili.
    await client.put(
        f"/workspaces/{a['id']}/project",
        json={"conventions": "Nel CRM i servizi finiscono in CrmGateway."},
    )
    doc = await _upload(
        client, "api-crm.md", "Le API del CRM usano il prefisso /zeta-crm per i clienti."
    )
    assert (await client.put(f"/workspaces/{a['id']}/documents/{doc}")).status_code == 204
    memory = get_memory()
    assert memory is not None
    import uuid

    await memory.add_fact(
        "Il CRM salva i clienti nella tabella clienti_zeta",
        workspace_id=uuid.UUID(a["id"]),
        source="user",
    )
    # Memoria dello specialista: note curate, valgono per tutti i progetti Angular.
    angular = next(s for s in (await client.get("/specialists")).json() if s["slug"] == "angular")
    body = {
        k: angular[k]
        for k in (
            "name",
            "description",
            "base_profile",
            "instructions",
            "model",
            "stacks",
            "skills",
            "enabled",
        )
    }
    await client.put(
        f"/specialists/{angular['id']}",
        json={**body, "notes": "Preferire i signals agli Observable nei componenti."},
    )
    # Un documento di un progetto non può diventare memoria generale.
    assert (await client.put(f"/specialists/{angular['id']}/documents/{doc}")).status_code == 409

    provider.turns = [[TextDelta("ok"), Usage(1, 1, 1)]]
    events = parse_sse(
        (
            await client.post(
                "/chat",
                json={
                    "workspace_id": b["id"],
                    "model": "qwen3:8b",
                    "content": "come salvo i clienti del CRM con le API zeta-crm in CrmGateway?",
                },
            )
        ).text
    )
    meta = dict(events)["meta"]
    assert meta["specialist"].startswith("angular@") and "stack" in meta["specialist_reason"]
    seen_b = _system(provider)
    assert "signals agli Observable" in seen_b  # note dello specialista: sì
    for leak in ("CrmGateway", "zeta-crm", "clienti_zeta"):  # dati del progetto A: no
        assert leak not in seen_b, leak

    provider.turns = [[TextDelta("ok"), Usage(1, 1, 1)]]
    parse_sse(
        (
            await client.post(
                "/chat",
                json={
                    "workspace_id": a["id"],
                    "model": "qwen3:8b",
                    "content": "come salvo i clienti del CRM con le API zeta-crm in CrmGateway?",
                },
            )
        ).text
    )
    seen_a = _system(provider)
    assert "CrmGateway" in seen_a and "zeta-crm" in seen_a and "clienti_zeta" in seen_a


async def test_chat_specialist_choice_tools_and_audit(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    tmp_path: Path,
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    ws = (
        await client.post(
            "/workspaces", json={"name": "app", "root_path": str(_angular(tmp_path, "app"))}
        )
    ).json()
    # Scelto nell'header: Debug, anche se lo stack proporrebbe Angular. In chat lo specialista
    # porta conoscenze, istruzioni e skill ma non toglie capacità (Q1-a): la modifica resta una
    # proposta da approvare.
    provider.turns = [
        tool_turn("propose_edit", path="src/app.ts", old_text="1", new_text="2"),
        [TextDelta("ok"), Usage(1, 1, 1)],
    ]
    events = parse_sse(
        (
            await client.post(
                "/chat",
                json={
                    "workspace_id": ws["id"],
                    "model": "qwen3:8b",
                    "content": "c'è un bug: cambia app",
                    "specialist": "debug",
                },
            )
        ).text
    )
    meta = dict(events)["meta"]
    assert meta["specialist"].startswith("debug@") and meta["skills"] == ["analisi-debugging@2"]
    offered = {t["function"]["name"] for t in provider.calls[0]["tools"]}
    assert {"propose_edit", "run_command", "read_file"} <= offered
    assert "Lavori come Debug" in provider.calls[0]["messages"][0].content
    assert "proposal" in dict(events)  # una proposta da approvare, non un'azione
    async with sessionmaker() as session:
        event = await session.scalar(select(AuditEvent).where(AuditEvent.name == "propose_edit"))
    assert event is not None and event.specialist.startswith("debug@")
    assert event.skills == ["analisi-debugging@2"] and event.outcome == "ok"


async def test_team_agent_uses_a_specialist(client: httpx.AsyncClient) -> None:
    team = (await client.post("/teams", json={"name": "T"})).json()
    section = team["sections"][0]["id"]
    ok = await client.post(
        f"/teams/{team['id']}/agents",
        json={"section_id": section, "name": "Ang", "profile": "angular"},
    )
    assert ok.status_code == 201 and ok.json()["profile"] == "angular"
    bad = await client.post(
        f"/teams/{team['id']}/agents",
        json={"section_id": section, "name": "X", "profile": "non-esiste"},
    )
    assert bad.status_code == 422


async def test_react_and_java_projects_get_their_specialist(
    client: httpx.AsyncClient, tmp_path: Path, settings: Settings
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    web = tmp_path / "web"
    (web / "src").mkdir(parents=True)
    (web / "package.json").write_text(json.dumps({"dependencies": {"react": "^19.0.0"}}))
    (web / "src" / "App.tsx").write_text("export const App = () => null;\n")
    api = tmp_path / "api"
    (api / "src/main/java/it/demo").mkdir(parents=True)
    (api / "pom.xml").write_text(
        "<project><parent><artifactId>spring-boot-starter-parent</artifactId></parent></project>"
    )
    (api / "src/main/java/it/demo/App.java").write_text("class App {}\n")
    lib = tmp_path / "lib"  # Gradle senza Spring
    (lib / "src").mkdir(parents=True)
    (lib / "build.gradle.kts").write_text("plugins { java }\n")
    (lib / "src" / "Lib.java").write_text("class Lib {}\n")

    expected = {
        "web": (["Node.js", "React"], "react"),
        "api": (["Java", "Java (Maven)", "Spring Boot"], "java"),
        "lib": (["Gradle", "Java"], "java"),
    }
    for name, (stack, slug) in expected.items():
        ws = (
            await client.post("/workspaces", json={"name": name, "root_path": str(tmp_path / name)})
        ).json()
        info = (await client.get(f"/workspaces/{ws['id']}/project")).json()
        assert info["stack_detected"] == stack, name
        assert info["suggested_specialist"] == slug, name
    assert profile_of("java").edit and "specialista Java" in profile_of("java").instructions
    assert "regole degli hook" in profile_of("react").instructions


async def test_skills_are_chosen_per_task(client: httpx.AsyncClient) -> None:
    angular = get_specialist("angular")
    assert angular is not None

    def refs(request: str | None, offered: set[str] | None = None) -> list[str]:
        return [k.id for k in select_skills(angular, request, offered)]

    assert refs(None) == ["analisi-debugging", "code-review", "testing"]  # tutte abilitate
    assert refs("Aggiungi un campo email al form") == []  # nessuna serve: prompt più corto
    assert refs("Il totale è sbagliato, trova il bug") == ["analisi-debugging"]
    assert refs("rivedi la PR e aggiungi i test mancanti") == ["code-review", "testing"]
    # Senza run_command la skill di test non si può seguire: esclusa.
    assert refs("aggiungi i test", {"read_file", "search", "propose_edit"}) == []
    assert "Skill «Testing»" not in profile_of("angular", "Aggiungi un campo").instructions
    assert "Skill «Testing»" in profile_of("angular", "scrivi i test").instructions


async def test_mixed_stack_asks_which_specialist(
    client: httpx.AsyncClient, provider: FakeProvider, tmp_path: Path, settings: Settings
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    root = tmp_path / "full"
    (root / "web" / "src").mkdir(parents=True)
    (root / "package.json").write_text(json.dumps({"dependencies": {"react": "^19.0.0"}}))
    (root / "web" / "src" / "App.tsx").write_text("export const App = () => null;\n")
    (root / "api").mkdir()
    (root / "api" / "App.java").write_text("class App {}\n")
    ws = (await client.post("/workspaces", json={"name": "full", "root_path": str(root)})).json()
    info = (await client.get(f"/workspaces/{ws['id']}/project")).json()
    assert info["suggested_specialist"] == "" and info["candidates"] == ["java", "react"]

    async def meta_for(content: str) -> dict:
        provider.turns = [[TextDelta("ok"), Usage(1, 1, 1)]]
        body = {"workspace_id": ws["id"], "model": "qwen3:8b", "content": content}
        return dict(parse_sse((await client.post("/chat", json=body)).text))["meta"]

    # La richiesta non dice di cosa parla: nessuno specialista, si chiede all'utente.
    meta = await meta_for("come è organizzato il progetto?")
    assert meta["specialist"] == ""
    assert [c["slug"] for c in meta["specialist_candidates"]] == ["java", "react"]
    # La richiesta lo dice: si sceglie, senza domande.
    meta = await meta_for("il controller Spring restituisce 500")
    assert meta["specialist"].startswith("java@") and "Java Specialist" in meta["specialist_reason"]
    assert meta["specialist_candidates"] == []
    meta = await meta_for("lo useEffect del componente React gira due volte")
    assert meta["specialist"].startswith("react@")


async def test_auto_starts_from_the_specialist_preferred_model(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    await client.put(
        "/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest", "gemma3:12b"]}
    )
    research = next(s for s in (await client.get("/specialists")).json() if s["slug"] == "research")
    fields = ("name", "description", "base_profile", "instructions", "stacks", "skills", "notes",
              "enabled")  # fmt: skip
    body = {k: research[k] for k in fields}

    async def ask() -> tuple[dict, str]:
        provider.turns = [[TextDelta("ok"), Usage(1, 1, 1)]]
        events = parse_sse((await client.post("/chat", json={
            "model": "auto", "content": "ciao", "specialist": "research",
        })).text)  # fmt: skip
        return dict(events)["meta"], provider.calls[-1]["model"]

    await client.put(
        f"/specialists/{research['id']}", json={**body, "model": "llama3.2-vision:latest"}
    )
    meta, used = await ask()
    assert used == "llama3.2-vision:latest" and "modello preferito" in meta["specialist_reason"]
    # Modello fuori dalla scala Auto (o non permesso): si ignora e lo si dice.
    await client.put(f"/specialists/{research['id']}", json={**body, "model": "llama3:latest"})
    meta, used = await ask()
    assert used == "qwen3:8b" and "non usabile qui" in meta["specialist_reason"]
