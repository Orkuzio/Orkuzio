"""Prova funzionale di un plugin WordPress, in un WordPress vero e usa e getta.

`php -l` dice solo che la sintassi è giusta. Qui il plugin si installa davvero: MariaDB e
WordPress (le immagini già presenti sulla macchina, niente download) su una rete Docker interna,
senza internet; si attiva il plugin, si eseguono i suoi shortcode e si aprono le sue pagine di
amministrazione, con gli errori PHP registrati. Si prova prima il plugin com'è e poi con le
modifiche proposte: contano i problemi **nuovi**, non quelli che c'erano già.
"""

import asyncio
import json
import re
import secrets
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from app.config import get_settings
from app.sandbox import runner

SMOKE_TIMEOUT_S = 300
DB_IMAGE_DEFAULT = "mariadb:11"
PLUGIN_HEADER = re.compile(r"^[ \t/*#@]*Plugin Name\s*:", re.M | re.I)
SCRIPT = Path(__file__).with_name("wp_smoke.php")
# Nel container: WordPress in /tmp, poi una variante del plugin alla volta (prima l'originale).
RUN_SH = r"""
set -u
cp -r /usr/src/wordpress /tmp/wp && cp /tmp/wp/wp-config-docker.php /tmp/wp/wp-config.php || exit 3
for i in $(seq 1 60); do php /check/wp_smoke.php db && break; sleep 1; done
php /check/wp_smoke.php install || exit 3
if [ -n "$DEP_PLUGINS" ]; then
  cp -r /deps/. /tmp/wp/wp-content/plugins/ && php /check/wp_smoke.php deps
fi
# Senza opcache: le due varianti stanno nello stesso percorso e il server, a pochi secondi di
# distanza, serviva ancora il codice di «prima» (visto dal vivo: un errore fatale passato per ok).
php -d opcache.enable=0 -S 127.0.0.1:8080 -t /tmp/wp >/tmp/server.log 2>&1 &
sleep 1
for variant in $VARIANTS; do
  echo "{\"variant\": \"$variant\"}"
  rm -rf "/tmp/wp/wp-content/plugins/$PLUGIN_SLUG"
  cp -r "/plugin-$variant" "/tmp/wp/wp-content/plugins/$PLUGIN_SLUG"
  rm -f /tmp/shortcode_page && : > /tmp/wp-debug.log
  php /check/wp_smoke.php activate
  php /check/wp_smoke.php shortcodes
  php /check/wp_smoke.php pages
  php /check/wp_smoke.php log
done
"""
CONFIG_EXTRA = (
    "define('WP_HOME', 'http://127.0.0.1:8080'); define('WP_SITEURL', 'http://127.0.0.1:8080');"
    "define('WP_DEBUG_LOG', '/tmp/wp-debug.log'); define('WP_DEBUG_DISPLAY', false);"
    "define('DISABLE_WP_CRON', true); define('AUTOMATIC_UPDATER_DISABLED', true);"
    "define('WP_HTTP_BLOCK_EXTERNAL', true);"
)


def plugin_main(root: str | Path) -> str | None:
    """Il file principale del plugin (quello con l'intestazione «Plugin Name:»), se c'è."""
    for path in sorted(Path(root).glob("*.php")):
        try:
            head = path.read_text(encoding="utf-8", errors="replace")[:8192]
        except OSError:
            continue
        if PLUGIN_HEADER.search(head):
            return path.name
    return None


# Plugin da cui dipende (intestazione «Requires Plugins:» o controllo esplicito nel codice).
REQUIRES = re.compile(r"^[ \t/*#@]*Requires Plugins\s*:\s*(.+)$", re.M | re.I)
CHECKS_ACTIVE = re.compile(
    r"in_array\(\s*['\"]([a-z0-9_-]+)/[a-z0-9_-]+\.php['\"]\s*,[^;]{0,200}active_plugins"
    r"|is_plugin_active(?:_for_network)?\(\s*['\"]([a-z0-9_-]+)/[a-z0-9_-]+\.php['\"]",
    re.I,
)


def required_plugins(root: str | Path, main: str) -> list[str]:
    """Slug dei plugin richiesti: dall'intestazione o da controlli come
    `in_array('woocommerce/woocommerce.php', active_plugins)`."""
    text = (Path(root) / main).read_text(encoding="utf-8", errors="replace")
    found: list[str] = []
    if match := REQUIRES.search(text[:8192]):
        found += [s.strip().lower() for s in match.group(1).split(",") if s.strip()]
    found += [(m.group(1) or m.group(2)).lower() for m in CHECKS_ACTIVE.finditer(text)]
    return list(dict.fromkeys(found))


def deps_dir() -> Path:
    """Plugin da installare nel WordPress di prova (es. WooCommerce), una cartella ciascuno."""
    settings = get_settings()
    return Path(settings.sandbox_wp_plugins_dir or Path(settings.data_dir) / "wordpress-plugins")


