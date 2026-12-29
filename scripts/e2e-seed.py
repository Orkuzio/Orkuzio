"""Dati di prova per i test nel browser: workspace, un tavolo, una chat e un lavoro.

Uso: e2e-seed.py <indirizzo dell'API> <cartella dei progetti di esempio>
"""

import json
import sys
import urllib.request

API, PROJECTS = sys.argv[1], sys.argv[2]


def post(path: str, body: dict) -> str:
    request = urllib.request.Request(
        API + path, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=900) as response:
        return response.read().decode()


with urllib.request.urlopen(f"{API}/setup", timeout=60) as response:
    assert json.load(response)["pending"], "in un'installazione nuova la guida deve essere da fare"
post("/setup/finish", {})  # i test partono dall'app già configurata

names = ("energy-demo", "sandbox-demo")
ids = [
    json.loads(post("/workspaces", {"name": n, "root_path": f"{PROJECTS}/{n}"}))["id"]
    for n in names
]
team = json.loads(post("/teams", {"name": "Prova", "workspace_id": ids[0]}))["id"]
try:
    # Con un modello locale: senza Ollama i test che ne hanno bisogno si saltano.
    post("/chat", {"workspace_id": ids[0], "model": "qwen3:8b", "content": "Rispondi solo: ciao."})
    post("/chat", {"model": "qwen3:8b", "content": "Rispondi solo: ciao."})
    post(f"/teams/{team}/runs", {"request": (
        "Due compiti separati, senza modificare file: un agente riassume che cosa fa il "
        "progetto, poi un altro agente controlla il riassunto leggendo il codice."
    )})  # fmt: skip
except OSError as error:
    print(f"Chat e lavoro di prova non creati: {error}")
