"""Nomi di codice scritti nella richiesta: riconoscerli e accorgersi quando sono copiati male."""

import ast
import re
from pathlib import Path

# Funzioni con i parametri, classi, costanti, snake_case.
SIGNATURE = re.compile(r"\b([A-Za-z_]\w*)\(([A-Za-z_][\w\s,]*)\)")
_CODE_NAME = re.compile(
    r"\b(?:[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b"
)
_PATH = re.compile(r"[\w./-]*/[\w./-]+|\b[\w-]+\.[a-z]{1,5}\b")
MIN_LENGTH = 6  # sotto, un carattere di differenza è spesso un altro nome


def requested_names(request: str) -> list[str]:
    text = _PATH.sub(" ", request)
    names: list[str] = []
    for match in SIGNATURE.finditer(text):
        params = [p.strip() for p in match.group(2).split(",")]
        if all(re.fullmatch(r"[A-Za-z_]\w*", p) for p in params):
            names += [match.group(1), *params]
    return list(dict.fromkeys(names + _CODE_NAME.findall(text)))


def _one_apart(a: str, b: str) -> bool:
    """Un solo carattere cambiato, aggiunto o tolto."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = next((n for n, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), len(a))
    return a[i + (len(a) == len(b)) :] == b[i + 1 :]


def miscopied(text: str, request: str) -> dict[str, str]:
    """Nomi scritti male in `text` → come sono nella richiesta. Visto dal vivo: criteri con
    «piu_venduta» al posto di «piu_venduti», e la revisione ha fatto rinominare la funzione
    giusta."""
    # Un nome che compare nella richiesta, anche dentro un percorso, è voluto.
    known = [n for n in requested_names(request) if _CODE_NAME.fullmatch(n)]
    wrong: dict[str, str] = {}
    for name in dict.fromkeys(_CODE_NAME.findall(text)):
        if len(name) < MIN_LENGTH or re.search(rf"\b{re.escape(name)}\b", request):
            continue
        close = [n for n in known if _one_apart(name, n)]
        if len(close) == 1:
            wrong[name] = close[0]
    return wrong


def restore_names(text: str, request: str) -> str:
    for wrong, right in miscopied(text, request).items():
        text = re.sub(rf"\b{re.escape(wrong)}\b", right, text)
    return text


def names_note(feedback: str, request: str) -> str:
    """Nota per chi corregge. Il testo di chi revisiona non si riscrive: «rinomina X in Y» può
    essere giusto, e cambiandolo si perderebbe quale dei due è nel codice."""
    wrong = miscopied(feedback, request)
    if not wrong:
        return ""
    pairs = "; ".join(f"`{right}`, non `{bad}`" for bad, right in wrong.items())
    return (
        f"\n\n(Dal sistema: nella richiesta originale il nome è {pairs}. Vale la richiesta: se il "
        "codice usa già quel nome, non rinominarlo.)"
    )


_METHOD = re.compile(r"\b(?:metod[oi]|methods?|class[ei]?|class)\b", re.I)
_TEST_FILE = re.compile(r"(?:^|/)(?:tests?/|test_|conftest)|_test\.py$")
_SENTENCE = re.compile(r"(?<=[.;:!?])\s+|\n+")


def _requested_functions(request: str) -> set[str]:
    """Funzioni chieste con la firma, tranne dove la frase parla di un metodo o di una classe."""
    return {
        match.group(1)
        for sentence in _SENTENCE.split(request)
        if not _METHOD.search(sentence)
        for match in SIGNATURE.finditer(sentence)
    }


def _python_names(source: str) -> tuple[set[str], dict[str, str]] | None:
    """Nomi importabili dal modulo e metodi (nome → classe); None se il file non si legge."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    importable: set[str] = set()
    methods: dict[str, str] = {}

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                if owner:
                    methods.setdefault(child.name, owner)
                else:
                    importable.add(child.name)
            elif isinstance(child, ast.ClassDef):
                if not owner:
                    importable.add(child.name)
                visit(child, child.name)
            elif isinstance(child, ast.alias):
                importable.add(child.asname or child.name)
            elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store) and not owner:
                importable.add(child.id)  # `rimborsa = Rimborsi().rimborsa`
            else:
                visit(child, owner)

    visit(tree, "")
    return importable, methods


def buried_functions(request: str, root: str | None, overlay: dict[str, str] | None) -> list[str]:
    """Funzioni chieste che nei file Python modificati esistono solo come metodi: chi le importa
    come chiesto riceve un errore (visto dal vivo: classe mai chiesta, test scritti sulla classe,
    prove verdi, revisione approvata). Solo Python: altrove un metodo è spesso la forma giusta."""
    wanted = _requested_functions(request)
    if not wanted or not overlay:
        return []
    importable: set[str] = set()
    found: dict[str, str] = {}
    for rel, content in overlay.items():
        if not rel.endswith(".py") or _TEST_FILE.search(rel):
            continue
        if (names := _python_names(content)) is None:
            continue
        importable |= names[0]
        for name in sorted(wanted & names[1].keys()):
            try:
                before = _python_names((Path(root) / rel).read_text()) if root else None
            except (OSError, UnicodeDecodeError):
                before = None  # file nuovo
            if before is None or name not in before[1]:  # se era già un metodo, si parla di quello
                found.setdefault(name, f"{name} (in {rel} è un metodo di {names[1][name]})")
    return [text for name, text in found.items() if name not in importable]


def buried_functions_warning(functions: list[str]) -> str:
    if not functions:
        return ""
    return (
        f"\nATTENZIONE: la richiesta chiede come funzione {', '.join(functions[:6])}. Così non si "
        "può importare e chiamare come chiesto: è DA CORREGGERE, anche se i test passano e se "
        "altre classi del progetto hanno lo stesso stile. Di' di definirla a livello di modulo, "
        "con la firma della richiesta, e di usarla così anche nei test."
    )
