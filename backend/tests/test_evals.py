"""Valutazione del context engine nei test: se una modifica peggiora la ricerca, fallisce."""

import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.evals import load_all_cases, load_cases, private_cases_path, run_cases
from app.indexer.service import get_indexer
from app.memory.service import get_memory

FILES = {
    "src/money.ts": (
        "export function roundCents(value: number): number {\n  return Math.round(value);\n}\n"
    ),
    "src/budget.ts": (
        "import { roundCents } from './money';\n\n"
        "export function totalWithVat(subtotal: number, vat: number) {\n"
        "  return roundCents(subtotal + vat);\n}\n"
    ),
    "src/rate.ts": (
        "/** Tasso orario: quanti minuti di vita costa un euro. */\n"
        "export const minutesPerEuro = (hourlyCents: number) => 6000 / hourlyCents;\n"
    ),
    "README.md": "# Salvadanaio\n\nApp che converte le spese in minuti di vita.\n",
}


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "salvadanaio"
    for rel, text in FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    settings.workspace_roots = [str(tmp_path)]
    return root


async def test_context_engine_finds_the_expected_answers(
    client: httpx.AsyncClient, project: Path, tmp_path: Path
) -> None:
    ws = (
        await client.post("/workspaces", json={"name": "salvadanaio", "root_path": str(project)})
    ).json()
    await client.post(f"/workspaces/{ws['id']}/index?wait=true")
    await client.post(
        "/memory/facts",
        json={
            "kind": "solution",
            "workspace_id": ws["id"],
            "content": "Nel salvadanaio il totale con IVA si calcola "
            "con roundCents(subtotal + vat).",
        },
    )
    cases = [
        {
            "workspace": "salvadanaio",
            "question": "dove si arrotondano i centesimi",
            "expect_files": ["src/money.ts"],
        },
        {
            "workspace": "salvadanaio",
            "question": "totale con IVA",
            "expect_files": ["src/budget.ts"],
        },
        {
            "workspace": "salvadanaio",
            "question": "quanti minuti costa un euro",
            "expect_files": ["src/rate.ts"],
        },
        {
            "workspace": "salvadanaio",
            "question": "come si calcola il totale con IVA nel salvadanaio",
            "expect_facts": ["subtotal + vat"],
        },
        {"workspace": "inesistente", "question": "x", "expect_files": ["a"]},
    ]
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(cases))
    sessionmaker = client._transport.app.dependency_overrides  # type: ignore[attr-defined]  # noqa: SLF001
    from app.db.session import get_sessionmaker

    report = await run_cases(
        load_cases(path), sessionmaker[get_sessionmaker](), get_indexer(), get_memory()
    )
    scored = [c for c in report.cases if c.error is None]
    assert [c.hit for c in scored] == [True, True, True, True]
    assert report.hit_rate == 1 and report.mrr > 0.5
    assert "non trovato" in (report.cases[-1].error or "")
    assert report.as_dict()["cases"][0]["hit"] is True


def test_the_users_own_questions_join_the_public_ones(tmp_path: Path) -> None:
    """Le domande sui progetti privati stanno con i dati, non nel repository."""
    public = tmp_path / "cases.json"
    public.write_text(json.dumps([{"question": "demo"}]))
    assert load_all_cases(public) == [{"question": "demo"}]
    private_cases_path().parent.mkdir(parents=True, exist_ok=True)
    private_cases_path().write_text(json.dumps([{"question": "mia"}]))
    assert load_all_cases(public) == [{"question": "demo"}, {"question": "mia"}]


def test_the_public_questions_point_to_files_of_the_demo_project() -> None:
    root = Path(__file__).resolve().parents[2]
    for case in load_cases(root / "evals" / "cases.json"):
        assert case["workspace"] == "energy-demo"
        for file in case["expect_files"]:
            assert (root / "examples" / "energy-demo" / file).is_file(), file
