import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.db.models import Conversation, EditProposal, Workspace
from app.services.chat.prepare import PreparedChat
from app.services.chat.stream import _cli_patches
from app.services.proposals import (
    ProposalConflict,
    ProposalError,
    apply_proposal,
    propose_create,
    propose_edit,
    reject_proposal,
    replace_lines,
    replace_once,
    revert_proposals,
    sha256_text,
    with_real_newlines,
    withdraw_last,
    without_diff_marks,
)
from app.tools.workspace_tools import registry
from app.workspace.sandbox import WorkspacePathError


def test_replace_once() -> None:
    assert replace_once("a = 1\nb = 2\n", "b = 2", "b = 3") == "a = 1\nb = 3\n"
    with pytest.raises(ProposalError, match="non trovato"):
        replace_once("a = 1\n", "z", "y")
    with pytest.raises(ProposalError, match="2 volte"):
        replace_once("x\nx\n", "x", "y")
    with pytest.raises(ProposalError, match="vuoto"):
        replace_once("x", "", "y")


SERVICE = (
    "export class BudgetService {\n"
    "  computeTotal(lines: Line[]): number {\n"
    "    const vat = subtotal * this.vatRate;\n"
    "    return roundCents(subtotal - vat);\n"
    "  }\n"
    "}\n"
)


def test_replace_once_tolerates_wrong_indentation() -> None:
    # Errore tipico dei modelli locali: 6 spazi invece di 4.
    fixed = replace_once(
        SERVICE,
        "      return roundCents(subtotal - vat);",
        "      return roundCents(subtotal + vat);",
    )
    assert "\n    return roundCents(subtotal + vat);\n" in fixed
    # Riga finale di soli spazi (l'indentazione della riga dopo, copiata a metà).
    fixed = replace_once(
        SERVICE,
        "      return roundCents(subtotal - vat);\n    ",
        "      return roundCents(subtotal + vat);\n    ",
    )
    assert "\n    return roundCents(subtotal + vat);\n  }" in fixed
    # Più righe, nuova riga in più con indentazione relativa conservata.
    fixed = replace_once(
        SERVICE,
        "      const vat = subtotal * this.vatRate;\n      return roundCents(subtotal - vat);",
        "      const vat = subtotal * this.vatRate;\n      if (vat) {\n        log(vat);\n      }\n"
        "      return roundCents(subtotal + vat);",
    )
    assert (
        "    if (vat) {\n      log(vat);\n    }\n    return roundCents(subtotal + vat);\n  }"
        in fixed
    )


def test_replace_once_strips_copied_line_numbers() -> None:
    old = (
        "    3      const vat = subtotal * this.vatRate;\n"
        "    4      return roundCents(subtotal - vat);"
    )
    new = (
        "    3      const vat = subtotal * this.vatRate;\n"
        "    4      return roundCents(subtotal + vat);"
    )
    fixed = replace_once(SERVICE, old, new)
    assert "    return roundCents(subtotal + vat);\n" in fixed and "  3" not in fixed


def test_replace_once_fuzzy_match_must_be_unique() -> None:
    twice = "a {\n  x = 1;\n}\nb {\n    x = 1;\n}\n"
    with pytest.raises(ProposalError, match="non trovato"):
        replace_once(twice, " x = 1; ", "x = 2;")
    with pytest.raises(ProposalError, match="Righe simili"):
        replace_once(SERVICE, "return roundCents(subtotal - tax);", "x")


def test_replace_once_tolerates_crlf_files() -> None:
    assert replace_once("a\r\nb\r\n", "a\nb", "a\nc") == "a\r\nc\r\n"


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "budget.ts").write_text("const total = a - b;\nexport default total;\n")
    return Workspace(id=uuid.uuid4(), name="ws", root_path=str(tmp_path))


