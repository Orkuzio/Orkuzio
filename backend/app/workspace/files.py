"""Operazioni di sola lettura sui file di un workspace. Funzioni sincrone: chi le usa da async
le esegue con asyncio.to_thread."""

import json
import os
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from app.workspace.sandbox import WorkspacePathError, relative_to_root, resolve_in_workspace

# Usate quando il workspace non è un repository git (altrimenti vale .gitignore).
DEFAULT_IGNORED_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist", "build",
    ".cache", ".idea", ".vscode", "vendor", "coverage", ".pytest_cache", ".ruff_cache",
    ".angular", ".expo", "android", "ios", "target",
}  # fmt: skip
MAX_FILES = 20_000
OVER_LIMIT_FACTOR = 5  # fin dove si contano i file rimasti fuori
MAX_READ_BYTES = 512_000
MAX_SEARCH_FILE_BYTES = 1_000_000


def _git_files(root: Path) -> list[str] | None:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            capture_output=True,
            timeout=20,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    files = [f for f in result.stdout.decode(errors="replace").split("\0") if f]
    # ls-files elenca anche i file cancellati ma non ancora committati.
    return [f for f in files if (root / f).is_file()]


def _gitignore_patterns(root: Path) -> list[str]:
    """Regole del .gitignore alla radice (senza git installato o fuori da un repository).
    Versione semplice: glob, cartelle con «/» finale, ancoraggio con «/» iniziale; le
    negazioni «!» vengono ignorate."""
    try:
        lines = (root / ".gitignore").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [line.strip() for line in lines
            if line.strip() and not line.startswith(("#", "!"))]  # fmt: skip


def _ignored(rel: str, is_dir: bool, patterns: list[str]) -> bool:
    name = rel.rsplit("/", 1)[-1]
    for pattern in patterns:
        if pattern.endswith("/"):
            if not is_dir:
                continue
            pattern = pattern.rstrip("/")
        if pattern.startswith("/"):
            if fnmatch(rel, pattern.lstrip("/")):
                return True
        elif fnmatch(name, pattern) or ("/" in pattern and fnmatch(rel, pattern)):
            return True
    return False


