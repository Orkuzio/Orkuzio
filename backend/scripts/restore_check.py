"""Controlli di una prova di ripristino (usato da scripts/restore-test.sh).

Su un database e un Qdrant *ripristinati* (container separati, mai quelli in uso):
- righe per tabella e punti per collezione confrontati con quelli annotati dal backup;
- versione delle migrazioni;
- i segreti cifrati nel database (chiavi API dei provider, token dei server MCP e delle forge,
  chiavi dei servizi web) si decifrano con la `secret.key` ripristinata. I valori non vengono
  mai stampati: solo quanti si decifrano.

Uscita: 0 se tutto torna, 1 se qualcosa non va. Il risultato va anche in JSON (`--report`).

Uso (dalla cartella backend):
    .venv/bin/python -m scripts.restore_check --db postgresql+asyncpg://… --data /tmp/x/data \\
        --qdrant http://127.0.0.1:6399 --expected backups/<data>/counts.json --report out.json
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def _encrypted_values(value: Any, key: str = "") -> list[str]:
    """Valori cifrati dentro un JSON: le chiavi che finiscono con «_encrypted»."""
    found: list[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            found += _encrypted_values(v, k)
    elif isinstance(value, list):
        for v in value:
            found += _encrypted_values(v, key)
    elif isinstance(value, str) and value and key.endswith("_encrypted"):
        found.append(value)
    return found


async def check(db_url: str, qdrant_url: str, expected: dict[str, Any]) -> dict[str, Any]:
    from cryptography.fernet import Fernet, InvalidToken

    report: dict[str, Any] = {"ok": True, "problems": [], "warnings": []}
    engine = create_async_engine(db_url)
    async with engine.connect() as conn:
        tables = [
            r[0]
            for r in await conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                )
            )
        ]
        counts = {}
        for table in sorted(tables):
            counts[table] = (await conn.execute(text(f'SELECT count(*) FROM "{table}"'))).scalar()
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
        tokens: list[str] = []
        tokens += [
            r[0]
            for r in await conn.execute(
                text("SELECT api_key_encrypted FROM providers WHERE api_key_encrypted <> ''")
            )
            if r[0]
        ]
        tokens += [
            r[0] for r in await conn.execute(text("SELECT secrets FROM mcp_servers")) if r[0]
        ]
        for (settings,) in await conn.execute(text("SELECT settings FROM workspaces")):
            tokens += _encrypted_values(
                json.loads(settings) if isinstance(settings, str) else settings
            )
        for (value,) in await conn.execute(text("SELECT value FROM app_settings")):
            tokens += _encrypted_values(json.loads(value) if isinstance(value, str) else value)
    await engine.dispose()
    report["tables"] = counts
    report["alembic_version"] = version

    # Righe: il backup le conta subito prima del dump, quindi qualche differenza è possibile se
    # l'app lavorava in quel momento; una tabella vuota che non doveva esserlo è un errore.
    for table, want in (expected.get("tables") or {}).items():
        got = counts.get(table)
        if got is None:
            report["problems"].append(f"table {table} missing")
        elif want and not got:
            report["problems"].append(f"table {table} empty ({want} rows expected)")
        elif got != want:
            report["warnings"].append(f"{table}: {got} rows ({want} at the backup)")
    if expected.get("alembic_version") and expected["alembic_version"] != version:
        report["problems"].append(
            f"migrations version {version} ({expected['alembic_version']} at the backup)"
        )

    # Segreti: con la chiave ripristinata devono decifrarsi tutti.
    key_path = Path(os.environ["AIORCH_DATA_DIR"]) / "secret.key"
    report["secrets"] = {"total": len(tokens), "ok": 0}
    if tokens and not key_path.is_file():
        report["problems"].append("secret.key missing from the backup: secrets cannot be recovered")
    elif tokens:
        fernet = Fernet(key_path.read_bytes().strip())
        for token in tokens:
            try:
                fernet.decrypt(token.encode())
                report["secrets"]["ok"] += 1
            except InvalidToken:
                pass
        if report["secrets"]["ok"] != len(tokens):
            report["problems"].append(
                f"{len(tokens) - report['secrets']['ok']} of {len(tokens)} secrets cannot be "
                "decrypted with the backup's secret.key"
            )

    # Qdrant: punti per collezione.
    points: dict[str, int] = {}
    async with httpx.AsyncClient(base_url=qdrant_url, timeout=30) as client:
        names = [
            c["name"] for c in (await client.get("/collections")).json()["result"]["collections"]
        ]
        for name in names:
            info = (await client.get(f"/collections/{name}")).json()["result"]
            points[name] = int(info.get("points_count") or 0)
    report["qdrant"] = points
    for name, want in (expected.get("qdrant") or {}).items():
        got = points.get(name)
        if got is None:
            report["problems"].append(f"Qdrant collection {name} missing")
        elif got != want:
            report["problems"].append(f"Qdrant {name}: {got} points ({want} at the backup)")

    report["ok"] = not report["problems"]
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--data", required=True, help="cartella data/ ripristinata")
    parser.add_argument("--qdrant", required=True)
    parser.add_argument("--expected", default="")
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    os.environ["AIORCH_DATA_DIR"] = args.data
    expected = json.loads(Path(args.expected).read_text()) if args.expected else {}
    report = asyncio.run(check(args.db, args.qdrant, expected))
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False))
    for problem in report["problems"]:
        print(f"  ERRORE: {problem}")
    for warning in report["warnings"]:
        print(f"  nota: {warning}")
    secrets = report["secrets"]
    print(
        f"  tabelle {len(report['tables'])}, righe {sum(report['tables'].values())}, "
        f"collezioni Qdrant {len(report['qdrant'])}, punti {sum(report['qdrant'].values())}, "
        f"segreti decifrati {secrets['ok']}/{secrets['total']}, "
        f"migrazioni {report['alembic_version']}"
    )
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