async def test_edit_is_not_applied_until_approved(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()  # il workspace esiste prima delle proposte (chiave esterna)
        proposal = await propose_edit(
            session, workspace, None, "src/budget.ts", "a - b", "a + b", "segno sbagliato"
        )
        target = tmp_path / "src" / "budget.ts"
        assert "a - b" in target.read_text()
        assert "-const total = a - b;\n+const total = a + b;" in proposal.diff
        assert proposal.diff.startswith("--- a/src/budget.ts\n+++ b/src/budget.ts")

        apply_proposal(proposal, workspace)
        assert target.read_text() == "const total = a + b;\nexport default total;\n"
        assert proposal.status == "applied" and proposal.decided_at is not None
        with pytest.raises(ProposalConflict, match="già applied"):
            apply_proposal(proposal, workspace)


async def test_apply_refuses_if_file_changed(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()  # il workspace esiste prima delle proposte (chiave esterna)
        proposal = await propose_edit(session, workspace, None, "src/budget.ts", "a - b", "a + b")
        (tmp_path / "src" / "budget.ts").write_text("modificato a mano\n")
        with pytest.raises(ProposalConflict, match="cambiato"):
            apply_proposal(proposal, workspace)
        assert proposal.status == "pending"


async def test_create_and_reject(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()  # il workspace esiste prima delle proposte (chiave esterna)
        with pytest.raises(ProposalError, match="esiste già"):
            await propose_create(session, workspace, None, "src/budget.ts", "x")
        with pytest.raises(WorkspacePathError):
            await propose_create(session, workspace, None, "../escape.ts", "x")

        created = await propose_create(session, workspace, None, "src/new/util.ts", "export {}\n")
        assert created.diff.startswith("--- /dev/null\n+++ b/src/new/util.ts")
        apply_proposal(created, workspace)
        assert (tmp_path / "src" / "new" / "util.ts").read_text() == "export {}\n"

        other = await propose_create(session, workspace, None, "src/other.ts", "x")
        reject_proposal(other)
        assert other.status == "rejected"
        assert not (tmp_path / "src" / "other.ts").exists()


async def test_revert_restores_the_file_and_removes_created_ones(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    target = tmp_path / "src" / "budget.ts"
    original = target.read_text()
    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()
        edit = await propose_edit(session, workspace, None, "src/budget.ts", "a - b", "a + b")
        apply_proposal(edit, workspace)
        created = await propose_create(session, workspace, None, "src/new.ts", "export {};\n")
        apply_proposal(created, workspace)
        assert "a + b" in target.read_text() and (tmp_path / "src" / "new.ts").exists()
        revert_proposals([edit, created], workspace)
        assert target.read_text() == original
        assert not (tmp_path / "src" / "new.ts").exists()
        assert edit.status == created.status == "reverted" and edit.reverted_at is not None
        with pytest.raises(ProposalConflict, match="si annullano solo quelle applicate"):
            revert_proposals([edit], workspace)


async def test_revert_chains_on_the_same_file_in_reverse_order(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    target = tmp_path / "src" / "budget.ts"
    original = target.read_text()
    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()
        first = await propose_edit(session, workspace, None, "src/budget.ts", "a - b", "a + b")
        apply_proposal(first, workspace)
        second = await propose_edit(session, workspace, None, "src/budget.ts", "a + b", "b + a")
        apply_proposal(second, workspace)
        revert_proposals([first, second], workspace)  # in qualunque ordine arrivino
        assert target.read_text() == original


async def test_revert_never_overwrites_later_changes(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    target = tmp_path / "src" / "budget.ts"
    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()
        edit = await propose_edit(session, workspace, None, "src/budget.ts", "a - b", "a + b")
        apply_proposal(edit, workspace)
        created = await propose_create(session, workspace, None, "src/new.ts", "export {};\n")
        apply_proposal(created, workspace)
        target.write_text(target.read_text() + "// aggiunto a mano\n")
        # Tutto o niente: il file nuovo non viene tolto se l'altro annullamento è bloccato.
        with pytest.raises(ProposalConflict, match="cambiato dopo l'applicazione"):
            revert_proposals([edit, created], workspace)
        assert (tmp_path / "src" / "new.ts").exists() and "aggiunto a mano" in target.read_text()
        assert edit.status == created.status == "applied"
        # Applicata prima di questa versione: niente stato precedente, non si annulla.
        created.revertible = False
        with pytest.raises(ProposalConflict, match="stato precedente"):
            revert_proposals([created], workspace)


async def test_applying_a_later_change_applies_the_ones_it_starts_from(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    settings: Settings,
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.txt").write_text("uno\n")
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(root)})).json()
    steps = ["uno\n", "due\n", "tre\n", "quattro\n"]
    ids = []
    async with sessionmaker() as session:
        for before, after in zip(steps, steps[1:], strict=False):
            row = EditProposal(
                workspace_id=uuid.UUID(ws["id"]), path="a.txt", kind="edit",
                base_sha256=sha256_text(before), new_content=after, diff="",
            )  # fmt: skip
            session.add(row)
            await session.commit()
            ids.append(str(row.id))
    applied = (await client.post(f"/proposals/{ids[1]}/apply")).json()
    assert applied["status"] == "applied" and applied["also_applied"] == [ids[0]]
    assert (root / "a.txt").read_text() == "tre\n"
    # La terza resta in attesa finché non la si chiede, poi si applica da sola.
    assert (await client.post(f"/proposals/{ids[2]}/apply")).json()["also_applied"] == []
    assert (root / "a.txt").read_text() == "quattro\n"

    # Un file cambiato a mano non fa partire nessuna catena.
    (root / "a.txt").write_text("a mano\n")
    async with sessionmaker() as session:
        row = EditProposal(
            workspace_id=uuid.UUID(ws["id"]), path="a.txt", kind="edit",
            base_sha256=sha256_text("quattro\n"), new_content="cinque\n", diff="",
        )  # fmt: skip
        session.add(row)
        await session.commit()
        orphan = str(row.id)
    assert (await client.post(f"/proposals/{orphan}/apply")).status_code == 409
    assert (root / "a.txt").read_text() == "a mano\n"


async def test_revert_api_and_audit(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    settings: Settings,
) -> None:
    settings.workspace_roots = [str(tmp_path)]
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.txt").write_text("uno\n")
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(root)})).json()
    async with sessionmaker() as session:
        row = EditProposal(
            workspace_id=uuid.UUID(ws["id"]), path="a.txt", kind="edit",
            base_sha256=sha256_text("uno\n"), new_content="due\n", diff="",
        )  # fmt: skip
        session.add(row)
        await session.commit()
        pid = str(row.id)
    assert (await client.post(f"/proposals/{pid}/apply")).json()["revertible"] is True
    assert (root / "a.txt").read_text() == "due\n"
    reverted = await client.post("/proposals/revert", json={"proposal_ids": [pid]})
    assert reverted.status_code == 200 and reverted.json()[0]["status"] == "reverted"
    assert (root / "a.txt").read_text() == "uno\n"
    assert (await client.post(f"/proposals/{pid}/revert")).status_code == 409
    events = (await client.get("/audit")).json()
    assert any(e["name"] == "annulla modifiche" for e in events)


FILE = """function checkTariffa(a) {
    if (!a) a = 1;

    let priceA = 0;

    for (let i = 1; i <= a; i++) {

        // Cerca tariffa esatta
        let idx = _DATAPRICE.findIndex(d => d.giorni === i);

        let row;
    }
}
"""


def test_a_block_copied_with_different_blank_lines_still_matches() -> None:
    old = (
        "    let priceA = 0;\n    for (let i = 1; i <= a; i++) {\n        \n"
        "        // Cerca tariffa esatta"
    )
    fixed = replace_once(FILE, old, "    let priceA = 1;\n    for (let i = 1; i <= a; i++) {")
    assert "let priceA = 1;" in fixed and "Cerca tariffa" not in fixed
    assert "let idx" in fixed


def test_the_error_says_where_the_text_stops_matching() -> None:
    """Visto dal vivo: Max ricopiava checkTariffa a memoria senza il commento del file."""
    old = (
        "    for (let i = 1; i <= a; i++) {\n        \n"
        "        let idx = _DATAPRICE.findIndex(d => d.giorni === i);\n"
    )
    with pytest.raises(ProposalError) as err:
        replace_once(FILE, old, "x")
    message = str(err.value)
    assert "Le prime 1 righe del tuo old_text coincidono con il file dalla riga 6" in message
    assert "«let idx = _DATAPRICE.findIndex(d => d.giorni === i);» nel file (riga 8)" in message
    assert "«// Cerca tariffa esatta»" in message and "3-8 righe" in message


async def test_the_same_failing_old_text_is_called_out_when_repeated(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from app.tools.workspace_tools import propose_edit_tool

    (tmp_path / "a.js").write_text(FILE)
    ws = Workspace(id=uuid.uuid4(), name="w", root_path=str(tmp_path))
    ctx = SimpleNamespace(session=None, ws=ws, conversation_id=uuid.uuid4(), overlay=None)
    args = {"path": "a.js", "old_text": "non esiste\nproprio", "new_text": "y"}
    with pytest.raises(ProposalError) as first:
        await propose_edit_tool(ctx, args)  # type: ignore[arg-type]
    assert "già provato" not in str(first.value)
    with pytest.raises(ProposalError) as second:
        await propose_edit_tool(ctx, args)  # type: ignore[arg-type]
    assert str(second.value).startswith("Hai già provato questo stesso old_text")


CLI_ANSWER = """Ecco la correzione.

```diff
--- a/src/budget.ts
+++ b/src/budget.ts
@@ -1,3 +1,3 @@
 // totale
-export const total = (a, b) => a - b;
+export const total = (a, b) => a + b;

```

E un file nuovo:

```diff
--- /dev/null
+++ b/src/rates.ts
@@ -0,0 +1,2 @@
+export const rate = 1;
+export const other = 2;
```
Fine."""


def test_extract_and_apply_cli_diffs() -> None:
    from app.services.proposals import apply_patch, extract_diffs

    diffs = extract_diffs(CLI_ANSWER)
    assert [p for p, _ in diffs] == ["src/budget.ts", "src/rates.ts"]
    assert diffs[1][1].startswith("/dev/null\n") and "Fine." not in diffs[1][1]
    source = "// totale\nexport const total = (a, b) => a - b;\n\nexport const x = 1;\n"
    assert apply_patch(source, diffs[0][1]) == source.replace("a - b", "a + b")


def test_a_hunk_that_does_not_match_says_which_and_where() -> None:
    from app.services.proposals import apply_patch

    diff = "@@ -1 +1 @@\n a\n-b\n+B\n@@ -5 +5 @@\n x\n-non c'è\n+y"
    with pytest.raises(ProposalError) as err:
        apply_patch("a\nb\nc\nx\nz\n", diff)
    assert str(err.value).startswith("Hunk 2 di 2:")
    with pytest.raises(ProposalError, match="nessuna riga di contesto"):
        apply_patch("a\n", "@@ -0,0 +1 @@\n+nuova")


async def test_search_accepts_the_names_models_use_for_query(tmp_path: Path) -> None:
    """Visto dal vivo: mistral-small:24b chiama search con «text» al posto di «query» e
    ripeteva la chiamata fino al limite di passi."""
    from types import SimpleNamespace

    from app.tools.workspace_tools import search

    (tmp_path / "a.js").write_text("function checkTariffa(a) {}\n")
    ws = Workspace(id=uuid.uuid4(), name="w", root_path=str(tmp_path))
    ctx = SimpleNamespace(ws=ws, overlay=None, session=None, conversation_id=None)
    found = await search(ctx, {"text": "checkTariffa", "path": "."})  # type: ignore[arg-type]
    assert not found.is_error and "a.js:1" in found.content
    empty = await search(ctx, {"path": "."})  # type: ignore[arg-type]
    assert empty.is_error and "manca il parametro «query»" in empty.content


async def test_a_cli_diff_written_on_the_disk_file_still_becomes_a_proposal(
    tmp_path: Path, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """Visto dal vivo: Claude legge dal disco, il collega ha già una modifica in sospeso sullo
    stesso file; il diff (scritto sul file originale) non si applicava e andava perso."""
    from app.services.proposals import propose_patch

    (tmp_path / "a.php").write_text("uno\ndue\ntre\nquattro\n")
    ws = Workspace(id=uuid.uuid4(), name="w", root_path=str(tmp_path))
    overlay = {"a.php": "uno\nDUE (collega)\ntre\nquattro\n"}
    diff = "@@ -1,3 +1,3 @@\n uno\n-due\n+due (cli)\n tre"
    async with sessionmaker() as session:
        session.add(ws)
        await session.flush()
        proposal = await propose_patch(session, ws, None, "a.php", diff, "fix", overlay=overlay)
    assert proposal.new_content == "uno\ndue (cli)\ntre\nquattro\n"
    assert proposal.base_sha256 == sha256_text("uno\ndue\ntre\nquattro\n")
    assert "scritta sul file originale" in proposal.explanation


def test_a_first_line_copied_without_indent_does_not_shift_the_others() -> None:
    """Visto dal vivo: l'escape dei meta in action.php con 9 righe su 10 spostate di 24 spazi."""
    pad = " " * 24
    meta = ["data_from", "data_to", "h_from"]
    content = "if ($order) {\n" + "".join(
        f"{pad}echo get_post_meta( $order->id, '{m}', true );\n" for m in meta
    ) + "}\n"  # fmt: skip
    # Il modello: prima riga senza spazi (incollata dopo il numero di riga), le altre a 26.
    old = "\n".join(
        ("" if i == 0 else " " * 26) + f"echo get_post_meta( $order->id, '{m}', true );"
        for i, m in enumerate(meta)
    )
    new = old.replace("get_post_meta(", "esc_html( get_post_meta(").replace(" );", " ) );")
    fixed = replace_once(content, old, new)
    assert [line[: len(pad) + 4] for line in fixed.splitlines()[1:4]] == [pad + "echo"] * 3


def test_an_edit_that_repeats_a_line_it_should_keep_is_refused() -> None:
    nonce = "<?php wp_nonce_field('italyparking', 'italyparking'); ?>"
    content = f'<form>\n  <input name="a" />\n  {nonce}\n</form>\n'
    with pytest.raises(ProposalError, match="ripete una riga che c'è già"):
        replace_once(content, f"  {nonce}", f"  {nonce}  {nonce}")
    # Aggiungere una riga nuova accanto a una esistente va bene.
    ok = replace_once(content, f"  {nonce}", f'  {nonce}\n  <input name="b" />')
    assert ok.count(nonce) == 1 and 'name="b"' in ok
    with pytest.raises(ProposalError, match="ripete una riga che c'è già"):
        replace_once(content, f"  {nonce}", f"  {nonce}\n\n  {nonce}")


def test_a_line_repeated_on_purpose_is_accepted() -> None:
    """Visto nel confronto: la versione in due passate rifiutata fino a fermare il lavoro."""
    old = "def f(letture):\n    for lettura in letture:\n        lenta(lettura)\n"
    new = (
        "def f(letture):\n    for lettura in letture:\n        prepara(lettura)\n"
        "    for lettura in letture:\n        usa(lettura)\n"
    )
    assert replace_once(old, old, new) == new
    assert replace_lines(old, "def f(letture):", new, 1, 3).count("for lettura in") == 2


def test_the_same_definition_twice_is_refused_only_in_the_same_block() -> None:
    old = "class A:\n    def __init__(self) -> None:\n        self.a = 1\n"
    other = old.replace("class A", "class B")
    assert replace_once(old, old, old + "\n\n" + other).count("__init__") == 2
    twice = old + "\n    def __init__(self) -> None:\n        self.a = 2\n"
    with pytest.raises(ProposalError, match="ripete una riga che c'è già"):
        replace_once(old, old, twice)


def test_replace_lines_needs_only_the_line_numbers() -> None:
    fixed = replace_lines(
        SERVICE,
        "return roundCents(subtotal - vat);",
        "    return roundCents(subtotal + vat);",
        4,
        4,
    )
    assert fixed == SERVICE.replace("subtotal - vat", "subtotal + vat")
    # Più righe, copiate coi numeri di read_file; e cancellazione.
    two = replace_lines(SERVICE, "    3  const vat = subtotal * this.vatRate;",
                        "    3      const vat = 0;\n    4      return vat;", 3, 4)  # fmt: skip
    assert "    const vat = 0;\n    return vat;\n  }" in two
    assert "vatRate" not in replace_lines(SERVICE, "const vat = subtotal * this.vatRate;", "", 3, 3)
    # I fine riga di Windows restano.
    assert replace_lines("a\r\nb\r\n", "b", "c\n", 2, 2) == "a\r\nc\r\n"


def test_replace_lines_refuses_stale_or_wrong_numbers() -> None:
    with pytest.raises(ProposalError, match="Quella riga è alla 4"):
        replace_lines(SERVICE, "return roundCents(subtotal - vat);", "x", 3, 3)
    with pytest.raises(ProposalError, match="che ha 6 righe"):
        replace_lines(SERVICE, "}", "}", 6, 9)
    with pytest.raises(ProposalError, match="copia la riga 4"):
        replace_lines(SERVICE, "", "x", 4, 4)


async def test_withdraw_takes_back_only_the_last_pending_change(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace
) -> None:
    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()
        overlay: dict[str, str] = {}
        first = await propose_edit(session, workspace, None, "src/budget.ts", "a - b", "a + b")
        overlay[first.path] = first.new_content
        second = await propose_edit(
            session, workspace, None, "src/budget.ts", "a + b", "a * b", overlay=overlay
        )
        overlay[second.path] = second.new_content

        # Lo ritira un collega (altra conversazione): al tavolo il file in sospeso è di tutti.
        taken = await withdraw_last(
            session, workspace, uuid.uuid4(), "src/budget.ts", overlay=overlay
        )
        assert taken.id == second.id and second.status == "rejected"
        assert overlay == {"src/budget.ts": first.new_content} and first.status == "pending"

        await withdraw_last(session, workspace, None, "src/budget.ts", overlay=overlay)
        assert overlay == {} and first.status == "rejected"
        with pytest.raises(ProposalError, match="da ritirare"):
            await withdraw_last(session, workspace, None, "src/budget.ts", overlay=overlay)


async def test_a_cli_agent_rewrites_a_pending_file_from_scratch(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    """Visto nel benchmark: «RITIRA» toglieva solo l'ultima di due modifiche e il file riscritto,
    giusto, veniva rifiutato perché «un collega l'ha già proposto»."""
    async with sessionmaker() as session:
        session.add(workspace)
        conversation = Conversation(title="t", model="m", kind="team")
        session.add(conversation)
        await session.flush()
        made = await propose_create(session, workspace, conversation.id, "test/a.ts", "uno\n")
        overlay = {made.path: made.new_content}
        edit = await propose_edit(
            session, workspace, conversation.id, "test/a.ts", "uno", "due", overlay=overlay
        )
        overlay[edit.path] = edit.new_content
        await session.commit()
    tools = [registry()[name].schema() for name in ("propose_edit", "withdraw_edit")]
    prepared = PreparedChat(
        conversation.id, [], False, [], tools=tools, workspace_id=workspace.id,
        workspace_root=str(tmp_path), overlay=overlay,
    )  # fmt: skip
    answer = (
        "RITIRA: test/a.ts\n\n```diff\n--- /dev/null\n+++ b/test/a.ts\n@@ -0,0 +1 @@\n+tre\n```\n"
    )
    [_ async for _ in _cli_patches(sessionmaker, prepared, "@claude-code/x", answer)]
    assert overlay == {"test/a.ts": "tre\n"}


async def test_a_cli_agent_withdraws_pending_changes_from_its_answer(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace, tmp_path: Path
) -> None:
    """Visto nel benchmark: il revisore chiedeva di togliere un file di test doppione e Claude
    Code, in sola lettura, poteva solo scrivere il diff che lo cancella, ignorato."""
    async with sessionmaker() as session:
        session.add(workspace)
        conversation = Conversation(title="t", model="m", kind="team")
        session.add(conversation)
        await session.flush()
        extra = await propose_create(session, workspace, conversation.id, "test/a.ts", "uno\n")
        edit = await propose_edit(
            session, workspace, conversation.id, "src/budget.ts", "a - b", "a + b"
        )
        await session.commit()
    overlay = {extra.path: extra.new_content, edit.path: edit.new_content}
    tools = [registry()[name].schema() for name in ("propose_edit", "withdraw_edit")]
    prepared = PreparedChat(
        conversation.id, [], False, [], tools=tools, workspace_id=workspace.id,
        workspace_root=str(tmp_path), overlay=overlay,
    )  # fmt: skip
    answer = (
        "```diff\n--- a/test/a.ts\n+++ /dev/null\n@@ -1 +0,0 @@\n-uno\n```\n"
        # Un file vero non si cancella: il diff si ignora, come prima.
        "```diff\n--- a/src/budget.ts\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n```\n"
    )
    [_ async for _ in _cli_patches(sessionmaker, prepared, "@claude-code/x", answer)]
    assert overlay == {"src/budget.ts": edit.new_content}

    [_ async for _ in _cli_patches(sessionmaker, prepared, "m", "**RITIRA:** `src/budget.ts`")]
    assert overlay == {}
    async with sessionmaker() as session:
        for proposal in (extra, edit):
            row = await session.get(EditProposal, proposal.id)
            assert row is not None and row.status == "rejected"


async def test_withdrawals_asked_by_a_review_are_done_for_the_author(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace
) -> None:
    """Nelle correzioni chi scrive lavora in scrittura ibrida e non può chiamare lo strumento:
    le righe «RITIRA:» della revisione le esegue il sistema, anche più volte sullo stesso file."""
    from app.services.proposals import withdraw_requested

    async with sessionmaker() as session:
        session.add(workspace)
        await session.flush()
        overlay: dict[str, str] = {}
        for old, new in (("a - b", "a + b"), ("a + b", "a * b"), ("a * b", "a / b")):
            proposal = await propose_edit(
                session, workspace, None, "src/budget.ts", old, new, overlay=overlay
            )
            overlay[proposal.path] = proposal.new_content
        extra = await propose_create(session, workspace, None, "test/a.ts", "uno\n")
        overlay[extra.path] = extra.new_content

        feedback = (
            "Da correggere. Nessun `RITIRA:` qui.\n3. **Nessun RITIRA:** nel mezzo di una frase.\n"
            "RITIRA: src/budget.ts\n- RITIRA: ./src/budget.ts\n"
            "```diff\n--- a/test/a.ts\n+++ /dev/null\n@@ -1 +0,0 @@\n-uno\n```\n"
            "RITIRA: src/non-esiste.ts\n"
        )
        taken = await withdraw_requested(session, workspace, overlay, feedback)
        assert len(taken) == 3 and {p.status for p in taken} == {"rejected"}
        assert set(overlay) == {"src/budget.ts"}  # la prima modifica resta, il file creato no
        assert overlay["src/budget.ts"].count("a + b") == 1


async def test_whoever_rewrites_their_own_new_file_does_not_have_to_withdraw_it(
    sessionmaker: async_sessionmaker[AsyncSession], workspace: Workspace
) -> None:
    async with sessionmaker() as session:
        session.add(workspace)
        me, colleague = (Conversation(title="t", model="m", kind="team") for _ in range(2))
        session.add_all([me, colleague])
        await session.flush()
        overlay: dict[str, str] = {}
        first = await propose_create(session, workspace, me.id, "a.py", "uno\n", overlay=overlay)
        overlay["a.py"] = first.new_content
        edit = await propose_edit(session, workspace, me.id, "a.py", "uno", "due", overlay=overlay)
        overlay["a.py"] = edit.new_content
        again = await propose_create(session, workspace, me.id, "a.py", "tre\n", overlay=overlay)
        overlay["a.py"] = again.new_content
        assert [first.status, edit.status, again.status] == ["rejected", "rejected", "pending"]

        # Il lavoro di un collega non si sostituisce, nemmeno se ha solo ritoccato il mio file.
        with pytest.raises(ProposalError, match="collega"):
            await propose_create(session, workspace, colleague.id, "a.py", "x\n", overlay=overlay)
        theirs = await propose_edit(
            session, workspace, colleague.id, "a.py", "tre", "quattro", overlay=overlay
        )
        overlay["a.py"] = theirs.new_content
        with pytest.raises(ProposalError, match="collega"):
            await propose_create(session, workspace, me.id, "a.py", "x\n", overlay=overlay)
        assert again.status == theirs.status == "pending"


def test_the_model_sees_the_file_after_its_change() -> None:
    from app.tools.workspace_tools import SHOWN_LINES, _after_edit

    before = "a\nb\nc\nd\ne\nf\n"
    shown = _after_edit(before, "a\nb\nc\nX\nY\ne\nf\n")
    assert shown == (
        "ora le righe 2-7 sono\n    2  b\n    3  c\n    4  X\n    5  Y\n    6  e\n    7  f"
    )
    assert "    3  d" in _after_edit(before, "a\nb\nd\ne\nf\n")  # riga tolta
    long = _after_edit("a\n", "a\n" + "x\n" * 200)
    assert len(long.splitlines()) == SHOWN_LINES + 2 and "altre 161 righe" in long


LADDER = """def allowed(ladder, excluded):
    \"\"\"La scala senza gli esclusi.\"\"\"
    return [r for r in ladder if r.model not in excluded]
"""


async def test_plus_signs_copied_from_a_diff_do_not_end_up_in_the_file(
    sessionmaker: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """Visto dal vivo (gpt-oss:20b): correzione giusta, rovinata dai «+» e dal rientro perso."""
    (tmp_path / "policy.py").write_text(LADDER)
    ws = Workspace(name="t", root_path=str(tmp_path))
    async with sessionmaker() as session:
        session.add(ws)
        await session.flush()
        proposal = await propose_edit(
            session, ws, None, "policy.py",
            "return [r for r in ladder if r.model not in excluded]",
            "# Se non resta nessuno vale la scala intera\n"
            "+left = [r for r in ladder if r.model not in excluded]\n+return left or ladder",
            lines=(3, 3),
        )  # fmt: skip
    assert proposal.new_content == LADDER.replace(
        "    return [r for r in ladder if r.model not in excluded]",
        "    # Se non resta nessuno vale la scala intera\n"
        "    left = [r for r in ladder if r.model not in excluded]\n    return left or ladder",
    )


def test_a_whole_diff_in_new_text_keeps_only_the_new_lines() -> None:
    clean = without_diff_marks
    assert clean("a.py", "x = 1\ny = 2\n", "-x = 1\n+x = 3\ny = 2") == "x = 3\ny = 2"
    assert clean("a.py", "    x = 1\n", "+    x = 3") == "    x = 3"


def test_plus_signs_that_belong_to_the_text_stay() -> None:
    clean = without_diff_marks
    assert clean("a.js", "const a = b;\n", "const a = b\n+ c;") == "const a = b\n+ c;"
    assert clean("a.md", "Elenco\n", "+uno\n+due") == "+uno\n+due"
    assert clean("a.py", 'T = """\n+uno\n"""\n', "+due") == "+due"  # il file ne ha già
    assert clean("a.py", "x = 1\n", "- x = 1") == "- x = 1"  # senza «+» non è un diff


LEVEL = """def level(task):
    left = days(task)
    if left < 0:
        return 0
    if left <= SOON_DAYS:
        return min(base, max(1, base - 1))
    return base


def label(task):
    return ""
"""


def test_replace_lines_with_a_short_range_does_not_leave_lines_twice() -> None:
    old = "\n".join(LEVEL.split("\n")[2:7])
    new = old.replace("< 0", "<= 0", 1)
    expected = LEVEL.replace("left < 0", "left <= 0")
    # old_text è il blocco intero: vale quello, anche se end_line si ferma prima.
    assert replace_lines(LEVEL, old, new, 3, 5) == expected
    # Solo la prima riga: non si indovina, si dice qual è la riga giusta.
    with pytest.raises(ProposalError, match="end_line=7"):
        replace_lines(LEVEL, "    if left < 0:", new, 3, 5)
    assert replace_lines(LEVEL, "    if left < 0:", new, 3, 7) == expected


def test_replace_lines_accepts_short_or_already_repeated_lines_after_the_range() -> None:
    js = "f(() => {\n  a();\n});\ng(() => {\n  b();\n});\n"
    assert "c();\n});" in replace_lines(js, "  a();", "  a();\n});\nh(() => {\n  c();\n});", 2, 2)
    twice = "same_long_line_here()\nsame_long_line_here()\n"
    changed = replace_lines(twice, "same_long_line_here()", "first()\nsame_long_line_here()", 1, 1)
    assert changed == "first()\n" + twice


@pytest.mark.parametrize(
    ("new", "expected"),
    [
        ("if x:\n    go()", "    if x:\n        go()\n"),  # tutto senza il rientro
        ("if x:\n        go()", "    if x:\n        go()\n"),  # solo la prima riga
        ("a = 1\nb = 2", "    a = 1\n    b = 2\n"),
        ("a = 1\n    b = 2", "    a = 1\n    b = 2\n"),
        ("    a = 1", "    a = 1\n"),  # già giusto
    ],
)
def test_replace_lines_restores_the_indent_lost_with_the_first_line(
    new: str, expected: str
) -> None:
    source = "def f():\n    old()\n"
    assert replace_lines(source, "old()", new, 2, 2) == "def f():\n" + expected


def test_line_breaks_written_as_text_become_real_ones() -> None:
    old = "\n".join(LEVEL.split("\n")[2:7])
    new = old.replace("< 0", "<= 0", 1)
    expected = LEVEL.replace("left < 0", "left <= 0")
    fixed = with_real_newlines(LEVEL, old.replace("\n", "\\n"), new.replace("\n", "\\n"))
    assert fixed == (old, new)
    assert replace_once(LEVEL, *fixed) == expected
    assert replace_lines(LEVEL, *fixed, 3, 7) == expected
    # new_text con gli a capo giusti: si corregge solo old_text.
    assert with_real_newlines(LEVEL, old.replace("\n", "\\n"), new) == (old, new)


def test_line_breaks_inside_strings_survive() -> None:
    source = 'def f(x):\n    y = "\\n".join(x)\n    return y\n'
    old, new = source.rstrip("\n"), source.rstrip("\n").replace("return y", "return y.strip()")

    def escaped(text: str) -> str:
        return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')

    assert with_real_newlines(source, escaped(old), escaped(new)) == (old, new)
    # Il «\\n» della stringa non si distingue dagli a capo: meglio il rifiuto di un file rotto.
    plain = "def f(x):\\n    return x"
    unsure = 'def f(x):\\n    return "\\n".join(x)'
    file = "def f(x):\n    return x\n"
    assert with_real_newlines(file, plain, unsure) == (plain, unsure)


def test_a_backslash_n_that_belongs_to_the_file_stays() -> None:
    source = 'print("a\\nb")\n'
    same = ('print("a\\nb")', 'print("a\\nc")')
    assert with_real_newlines(source, *same) == same
    missing = ("uno\\ndue", "tre")
    assert with_real_newlines(source, *missing) == missing


async def test_an_edit_with_line_breaks_written_as_text_is_accepted(
    sessionmaker: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    (tmp_path / "a.py").write_text(LEVEL)
    async with sessionmaker() as session:
        workspace = Workspace(name="t", root_path=str(tmp_path))
        session.add(workspace)
        await session.flush()
        proposal = await propose_edit(
            session, workspace, None, "a.py",
            "    if left < 0:\\n        return 0", "    if left <= 0:\\n        return 0",
        )  # fmt: skip
    assert proposal.new_content == LEVEL.replace("left < 0", "left <= 0")


def test_replace_lines_removes_the_extra_indent_of_a_whole_block() -> None:
    """Visto dal vivo: blocco giusto, ma otto spazi più a destra del file."""
    old = "\n".join(LEVEL.split("\n")[2:7])
    wide = "\n".join(" " * 8 + line for line in old.split("\n"))
    changed = replace_lines(LEVEL, wide, wide.replace("< 0", "<= 0", 1), 3, 7)
    assert changed == LEVEL.replace("left < 0", "left <= 0")
    # Solo la prima riga è fuori posto: non si spostano le altre.
    mixed = "        a = 1\n    b = 2"
    assert replace_lines("    old()\n", "        old()", mixed, 1, 1) == mixed + "\n"