def _walk_files(root: Path, limit: int) -> list[str]:
    """Senza git alla radice (es. una cartella che contiene più progetti): si scende nelle
    cartelle applicando il .gitignore di ciascuna, e i repository git annidati si elencano con
    git, così valgono le loro regole."""
    files: list[str] = []
    rules: dict[Path, list[str]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        rel_dir = here.relative_to(root)
        if rel_dir != Path(".") and (here / ".git").exists():
            nested = _git_files(here)
            if nested is not None:
                files.extend((rel_dir / f).as_posix() for f in nested)
                dirnames[:] = []
                continue
        rules[here] = _gitignore_patterns(here)
        # Regole di questa cartella e di quelle sopra, ognuna relativa alla propria cartella.
        scopes = [(base, pats) for base, pats in rules.items()
                  if pats and (base == here or base in here.parents)]  # fmt: skip

        def ignored(path: Path, is_dir: bool, scopes=scopes) -> bool:  # noqa: ANN001
            return any(_ignored(path.relative_to(base).as_posix(), is_dir, pats)
                       for base, pats in scopes)  # fmt: skip

        dirnames[:] = sorted(
            d for d in dirnames
            if d not in DEFAULT_IGNORED_DIRS and not ignored(here / d, True)
        )  # fmt: skip
        files.extend(
            (rel_dir / name).as_posix() for name in sorted(filenames)
            if not ignored(here / name, False)
        )  # fmt: skip
        if len(files) >= limit:
            break
    return files


def _list(base: Path, limit: int) -> list[str]:
    files = _git_files(base) if (base / ".git").exists() else None
    if files is None:
        files = _walk_files(base, limit)
    return sorted(files)[:limit]


def list_files(root: str | Path) -> list[str]:
    """Tutti i file del workspace (percorsi relativi, POSIX), rispettando .gitignore. Al massimo
    MAX_FILES: quelli rimasti fuori li dice `files_over_limit`."""
    return _list(Path(root).resolve(), MAX_FILES)


def files_over_limit(root: str | Path, listed: list[str]) -> list[str]:
    """I file che `list_files` ha lasciato fuori (vuoto se ci stanno tutti). Anche qui c'è un
    tetto, per una cartella enorme scelta per sbaglio."""
    if len(listed) < MAX_FILES:
        return []
    known = set(listed)
    return [f for f in _list(Path(root).resolve(), MAX_FILES * OVER_LIMIT_FACTOR) if f not in known]


def list_dir(root: str | Path, relative: str = ".", depth: int = 1) -> list[dict[str, Any]]:
    """Voci sotto `relative` fino a `depth` livelli: [{path, type, size?}] (cartelle prima)."""
    target = resolve_in_workspace(root, relative)
    prefix = "" if relative_to_root(root, target) == "." else relative_to_root(root, target) + "/"
    entries: dict[str, dict[str, Any]] = {}
    base = Path(root).resolve()
    for f in list_files(root):
        if not f.startswith(prefix):
            continue
        parts = f[len(prefix) :].split("/")
        for level in range(1, min(len(parts), depth) + 1):
            path = prefix + "/".join(parts[:level])
            is_file = level == len(parts)
            if path not in entries:
                entry: dict[str, Any] = {"path": path, "type": "file" if is_file else "dir"}
                if is_file:
                    entry["size"] = (base / path).stat().st_size
                entries[path] = entry
    return sorted(
        entries.values(), key=lambda e: (e["path"].count("/"), e["type"] != "dir", e["path"])
    )


def is_probably_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


@dataclass(frozen=True)
class FileContent:
    path: str
    text: str
    start_line: int
    end_line: int
    total_lines: int
    truncated: bool


def read_text(
    root: str | Path,
    relative: str,
    start_line: int = 1,
    end_line: int | None = None,
    overlay: dict[str, str] | None = None,
) -> FileContent:
    """`overlay`: contenuti con modifiche proposte ma non ancora applicate (percorso → testo)."""
    path = resolve_in_workspace(root, relative, must_exist=not overlay)
    rel = relative_to_root(root, path)
    if overlay and rel in overlay:
        data = overlay[rel].encode()
    elif not path.exists():
        raise WorkspacePathError(f"Percorso inesistente: {relative}")
    elif path.is_dir():
        raise IsADirectoryError(f"È una cartella: {relative}")
    else:
        with path.open("rb") as fh:
            data = fh.read(MAX_READ_BYTES + 1)
    if is_probably_binary(data):
        raise ValueError(f"File binario: {relative}")
    truncated = len(data) > MAX_READ_BYTES
    lines = data[:MAX_READ_BYTES].decode("utf-8", errors="replace").splitlines()
    start = max(1, start_line)
    end = len(lines) if end_line is None else min(len(lines), end_line)
    return FileContent(
        path=relative_to_root(root, path),
        text="\n".join(lines[start - 1 : end]),
        start_line=start,
        end_line=end,
        total_lines=len(lines),
        truncated=truncated,
    )


@dataclass(frozen=True)
class SearchHit:
    path: str
    line: int
    text: str


def normalize_glob(base: Path, path_glob: str | None) -> str | None:
    """I percorsi partono dalla root del workspace: un filtro che comincia con il nome della
    cartella del progetto («italyparking_plugin/*») o con «./» non troverebbe niente (visto dal
    vivo: sei ricerche a vuoto, anche per «cart»)."""
    if not path_glob:
        return None
    glob = path_glob.strip().removeprefix("./").lstrip("/")
    if glob.startswith(f"{base.name}/"):
        glob = glob[len(base.name) + 1 :]
    return glob or None


def glob_matches(root: str | Path, path_glob: str | None) -> int:
    """Quanti file corrispondono al filtro (dopo la normalizzazione)."""
    base = Path(root).resolve()
    glob = normalize_glob(base, path_glob)
    if not glob:
        return -1
    return sum(1 for rel in list_files(base)
               if fnmatch(rel, glob) or fnmatch(Path(rel).name, glob))  # fmt: skip


def nearby_files(root: str | Path, relative: str, limit: int = 12) -> list[str]:
    """File che esistono vicino a un percorso sbagliato: nella stessa cartella e con nomi
    simili (per rispondere «non esiste, ma ci sono questi»)."""
    import difflib

    base = Path(root).resolve()
    known = list_files(base)
    folder = relative.rsplit("/", 1)[0] if "/" in relative else ""
    same_dir = [f for f in known if (f.rsplit("/", 1)[0] if "/" in f else "") == folder]
    similar = difflib.get_close_matches(relative, known, n=5, cutoff=0.5)
    return list(dict.fromkeys([*similar, *same_dir]))[:limit]


SAME_NAME = 0.85  # quanto si somigliano due cartelle perché una sia l'altra scritta male
SAME_NAME_MIN_CHARS = 4


def _misspelt(name: str, real: str, *, folder: bool) -> bool:
    """`name` è `real` scritto male? «page1» e «page2» no: cambiano solo le cifre. Per i file solo
    una o due lettere in più o in meno («fattures.py»): «get_user» e «set_user» esistono spesso
    tutti e due."""
    from difflib import SequenceMatcher

    a, b = Path(name.lower()), Path(real.lower())
    if not folder and a.suffix != b.suffix:
        return False
    one, two = (a.name, b.name) if folder else (a.stem, b.stem)
    if one == two:
        return True
    if min(len(one), len(two)) < SAME_NAME_MIN_CHARS:
        return False
    if re.findall(r"\d+", one) != re.findall(r"\d+", two):
        return False
    if folder:
        return SequenceMatcher(None, one, two, autojunk=False).ratio() >= SAME_NAME
    short, long = sorted((one, two), key=len)
    rest = iter(long)
    return 0 < len(long) - len(short) <= 2 and all(c in rest for c in short)


def intended_path(
    root: str | Path, relative: str, overlay: dict[str, str] | None = None, *, new: bool = False
) -> str | None:
    """Il percorso che il modello voleva scrivere, se quello dato non esiste ma ne somiglia a uno
    solo («bollettes/fatture.py» → «bollette/fatture.py»); None se va bene così o non si capisce.
    Con `new` il file è da creare: si guardano solo le cartelle.

    Visto dal vivo: su un progetto «bollette» lo stesso modello scriveva «bollettes/» in 14 lavori
    su 24, e in 6 il file nuovo è finito in una cartella che non c'entrava."""
    base = Path(root).resolve()
    target = resolve_in_workspace(root, relative, must_exist=False)
    asked = relative_to_root(root, target)
    pending = set(overlay or {})
    if asked == "." or target.exists() or asked in pending:
        return None
    known: list[str] | None = None
    parts, fixed = asked.split("/"), ""
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        here = fixed + part
        if (last and new) or (base / here).exists() or any(
            p == here or p.startswith(f"{here}/") for p in pending
        ):  # fmt: skip
            fixed = f"{here}/"
            continue
        known = [*list_files(base), *pending] if known is None else known
        below = [f[len(fixed) :] for f in known if f.startswith(fixed)]
        folders = {f.split("/")[0] for f in below if "/" in f}
        found = {f for f in folders if _misspelt(part, f, folder=True)}
        if last:
            found |= {f for f in below if "/" not in f and _misspelt(part, f, folder=False)}
        if len(found) != 1:
            return None
        fixed += f"{found.pop()}/"
    right = fixed.rstrip("/")
    return right if right != asked else None


def search(
    root: str | Path,
    query: str,
    *,
    regex: bool = False,
    path_glob: str | None = None,
    case_sensitive: bool = False,
    max_results: int = 50,
    overlay: dict[str, str] | None = None,
) -> tuple[list[SearchHit], bool]:
    """Cerca `query` nei file di testo. Restituisce (risultati, troncato). Con `overlay` i file
    con modifiche proposte si cercano nella versione modificata (anche quelli nuovi)."""
    flags = 0 if case_sensitive else re.IGNORECASE
    pattern = re.compile(query if regex else re.escape(query), flags)
    base = Path(root).resolve()
    path_glob = normalize_glob(base, path_glob)
    hits: list[SearchHit] = []
    overlay = overlay or {}
    on_disk = list_files(base)
    for rel in [*on_disk, *sorted(set(overlay) - set(on_disk))]:
        # fnmatch: '*' attraversa anche '/', quindi '*.ts' e 'src/**/*.ts' funzionano entrambi.
        if path_glob and not (fnmatch(rel, path_glob) or fnmatch(Path(rel).name, path_glob)):
            continue
        full = base / rel
        try:
            if rel in overlay:
                data = overlay[rel].encode()
            else:
                if full.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                data = full.read_bytes()
        except OSError:
            continue
        if is_probably_binary(data):
            continue
        for number, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            if pattern.search(line):
                hits.append(SearchHit(rel, number, line.strip()[:300]))
                if len(hits) >= max_results:
                    return hits, True
    return hits, False


# --- project_summary -------------------------------------------------------------------------

MANIFESTS = {
    "package.json": "Node.js",
    "composer.json": "PHP (Composer)",
    "pyproject.toml": "Python",
    "requirements.txt": "Python",
    "angular.json": "Angular",
    "app.json": "Expo/React Native",
    "next.config.ts": "Next.js",
    "next.config.js": "Next.js",
    "wp-config.php": "WordPress",
    "Dockerfile": "Docker",
    "compose.yaml": "Docker Compose",
    "docker-compose.yml": "Docker Compose",
    "Cargo.toml": "Rust",
    "go.mod": "Go",
    "pom.xml": "Java (Maven)",
    "build.gradle": "Gradle",
    "build.gradle.kts": "Gradle",
    ".gitlab-ci.yml": "GitLab CI",
}
NOTABLE_PACKAGES = [
    "react", "react-native", "expo", "next", "@angular/core", "vue", "svelte", "express",
    "@nestjs/core", "fastify", "typescript", "tailwindcss", "drizzle-orm", "prisma",
    "jest", "vitest", "playwright",
]  # fmt: skip


@dataclass
class ProjectSummary:
    name: str
    stack: list[str] = field(default_factory=list)
    packages: dict[str, str] = field(default_factory=dict)
    scripts: dict[str, str] = field(default_factory=dict)
    languages: dict[str, int] = field(default_factory=dict)
    top_level: list[str] = field(default_factory=list)
    # Cartelle fino a 3 livelli con il numero di file: una mappa per orientarsi.
    directories: dict[str, int] = field(default_factory=dict)
    file_count: int = 0
    readme_excerpt: str | None = None
    agent_notes: str | None = None


FRAMEWORK_DEPS = {
    "@angular/core": "Angular",
    "react": "React",
    "next": "Next.js",
    "vue": "Vue",
    "svelte": "Svelte",
    "expo": "Expo/React Native",
    "@nestjs/core": "NestJS",
    "express": "Express",
}


WP_HEADER = re.compile(r"^[ \t/*#@]*(Plugin|Theme) Name\s*:", re.M | re.I)


def _wordpress_extension(base: Path, present: set[str]) -> bool:
    """Un plugin o un tema WordPress (non c'è wp-config.php: è solo l'estensione): un .php in
    cima con «Plugin Name:», o style.css con «Theme Name:»."""
    candidates = [f for f in present if "/" not in f and f.endswith(".php")]
    if "style.css" in present:
        candidates.append("style.css")
    for name in sorted(candidates)[:30]:
        try:
            with (base / name).open("r", encoding="utf-8", errors="replace") as handle:
                if WP_HEADER.search(handle.read(8192)):
                    return True
        except OSError:
            continue
    return False


def project_summary(root: str | Path) -> ProjectSummary:
    base = Path(root).resolve()
    files = list_files(base)
    summary = ProjectSummary(name=base.name, file_count=len(files))
    present = set(files)
    summary.stack = sorted({label for name, label in MANIFESTS.items() if name in present})

    if "package.json" in present:
        try:
            pkg = json.loads((base / "package.json").read_text())
            deps = {**pkg.get("devDependencies", {}), **pkg.get("dependencies", {})}
            summary.packages = {k: deps[k] for k in NOTABLE_PACKAGES if k in deps}
            # Framework dalle dipendenze (un progetto Angular può non avere angular.json).
            summary.stack = sorted(
                set(summary.stack) | {label for dep, label in FRAMEWORK_DEPS.items() if dep in deps}
            )
            summary.scripts = dict(list((pkg.get("scripts") or {}).items())[:15])
        except (OSError, json.JSONDecodeError):
            pass

    if "WordPress" not in summary.stack and _wordpress_extension(base, present):
        summary.stack = sorted({*summary.stack, "WordPress"})

    extensions = Counter(Path(f).suffix.lstrip(".").lower() for f in files if Path(f).suffix)
    summary.languages = dict(extensions.most_common(10))
    if extensions.get("java"):
        summary.stack = sorted({*summary.stack, "Java"})
    if "pom.xml" in present or "build.gradle" in present or "build.gradle.kts" in present:
        build = next(n for n in ("pom.xml", "build.gradle", "build.gradle.kts") if n in present)
        try:
            if "spring-boot" in (base / build).read_text(errors="replace")[:200_000]:
                summary.stack = sorted({*summary.stack, "Spring Boot"})
        except OSError:
            pass
    summary.top_level = sorted({f.split("/")[0] + ("/" if "/" in f else "") for f in files})[:40]
    dir_counts: Counter[str] = Counter()
    for f in files:
        parts = f.split("/")[:-1]
        for level in range(1, min(len(parts), 3) + 1):
            dir_counts["/".join(parts[:level])] += 1
    summary.directories = dict(sorted(dir_counts.items())[:80])

    for name in ("README.md", "readme.md", "README"):
        if name in present:
            summary.readme_excerpt = (base / name).read_text(errors="replace")[:1500]
            break
    for name in ("AGENTS.md", "CLAUDE.md"):
        if name in present:
            summary.agent_notes = (base / name).read_text(errors="replace")[:3000]
            break
    return summary
