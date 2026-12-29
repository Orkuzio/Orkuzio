"""Prova funzionale dei plugin WordPress: lettura dell'output, confronto prima/dopo, dipendenze;
e una prova vera con Docker (saltata se Docker o le immagini mancano)."""

import json
from pathlib import Path

import pytest

from app.orchestration.verify import is_check
from app.sandbox import runner, wordpress

DEMO = Path(__file__).parent / "data" / "wp_demo_plugin"


def _lines(*items: dict[str, object]) -> str:
    return "\n".join(json.dumps(i) for i in items)


def test_plugin_main_and_required_plugins(tmp_path: Path) -> None:
    assert wordpress.plugin_main(DEMO) == "demo.php"
    assert wordpress.plugin_main(tmp_path) is None
    (tmp_path / "shop.php").write_text(
        "<?php\n/*\nPlugin Name: Shop\nRequires Plugins: woocommerce, akismet\n*/\n"
        "if ( in_array( 'contact-form-7/wp-contact-form-7.php', apply_filters( "
        "'active_plugins', get_option( 'active_plugins' ) ) ) ) {}\n"
        "$x = 'altro/file.php';\n"
    )
    assert wordpress.required_plugins(tmp_path, "shop.php") == [
        "woocommerce",
        "akismet",
        "contact-form-7",
    ]


def test_report_counts_only_new_problems() -> None:
    slug = "demo"
    plugin = "/tmp/wp/wp-content/plugins/demo/"
    output = _lines(
        {"check": "installazione di WordPress 7.1", "ok": True, "detail": "PHP 8.3"},
        {"variant": "orig"},
        {"check": "attivazione del plugin", "ok": True, "detail": "ok"},
        {"check": "shortcode [saluto]", "ok": True, "detail": "11 caratteri"},
        {"check": "pagina «woocommerce»", "ok": False, "detail": "HTTP 500"},
        {"log": [f"[x] PHP Warning:  Undefined index: a in {plugin}demo.php on line 10",
                 "[x] PHP Warning:  wp_version_check(): niente rete in /tmp/wp/wp-includes/f.php"]},
        {"variant": "new"},
        {"check": "attivazione del plugin", "ok": True, "detail": "ok"},
        {"check": "shortcode [saluto]", "ok": False, "detail": "Error: Call to undefined function"},
        {"check": "pagina «woocommerce»", "ok": False, "detail": "HTTP 500"},
        {"log": [f"[y] PHP Warning:  Undefined index: a in {plugin}demo.php on line 14",
                 f"[y] PHP Fatal error:  Uncaught Error: Call to undefined function f() in "
                 f"{plugin}demo.php:6"]},
    )  # fmt: skip
    result = wordpress.report(wordpress.parse_output(output), slug)
    assert not result.ok
    assert "Non funziona più con le modifiche: shortcode [saluto]" in result.text
    assert "HTTP 500 (già così prima delle modifiche)" in result.text
    # L'avviso c'era già (stessa riga spostata): non è un problema nuovo; il fatale sì.
    assert "errore fatale" in result.text
    assert "Undefined index" not in result.text.split("Errori PHP nuovi")[1]
    assert "Problemi già presenti prima delle modifiche: 1" in result.text


def test_report_without_changes_and_failed_setup() -> None:
    clean = _lines(
        {"check": "installazione di WordPress 7.1", "ok": True, "detail": "PHP 8.3"},
        {"variant": "orig"}, {"check": "attivazione del plugin", "ok": True, "detail": "ok"},
        {"log": []},
    )  # fmt: skip
    assert wordpress.report(wordpress.parse_output(clean), "demo").ok
    failed = _lines({"check": "installazione di WordPress 7.1", "ok": False, "detail": "no"})
    result = wordpress.report(wordpress.parse_output(failed), "demo")
    assert not result.ok and "WordPress non è partito" in result.text


def test_wordpress_smoke_counts_as_a_check() -> None:
    assert is_check("prova WordPress del plugin demo/demo.php (attivazione, shortcode, pagine)")


def test_trial_server_does_not_cache_php() -> None:
    # Le due varianti stanno nello stesso percorso: con opcache le pagine web di «dopo» erano
    # ancora quelle di «prima». Dipende dai tempi, quindi non si riproduce con il plugin demo.
    assert "php -d opcache.enable=0 -S " in wordpress.RUN_SH


@pytest.mark.skipif(
    not (runner.docker_available() and wordpress.images_present()),
    reason="Docker o le immagini di WordPress e MariaDB non ci sono",
)
async def test_smoke_finds_what_a_change_breaks() -> None:
    src = (DEMO / "demo.php").read_text()
    broken = src.replace("return '<p>Ciao</p>';", "return saluto_inesistente();")
    ok = await wordpress.smoke_test("demo-ok", DEMO, None)
    assert ok is not None and ok[0].ok, ok
    assert "shortcode [demo_saluto]" in ok[0].text
    assert "pagina di amministrazione «demo_pagina»" in ok[0].text
    bad = await wordpress.smoke_test("demo-bad", DEMO, {"demo.php": broken})
    assert bad is not None and not bad[0].ok
    assert "saluto_inesistente" in bad[0].text