def available_plugins() -> dict[str, str]:
    """slug → «slug/file principale.php» dei plugin nella cartella delle dipendenze."""
    base = deps_dir()
    found: dict[str, str] = {}
    if base.is_dir():
        for folder in sorted(p for p in base.iterdir() if p.is_dir()):
            if main := plugin_main(folder):
                found[folder.name.lower()] = f"{folder.name}/{main}"
    return found


def images() -> tuple[str, str]:
    settings = get_settings()
    return (settings.sandbox_php_image or runner.PHP_IMAGE_DEFAULT,
            settings.sandbox_wp_db_image or DB_IMAGE_DEFAULT)  # fmt: skip


def images_present() -> bool:
    """Le immagini ci sono già: questa prova non scarica niente."""
    return all(
        subprocess.run(["docker", "image", "inspect", image], capture_output=True,
                       timeout=20).returncode == 0
        for image in images()
    )  # fmt: skip


@dataclass
class Variant:
    checks: list[dict[str, object]] = field(default_factory=list)
    log: list[str] = field(default_factory=list)


def parse_output(output: str) -> dict[str, Variant]:
    """Righe JSON dello script, per variante («orig», «new»)."""
    variants: dict[str, Variant] = {}
    current: Variant | None = None
    setup = Variant()
    for line in output.splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        if "variant" in data:
            current = variants.setdefault(str(data["variant"]), Variant())
        elif "log" in data and current is not None:
            current.log.extend(str(x) for x in data["log"] or [])
        elif "check" in data:
            (current or setup).checks.append(data)
    if setup.checks:
        variants["setup"] = setup
    return variants


def _severity(line: str) -> str | None:
    if re.search(r"Fatal error|Parse error|Uncaught", line, re.I):
        return "errore fatale"
    if re.search(r"PHP Warning", line, re.I):
        return "avviso"
    if re.search(r"PHP (Notice|Deprecated)", line, re.I):
        return "nota"
    return None


def normalize(line: str, slug: str) -> str:
    """Per confrontare prima e dopo: niente data, percorsi e numeri di riga (le modifiche
    spostano le righe)."""
    line = re.sub(r"^\[[^\]]*\]\s*", "", line)
    line = line.replace(f"/tmp/wp/wp-content/plugins/{slug}/", "")
    line = re.sub(r"(\.php)[:(]\d+\)?", r"\1", line)
    line = re.sub(r"\bon line \d+", "", line)
    return line.strip()


def problems(variant: Variant, slug: str) -> dict[str, str]:
    """Errori PHP del log (testo normalizzato → gravità): quelli del plugin, e i fatali
    ovunque."""
    found: dict[str, str] = {}
    for line in variant.log:
        severity = _severity(line)
        if severity is None:
            continue
        if severity != "errore fatale" and f"/plugins/{slug}/" not in line:
            continue
        found.setdefault(normalize(line, slug), severity)
    return found


@dataclass(frozen=True)
class SmokeReport:
    ok: bool
    text: str


def report(variants: dict[str, Variant], slug: str) -> SmokeReport:
    """Esito per chi rivede: cosa si è provato, cosa si rompe con le modifiche (fatti)."""
    setup = variants.get("setup", Variant())
    lines = [f"{'ok' if c.get('ok') else 'NO'} · {c['check']}: {c.get('detail')}"
             for c in setup.checks]  # fmt: skip
    new = variants.get("new") or variants.get("orig")
    if new is None:
        lines.append("WordPress non è partito: nessuna prova sul plugin.")
        return SmokeReport(False, "\n".join(lines))
    orig = variants.get("orig") if "new" in variants else None
    before_ok = {str(c["check"]) for c in (orig.checks if orig else []) if c.get("ok")}
    label = "Con le modifiche proposte" if orig else "Plugin com'è"
    lines.append(f"\n{label}:")
    broken: list[str] = []
    for check in new.checks:
        ok = bool(check.get("ok"))
        name = str(check["check"])
        regressed = not ok and (orig is None or name in before_ok)
        already = " (già così prima delle modifiche)" if not ok and not regressed else ""
        lines.append(f"{'ok' if ok else 'NO'} · {name}: {check.get('detail')}{already}")
        if regressed:
            broken.append(name)
    after = problems(new, slug)
    before = problems(orig, slug) if orig else {}
    introduced = {k: v for k, v in after.items() if k not in before and v != "nota"}
    if orig:
        if introduced:
            lines.append("\nErrori PHP nuovi, dovuti alle modifiche:")
            lines += [f"- {sev}: {text[:300]}" for text, sev in list(introduced.items())[:10]]
        else:
            lines.append("\nNessun errore PHP nuovo rispetto al plugin com'era.")
        if before:
            lines.append(f"(Problemi già presenti prima delle modifiche: {len(before)}, "
                         "non dovuti a questo lavoro.)")  # fmt: skip
    elif after:
        lines.append("\nErrori PHP del plugin:")
        lines += [f"- {sev}: {text[:300]}" for text, sev in list(after.items())[:10]]
    ok = not broken and not introduced and all(c.get("ok") for c in setup.checks)
    if broken:
        lines.append("\nNon funziona più con le modifiche: " + ", ".join(broken))
    return SmokeReport(ok, "\n".join(lines).strip())


