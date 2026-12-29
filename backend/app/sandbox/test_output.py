"""Dall'output dei test, solo ciò che è fallito: nome, atteso, ottenuto, errore.

La fine dell'output non basta: con `node --test` sono i conteggi («# fail 4») e i test falliti
stanno più su. Visto nel benchmark: su 30 esecuzioni fallite il nome del test non arrivava mai a
chi corregge («non sono riuscito a individuare la causa dei 4 test falliti»).
"""

import re

FAILURES_CHARS = 2_400
BLOCK_CHARS = 700
TAIL_LINES = 15
WORK_DIR = re.compile(r"(?:file://)?/work/")  # la cartella del progetto nella sandbox
NOT_OK = re.compile(r"^\s*not ok \d+(?: - (?P<name>.*))?$")
EXPECTED_FAILURE = re.compile(r"#\s*(?:TODO|SKIP)\b", re.I)
LOCATION = re.compile(r"^\s*location: '(?P<path>.+?):\d+:\d+'$")
# Campi del blocco TAP che non dicono perché il test è fallito.
NOISE = re.compile(
    r"^\s*(?:duration_ms|type|failureType|code|signal|exitCode|operator|name|stack):"
)
TAP_ERROR = re.compile(r"^#\s+(?:\w+: )*\w*Error\b.*")
FAIL_MARK = re.compile(
    r"[✖✕✗×●]|\bnot ok\b|\bFAIL(?:ED|URE)?\b|\bKO\b|\w*Error\b|\bFatal\b|\bAssertion", re.I
)


def _tap_blocks(lines: list[str]) -> list[tuple[str, str, str]]:
    """(nome, file, testo) di ogni test fallito."""
    out: list[tuple[str, str, str]] = []
    i = 0
    while i < len(lines):
        match = NOT_OK.match(lines[i])
        i += 1
        if match is None or EXPECTED_FAILURE.search(lines[i - 1]):
            continue
        kept, path, skipping = [lines[i - 1].strip()], "", None
        if i < len(lines) and lines[i].strip() == "---":
            i += 1
            while i < len(lines) and lines[i].strip() != "...":
                line = lines[i]
                i += 1
                indent = len(line) - len(line.lstrip())
                if skipping is not None and (not line.strip() or indent > skipping):
                    continue  # righe sotto un campo tolto (la traccia dello stack)
                skipping = None
                if NOISE.match(line):
                    skipping = indent
                    continue
                if location := LOCATION.match(line):
                    path = location.group("path")
                if line.strip():
                    kept.append(line)
        out.append((match.group("name") or "", path, "\n".join(kept)[:BLOCK_CHARS]))
    return out


def _tap_errors(lines: list[str]) -> list[str]:
    """Errori che impediscono al file di partire (sintassi, import), con le righe che li
    precedono: `node --test` li scrive come commenti, fuori dal blocco del test."""
    out: list[str] = []
    for i, line in enumerate(lines):
        if TAP_ERROR.match(line):
            before = lines[max(0, i - 4) : i]
            context = [x for x in before if x.startswith("#") and not x.startswith("# Subtest")]
            text = "\n".join([*context, line])[:BLOCK_CHARS]
            if text not in out:  # lo stesso errore si ripete per ogni file di test
                out.append(text)
    return out


def _marked(lines: list[str]) -> str:
    """Altri formati: le righe attorno a ogni segno di errore e la fine."""
    keep: set[int] = set()
    for i, line in enumerate(lines):
        if FAIL_MARK.search(line):
            keep.update(range(max(0, i - 1), min(len(lines), i + 4)))
    if not keep:
        return "\n".join(lines[-TAIL_LINES:])[-FAILURES_CHARS:]
    text = "\n".join(lines[i] for i in sorted(keep))[:FAILURES_CHARS]
    tail = "\n".join(lines[i] for i in range(max(0, len(lines) - 3), len(lines)) if i not in keep)
    return f"{text}\n{tail}".strip()


def failures(output: str) -> str:
    """Le parti dell'output che spiegano i fallimenti, entro `FAILURES_CHARS`."""
    lines = WORK_DIR.sub("", output).strip().splitlines()
    blocks = _tap_blocks(lines)
    if not blocks:
        return _marked(lines)
    parts: list[str] = []
    left_out: list[str] = []
    size = 0
    pieces = [("", text) for text in _tap_errors(lines)] + [(n, text) for n, _, text in blocks]
    for name, text in pieces:
        if size + len(text) > FAILURES_CHARS:
            left_out.append(name or text.splitlines()[-1])
            continue
        parts.append(text)
        size += len(text)
    if left_out:
        parts.append(f"… e altri {len(left_out)}: " + "; ".join(left_out)[:400])
    return "\n".join(parts)


def failing_files(output: str) -> list[str]:
    """File dei test falliti, relativi al progetto (solo dove l'output lo dice)."""
    blocks = _tap_blocks(WORK_DIR.sub("", output).splitlines())
    return sorted({path for _, path, _ in blocks if path})
