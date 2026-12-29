"""Divisione dei file in pezzi da indicizzare.

- Codice: una funzione o classe per pezzo (tree-sitter); le classi grandi si dividono nei loro
  metodi; le righe tra una definizione e l'altra (import, costanti) diventano pezzi a parte.
- Markdown: una sezione per pezzo (titoli #).
- Il resto, o se il parser non è disponibile: finestre di righe con un po' di sovrapposizione.

Ogni pezzo ricorda righe e simbolo, così una risposta può citare `file:riga`.
"""

import logging
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

log = logging.getLogger(__name__)

MAX_CHUNK_CHARS = 2_400
MIN_CHUNK_CHARS = 80
WINDOW_LINES = 60
WINDOW_OVERLAP = 10

LANGUAGES = {
    ".py": "python", ".ts": "typescript", ".tsx": "tsx", ".js": "javascript",
    ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".java": "java",
    ".kt": "kotlin", ".go": "go", ".rs": "rust", ".rb": "ruby", ".php": "php", ".cs": "csharp",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".swift": "swift", ".dart": "dart",
    ".scala": "scala", ".lua": "lua", ".sh": "bash", ".vue": "vue", ".svelte": "svelte",
}  # fmt: skip
TEXT_EXTENSIONS = {
    ".md", ".mdx", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
    ".example", ".sql", ".graphql", ".html", ".css", ".scss", ".xml", ".csv", ".gradle",
    ".properties",
}  # fmt: skip
INDEXABLE_NAMES = {"Dockerfile", "Makefile", "README", "LICENSE", "Gemfile", "Procfile"}
# File generati o enormi che non aiutano a rispondere.
SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "uv.lock",
              "poetry.lock", "Cargo.lock", "composer.lock", "go.sum"}  # fmt: skip
MAX_FILE_BYTES = 400_000

# Nodi che sono "definizioni": un pezzo ciascuno.
DEFINITION_TYPES = {
    "function_definition", "class_definition", "decorated_definition",  # python
    "function_declaration", "class_declaration", "method_definition", "interface_declaration",
    "type_alias_declaration", "enum_declaration", "abstract_class_declaration",  # ts/js/java
    "method_declaration", "constructor_declaration", "record_declaration",  # java/c#
    "function_item", "impl_item", "struct_item", "enum_item", "trait_item", "mod_item",  # rust
    "type_declaration", "function_definition_statement",  # go, lua
    "class", "method", "module",  # ruby
    "object_declaration",  # kotlin
}  # fmt: skip
# Contenitori di cui si entra nei figli quando sono troppo grandi.
CONTAINER_BODIES = {"block", "class_body", "declaration_list", "body_statement", "class_block",
                    "statement_block", "enum_body", "interface_body"}  # fmt: skip


@dataclass(frozen=True)
class CodeChunk:
    start_line: int  # da 1
    end_line: int
    text: str
    symbol: str | None = None
    kind: str = "code"  # code | section | text


def language_of(path: str) -> str | None:
    return LANGUAGES.get(PurePosixPath(path).suffix.lower())


# File che possono contenere segreti: mai nell'indice (né quindi nei prompt).
SECRET_NAMES = re.compile(
    r"(^\.env($|\.(?!example$))|secret|credential|password|token|private[-_]?key|id_rsa|"
    r"\.(pem|key|p12|pfx|keystore|jks|crt|cer)$)",
    re.I,
)


def is_indexable(path: str, size: int) -> bool:
    name = PurePosixPath(path).name
    if name in SKIP_NAMES or size > MAX_FILE_BYTES or name.endswith((".min.js", ".map")):
        return False
    # Nei file di codice il nome (es. tokenizer.py) non dice nulla: il filtro vale per gli altri.
    if language_of(path) is None and SECRET_NAMES.search(name):
        return False
    suffix = PurePosixPath(path).suffix.lower()
    return suffix in LANGUAGES or suffix in TEXT_EXTENSIONS or name in INDEXABLE_NAMES


def chunk_file(path: str, text: str) -> list[CodeChunk]:
    if not text.strip():
        return []
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in (".md", ".mdx", ".rst"):
        return _markdown(text)
    language = language_of(path)
    if language:
        try:
            chunks = _code(text, language)
            if chunks:
                return chunks
        except Exception as exc:  # noqa: BLE001 — grammatica mancante o file strano: finestre
            log.debug("tree-sitter non disponibile per %s: %s", path, exc)
    return _windows(text.splitlines(), 1, kind="text" if not language else "code")


# --- finestre di righe ---------------------------------------------------------------------