async def _docker(*args: str, limit_s: int = 60) -> tuple[int | None, str]:
    code, out, _ = await runner._run(["docker", *args], limit_s)
    return code, out


async def smoke_test(
    workspace_id: str, root: str | Path, overlay: dict[str, str] | None
) -> tuple[SmokeReport, str, int] | None:
    """Prova il plugin del workspace (com'è e con `overlay`). None: non è un plugin WordPress,
    o Docker e le immagini non ci sono. Ritorna (esito, comando, durata in ms)."""
    root = Path(root)
    main = await asyncio.to_thread(plugin_main, root)
    if main is None or not await asyncio.to_thread(runner.docker_available):
        return None
    if not await asyncio.to_thread(images_present):
        return None
    wp_image, db_image = images()
    slug = re.sub(r"[^a-z0-9_-]", "-", root.name.lower()) or "plugin"
    base = runner.sandbox_dir(workspace_id) / "wordpress"
    orig, new, check = base / "orig", base / "new", base / "check"
    variants = ["orig", "new"] if overlay else ["orig"]
    required = await asyncio.to_thread(required_plugins, root, main)
    available = await asyncio.to_thread(available_plugins)
    deps = [available[r] for r in required if r in available and r != slug]
    missing = [r for r in required if r not in available and r != slug]
    async with runner._locks.setdefault(workspace_id, asyncio.Lock()):
        await asyncio.to_thread(runner.sync_copy, root, orig, None, None)
        if overlay:
            await asyncio.to_thread(runner.sync_copy, root, new, overlay, None)
    await asyncio.to_thread(check.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(shutil.copyfile, SCRIPT, check / "wp_smoke.php")
    await asyncio.to_thread((check / "run.sh").write_text, RUN_SH)

    name = f"aiorch-wp-{secrets.token_hex(4)}"
    password = secrets.token_hex(12)
    db_env = ["-e", f"MARIADB_ROOT_PASSWORD={password}", "-e", "MARIADB_DATABASE=wp",
              "-e", "MARIADB_USER=wp", "-e", f"MARIADB_PASSWORD={password}"]  # fmt: skip
    command = f"prova WordPress del plugin {slug}/{main} (attivazione, shortcode, pagine)"
    try:
        code, out = await _docker("network", "create", "--internal", name)
        if code != 0:
            return SmokeReport(False, f"Rete Docker non creata: {out[:300]}"), command, 0
        code, out = await _docker(
            "run", "-d", "--rm", "--pull", "never", "--name", f"{name}-db", "--network", name,
            "--network-alias", "db", "--tmpfs", "/var/lib/mysql", *db_env, db_image,
        )  # fmt: skip
        if code != 0:
            return SmokeReport(False, f"MariaDB non partito: {out[:300]}"), command, 0
        args = [
            "run", "--rm", "--init", "--pull", "never", "--network", name,
            *runner.user_args(), "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", *runner.LIMITS,
            "-e", "HOME=/tmp", "-e", "WORDPRESS_DB_HOST=db", "-e", "WORDPRESS_DB_NAME=wp",
            "-e", "WORDPRESS_DB_USER=wp", "-e", f"WORDPRESS_DB_PASSWORD={password}",
            "-e", "WORDPRESS_DEBUG=1", "-e", f"WORDPRESS_CONFIG_EXTRA={CONFIG_EXTRA}",
            "-e", f"PLUGIN_SLUG={slug}", "-e", f"PLUGIN_MAIN={main}",
            "-e", f"VARIANTS={' '.join(variants)}", "-e", f"DEP_PLUGINS={' '.join(deps)}",
            *(["-v", f"{deps_dir()}:/deps:ro"] if deps else []),
            "-v", f"{check}:/check:ro", "-v", f"{orig}:/plugin-orig:ro",
            *(["-v", f"{new}:/plugin-new:ro"] if overlay else []),
            "--entrypoint", "sh", wp_image, "/check/run.sh",
        ]  # fmt: skip
        code, out, duration = await runner._run(["docker", *args], SMOKE_TIMEOUT_S)
        result = report(parse_output(out), slug)
        if missing:
            result = SmokeReport(result.ok, result.text + (
                f"\n\nAttenzione: il plugin richiede {', '.join(missing)}, che nel WordPress di "
                "prova non c'è: senza, buona parte del codice non si carica e la prova vale "
                f"poco. Mettilo in {deps_dir()} (una cartella per plugin)."
            ))  # fmt: skip
        if code is None:
            result = SmokeReport(False, result.text + "\n\nTempo scaduto: prova interrotta.")
        elif code != 0 and result.ok:
            tail = out.strip().splitlines()[-5:]
            result = SmokeReport(False, result.text + f"\n\nUscita {code}: " + " | ".join(tail))
        return result, command, duration
    finally:
        await _docker("rm", "-f", f"{name}-db")
        await _docker("network", "rm", name)
