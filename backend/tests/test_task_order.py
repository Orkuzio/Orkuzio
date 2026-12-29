"""Priorità e scadenza: in che ordine fare le attività."""

from datetime import date, timedelta

import httpx

from app.db.models import Task, utcnow
from app.services import task_order

TODAY = date(2026, 12, 11)


def task(title: str, priority: str = "normal", days: int | None = None) -> Task:
    due = None if days is None else TODAY + timedelta(days=days)
    return Task(title=title, priority=priority, due_on=due, created_at=utcnow())


def test_a_close_deadline_moves_a_task_up() -> None:
    tasks = [
        task("bassa", "low"),
        task("normale"),
        task("alta", "high"),
        task("bassa ma scaduta", "low", -2),
        task("critica", "critical"),
        task("normale tra due giorni", days=2),
        task("normale il mese prossimo", days=30),
    ]
    assert [t.title for t in task_order.in_order(tasks, TODAY)] == [
        "bassa ma scaduta",
        "critica",
        "normale tra due giorni",
        "alta",
        "normale il mese prossimo",
        "normale",
        "bassa",
    ]
    assert task_order.due_label(tasks[3], TODAY) == "scaduta da 2 giorni"


async def test_priority_and_deadline_are_saved_and_shown(client: httpx.AsyncClient) -> None:
    await client.post("/tasks", json={"title": "Quando capita", "priority": "low"})
    created = await client.post(
        "/tasks", json={"title": "Rinnovare il certificato", "due_on": date.today().isoformat()}
    )
    assert created.json()["due_label"] == "scade oggi"
    listed = (await client.get("/tasks")).json()
    assert [t["title"] for t in listed] == ["Rinnovare il certificato", "Quando capita"]

    # In Dashboard c'è solo quella urgente.
    alerts = (await client.get("/dashboard/alerts")).json()
    assert [(a["kind"], a["title"]) for a in alerts] == [("task", "Rinnovare il certificato")]

    # Una modifica che non nomina la scadenza la lascia; null la toglie.
    url = f"/tasks/{created.json()['id']}"
    assert (await client.patch(url, json={"priority": "high"})).json()["due_on"]
    assert (await client.patch(url, json={"due_on": None})).json()["due_on"] is None
    assert (await client.get("/dashboard/alerts")).json() == []