def _windows(
    lines: list[str], first_line: int, *, kind: str, symbol: str | None = None
) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []
    start = 0
    while start < len(lines):
        end = min(len(lines), start + WINDOW_LINES)
        # Anche una finestra non deve superare MAX_CHUNK_CHARS (righe molto lunghe).
        while end > start + 1 and len("\n".join(lines[start:end])) > MAX_CHUNK_CHARS:
            end -= max(1, (end - start) // 4)
        body = "\n".join(lines[start:end])
        if body.strip():
            chunks.append(CodeChunk(first_line + start, first_line + end - 1,
                                    body[:MAX_CHUNK_CHARS], symbol, kind))  # fmt: skip
        if end >= len(lines):
            break
        start = max(end - WINDOW_OVERLAP, start + 1)
    return chunks


# --- markdown ------------------------------------------------------------------------------

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _markdown(text: str) -> list[CodeChunk]:
    lines = text.splitlines()
    sections: list[tuple[int, int, str | None]] = []
    start, title = 0, None
    in_fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        match = None if in_fence else HEADING.match(line)
        if match and i > start:
            sections.append((start, i, title))
            start = i
        if match:
            title = match.group(2)
    sections.append((start, len(lines), title))
    chunks: list[CodeChunk] = []
    for a, b, heading in sections:
        body = "\n".join(lines[a:b])
        if not body.strip():
            continue
        if len(body) <= MAX_CHUNK_CHARS:
            chunks.append(CodeChunk(a + 1, b, body, heading, "section"))
        else:
            chunks.extend(_windows(lines[a:b], a + 1, kind="section", symbol=heading))
    return _merge_small(chunks)


# --- codice ---------------------------------------------------------------------------------


def _parser(language: str) -> Any:
    from tree_sitter_language_pack import get_parser

    return get_parser(language)  # type: ignore[arg-type]


def _name_of(node: Any) -> str | None:
    named = node.child_by_field_name("name")
    if named is None:
        for child in node.children:
            # export / decorated / const: il nome è in un figlio
            if child.type in DEFINITION_TYPES or child.type in (
                "lexical_declaration",
                "variable_declaration",
            ):
                return _name_of(child)
            if child.type == "variable_declarator":
                named = child.child_by_field_name("name")
                break
    return named.text.decode(errors="replace") if named is not None else None


def _is_definition(node: Any) -> bool:
    if node.type in DEFINITION_TYPES:
        return True
    if node.type in ("export_statement", "lexical_declaration", "variable_declaration"):
        # `export function f`, `const f = () => …`: definizioni anche loro
        text = node.text[:200].decode(errors="replace")
        return (
            any(c.type in DEFINITION_TYPES for c in node.children)
            or "=>" in text
            or ("function" in text)
        )
    return False


def _code(text: str, language: str) -> list[CodeChunk]:
    tree = _parser(language).parse(text.encode())
    lines = text.splitlines()
    chunks = _split_nodes(list(tree.root_node.children), lines, None)
    return _merge_small(chunks)


def _split_nodes(nodes: list[Any], lines: list[str], parent: str | None) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []
    loose: list[Any] = []  # nodi non-definizione consecutivi (import, costanti…)

    def flush() -> None:
        if loose:
            a, b = loose[0].start_point[0], loose[-1].end_point[0]
            chunks.extend(_windows(lines[a : b + 1], a + 1, kind="code", symbol=parent))
            loose.clear()

    for node in nodes:
        if not _is_definition(node):
            loose.append(node)
            continue
        flush()
        a, b = node.start_point[0], node.end_point[0]
        name = _name_of(node)
        symbol = f"{parent}.{name}" if parent and name else (name or parent)
        body = "\n".join(lines[a : b + 1])
        if len(body) <= MAX_CHUNK_CHARS:
            chunks.append(CodeChunk(a + 1, b + 1, body, symbol))
            continue
        inner = _body_children(node)
        if inner:
            # Classe grande: intestazione + un pezzo per metodo.
            first_inner = inner[0].start_point[0]
            if first_inner > a:
                chunks.extend(_windows(lines[a:first_inner], a + 1, kind="code", symbol=symbol))
            chunks.extend(_split_nodes(inner, lines, symbol))
        else:
            chunks.extend(_windows(lines[a : b + 1], a + 1, kind="code", symbol=symbol))
    flush()
    return chunks


def _body_children(node: Any) -> list[Any]:
    for child in node.children:
        if child.type in CONTAINER_BODIES:
            return [c for c in child.children if c.is_named]
        if child.type in DEFINITION_TYPES or child.type == "export_statement":
            found = _body_children(child)
            if found:
                return found
    return []


def _merge_small(chunks: list[CodeChunk]) -> list[CodeChunk]:
    """Pezzi minuscoli (una costante, un titolo vuoto) uniti al successivo se contigui."""
    merged: list[CodeChunk] = []
    for chunk in chunks:
        if (
            merged
            and len(merged[-1].text) < MIN_CHUNK_CHARS
            and chunk.start_line <= merged[-1].end_line + 2
            and len(merged[-1].text) + len(chunk.text) <= MAX_CHUNK_CHARS
        ):
            prev = merged.pop()
            merged.append(CodeChunk(prev.start_line, chunk.end_line,
                                    f"{prev.text}\n{chunk.text}", chunk.symbol or prev.symbol,
                                    chunk.kind))  # fmt: skip
        else:
            merged.append(chunk)
    return merged
