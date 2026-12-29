from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import AppSetting, Fact, utcnow
from app.memory import hygiene
from app.memory.service import Memory, get_memory


@pytest.fixture
async def memory(client: httpx.AsyncClient) -> Memory:
    found = get_memory()
    assert found is not None
    return found


async def _mode(sessionmaker: async_sessionmaker[AsyncSession], mode: str) -> None:
    async with sessionmaker() as session:
        setting = await session.get(AppSetting, "memory_settings")
        assert setting is not None
        setting.value = {"review_mode": mode}
        await session.commit()


async def _fact(sessionmaker: async_sessionmaker[AsyncSession], fact_id: object) -> Fact:
    async with sessionmaker() as session:
        fact = await session.get(Fact, fact_id)
        assert fact is not None
        return fact


async def test_new_facts_wait_for_confirmation(
    client: httpx.AsyncClient, memory: Memory, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await _mode(sessionmaker, "confirm")
    fact = await memory.add_fact("Il deploy di produzione si fa il venerdì sera con Ansible")
    assert fact is not None and fact.status == "pending" and fact.review == "new"
    assert await memory.recall("deploy produzione venerdì Ansible", None) == []  # non usato
    queue = (await client.get("/memory/review")).json()
    assert [f["id"] for f in queue] == [str(fact.id)]
    assert (await client.get("/memory/status")).json()["pending"] == 1

    confirmed = (await client.post(f"/memory/facts/{fact.id}/confirm")).json()
    assert confirmed["status"] == "active" and confirmed["review"] == ""
    assert [r.fact.id for r in await memory.recall("deploy produzione venerdì Ansible", None)] == [
        fact.id
    ]
    # Quello che scrivi tu non passa dalla revisione.
    mine = await memory.add_fact("Preferisco le risposte in italiano", source="user")
    assert mine is not None and mine.status == "active" and mine.review == ""


async def test_pending_replacement_keeps_the_old_fact_until_confirmed(
    client: httpx.AsyncClient, memory: Memory, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    old = await memory.add_fact("Il database del progetto è SQLite", source="user")
    assert old is not None
    await _mode(sessionmaker, "confirm")
    new = await memory.add_fact("Il database del progetto ora è Postgres 17", replaces=old.id)
    assert new is not None and new.status == "pending"
    assert (await _fact(sessionmaker, old.id)).status == "active"  # il vecchio vale ancora
    await client.post(f"/memory/facts/{new.id}/confirm")
    assert (await _fact(sessionmaker, old.id)).status == "superseded"


async def test_use_mode_uses_facts_but_lists_them(
    client: httpx.AsyncClient, memory: Memory, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await _mode(sessionmaker, "use")
    fact = await memory.add_fact("Il backup notturno parte alle 3 con restic")
    assert fact is not None and fact.status == "active" and fact.review == "new"
    assert (await client.get("/memory/review")).json()[0]["id"] == str(fact.id)
    assert await memory.recall("backup notturno restic", None)


async def test_hygiene_checks_facts_against_the_code(
    client: httpx.AsyncClient,
    memory: Memory,
    tmp_path: Path,
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    root = tmp_path / "budget"
    (root / "src" / "domain").mkdir(parents=True)
    (root / "src" / "db").mkdir()
    (root / "src" / "domain" / "conversion.ts").write_text(
        "export function amountToMinutes(cents: number, rate: number) {\n  return 0;\n}\n"
    )
    (root / "src" / "db" / "repo.ts").write_text(
        "import { amountToMinutes } from '../domain/conversion';\n"
        "export const x = amountToMinutes(1, 2);\n"
    )
    settings.workspace_roots = [str(tmp_path)]
    ws = (await client.post("/workspaces", json={"name": "budget", "root_path": str(root)})).json()
    import uuid

    ws_id = uuid.UUID(ws["id"])
    wrong = await memory.add_fact(
        "La conversione è in `db/repo.ts` con la funzione `amountToMinutes`", workspace_id=ws_id
    )
    right = await memory.add_fact(
        "La conversione denaro-minuti è amountToMinutes in src/domain/conversion.ts",
        workspace_id=ws_id,
    )
    missing = await memory.add_fact("Il calcolo dei turni sta in src/shifts.ts", workspace_id=ws_id)
    assert wrong and right and missing

    report = await hygiene.run(memory)
    assert report.flagged == 2
    flagged = await _fact(sessionmaker, wrong.id)
    assert flagged.review == "flagged"
    assert "definita in src/domain/conversion.ts, non in src/db/repo.ts" in flagged.review_note
    assert "src/shifts.ts non esiste" in (await _fact(sessionmaker, missing.id)).review_note
    assert (await _fact(sessionmaker, right.id)).review == ""
    # Un ricordo smentito dal codice non entra più nelle risposte finché non lo guardi.
    assert wrong.id not in [
        r.fact.id for r in await memory.recall("conversione amountToMinutes", ws_id)
    ]
    queue = (await client.get("/memory/review")).json()
    assert queue[0]["review"] == "flagged"  # le segnalazioni prima

    # Il file arriva: al passaggio successivo la segnalazione sparisce.
    (root / "src" / "shifts.ts").write_text("export const shifts = [];\n")
    again = await hygiene.run(memory)
    assert again.cleared == 1 and (await _fact(sessionmaker, missing.id)).review == ""
    assert (await client.get("/memory/hygiene")).json()["cleared"] == 1


async def test_hygiene_merges_duplicates_and_decays_unused_facts(
    client: httpx.AsyncClient, memory: Memory, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    keep = await memory.add_fact("Il server di casa ha 64 GB di RAM", source="user")
    assert keep is not None
    async with sessionmaker() as session:  # un doppione entrato prima della deduplica
        twin = Fact(content="Il server di casa ha 64 GB di RAM", source="conversation")
        old = Fact(
            content="Si usava Jenkins per la CI del vecchio progetto",
            source="conversation",
            confidence=0.27,
            created_at=utcnow() - timedelta(days=90),
        )
        session.add_all([twin, old])
        await session.commit()
        await session.refresh(twin)
        await session.refresh(old)
    await memory._upsert_vector(twin)  # noqa: SLF001

    report = await hygiene.run(memory, decay=True)
    assert report.merged == 1
    assert (await _fact(sessionmaker, twin.id)).status == "superseded"
    assert (await _fact(sessionmaker, keep.id)).status == "active"  # resta quello scritto da te
    assert report.archived == 1 and (await _fact(sessionmaker, old.id)).status == "archived"
    # Un archiviato si ripristina.
    restored = (await client.post(f"/memory/facts/{old.id}/confirm")).json()
    assert restored["status"] == "active"
    # Usato in una risposta: niente calo.
    await memory.mark_used([keep.id])
    used = await _fact(sessionmaker, keep.id)
    assert used.use_count == 1 and used.last_used_at is not None


async def test_editing_a_pending_fact_confirms_it(
    client: httpx.AsyncClient, memory: Memory, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await _mode(sessionmaker, "confirm")
    fact = await memory.add_fact("Il progetto usa Vite 5 per la build")
    assert fact is not None
    edited = await client.patch(
        f"/memory/facts/{fact.id}", json={"content": "Il progetto usa Vite 6 per la build"}
    )
    assert edited.status_code == 200, edited.text
    async with sessionmaker() as session:
        active = list(await session.scalars(select(Fact).where(Fact.status == "active")))
    assert [f.content for f in active] == ["Il progetto usa Vite 6 per la build"]


async def test_decisions_keep_reasons_and_come_back_for_revisit(
    client: httpx.AsyncClient, memory: Memory, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    from app.memory.extraction import parse_extraction
    from app.services.chat.context import fact_line

    extracted = parse_extraction(
        '{"facts": [{"kind": "decision", "subject": "budget", "content": "Il database è SQLite",'
        ' "decision": {"rationale": "app solo sul telefono", "alternatives": ["Postgres",'
        ' "Realm"], "revisit": "se arriva la sincronizzazione", "revisit_on": "2020-01-01"}}]}',
        set(),
    )
    details = extracted.facts[0].details
    assert details == {
        "rationale": "app solo sul telefono",
        "alternatives": ["Postgres", "Realm"],
        "revisit": "se arriva la sincronizzazione",
        "revisit_on": "2020-01-01",
        "state": "active",
    }
    fact = await memory.add_fact(
        "Il database è SQLite", kind="decision", source="user", details=details
    )
    assert fact is not None
    line = fact_line(fact)
    assert "perché: app solo sul telefono" in line and "scartate: Postgres, Realm" in line

    report = await hygiene.run(memory)
    assert report.revisit == 1
    due = await _fact(sessionmaker, fact.id)
    assert due.review == "revisit" and (due.details or {})["state"] == "revisit"
    assert "rivederla il 2020-01-01" in due.review_note
    assert "DA RIVALUTARE" in fact_line(due)
    # Resta nelle risposte (non è smentita, va solo ripensata).
    assert fact.id in [r.fact.id for r in await memory.recall("database SQLite", None)]
    confirmed = (await client.post(f"/memory/facts/{fact.id}/confirm")).json()
    assert confirmed["details"]["state"] == "active" and "revisit_on" not in confirmed["details"]

    # Una nuova decisione la sostituisce: la vecchia resta nello storico come superata.
    new = await memory.add_fact(
        "Il database è Postgres con sincronizzazione",
        kind="decision",
        source="user",
        replaces=fact.id,
    )
    assert new is not None
    assert ((await _fact(sessionmaker, fact.id)).details or {})["state"] == "superseded"
