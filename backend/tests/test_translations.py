"""Gli errori mostrati dall'interfaccia hanno la traduzione (frontend/src/i18n/server.en.json)."""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).parents[2]


def _template(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts, n = [], 0
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            else:
                parts.append(f"{{{n}}}")
                n += 1
        return "".join(parts)
    return None


def test_http_errors_are_translated() -> None:
    known = json.loads((ROOT / "frontend/src/i18n/server.en.json").read_text())
    missing = []
    for path in sorted((ROOT / "backend/app/api").rglob("*.py")):
        for call in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(call, ast.Call) and ast.unparse(call.func) == "HTTPException"):
                continue
            for arg in [*call.args, *(k.value for k in call.keywords if k.arg == "detail")]:
                text = _template(arg)
                if text and " " in text and text not in known:
                    missing.append(f"{path.name}: {text}")
    assert not missing, "aggiungi la traduzione in frontend/src/i18n/server.en.json:\n" + "\n".join(
        missing
    )
