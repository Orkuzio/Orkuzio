"""Togliere un modello dalla scrittura del codice, o dargli un'altra possibilità."""

import httpx

from app.agents.auto import Rung
from app.services import writer_policy
from app.services.team.hybrid import choose_roles

WEAK = "@ollama/mimo:9b"
GOOD = "@ollama/ornith:9b"


def rung(model: str, remote: bool = False) -> Rung:
    return Rung(model, None, remote, frozenset({"completion", "tools"}))


def test_an_excluded_model_does_not_write() -> None:
    ladder = [rung(WEAK), rung(GOOD), rung("claude", remote=True)]
    assert [r.model for r in writer_policy.allowed(ladder, [WEAK])] == [GOOD, "claude"]
    roles = choose_roles(ladder, preferred_writer=WEAK, excluded=[WEAK])
    assert roles is not None and roles.writer.model == GOOD
    # Se non resta nessuno si usa la scala com'è: il lavoro non si ferma.
    assert writer_policy.allowed([rung(WEAK)], [WEAK]) == [rung(WEAK)]


async def test_the_choice_is_saved_and_can_be_undone(client: httpx.AsyncClient) -> None:
    async def send(action: str, model: str = WEAK) -> list[str]:
        response = await client.post("/monitor/writers", json={"model": model, "action": action})
        return response.json()["excluded"]

    assert await send("exclude", f"{WEAK} + ragionamento") == [WEAK]
    assert (await client.get("/monitor/writers")).json() == {"excluded": [WEAK]}
    assert await send("restore") == []
    assert await send("keep") == []
