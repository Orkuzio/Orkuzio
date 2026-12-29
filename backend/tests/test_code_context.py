"""La ricerca automatica dei pezzi di codice per chi pianifica."""

from pathlib import Path

from app.orchestration import code_context as cc

FILLER = "\n".join(f"// riga {i}" for i in range(200))


def project(root: Path) -> Path:
    (root / "includes").mkdir()
    (root / "includes" / "pricing.php").write_text(
        "<?php\nclass Pricing {\n\tconst PRODUCT_IDS = array( 79 );\n"
        f"{FILLER}\n"
        "\tfunction quote() {\n\t\treturn array( 'product_id' => self::PRODUCT_IDS[0] );\n\t}\n"
        f"{FILLER}\n}}\n"
    )
    (root / "menu.php").write_text("<?php\nadd_menu_page( 'Tariffe' );\n")
    (root / "lib.min.js").write_text("var product_id=1;")
    (root / "readme.txt").write_text("product_id")
    return root


def test_only_source_files_are_read(tmp_path: Path) -> None:
    paths = [s.path for s in cc.load_sources(project(tmp_path))]
    assert paths == ["includes/pricing.php", "menu.php"]


def test_every_use_of_the_value_is_shown_with_real_line_numbers(tmp_path: Path) -> None:
    sources = cc.load_sources(project(tmp_path))
    snippets = cc.find_snippets(sources, ["menu_page"], [], core=["product_id"])
    text = cc.render(sources, snippets)
    assert "3: \tconst PRODUCT_IDS = array( 79 );" in text
    assert "return array( 'product_id' => self::PRODUCT_IDS[0] );" in text
    assert "add_menu_page" in text
    # Di un file lungo arrivano solo i punti utili, non tutto.
    assert len(text.splitlines()) < 100


def test_the_budget_is_respected_and_the_core_value_comes_first(tmp_path: Path) -> None:
    (tmp_path / "a_menu.php").write_text("<?php\n" + "add_menu_page( 'Tariffe' );\n" * 20)
    (tmp_path / "b_value.php").write_text("<?php\n" + "$product_id = 79;\n" * 20)
    sources = cc.load_sources(tmp_path)
    # C'è posto per un file solo: passa quello che usa il valore da cambiare.
    snippets = cc.find_snippets(sources, ["menu_page"], [], budget=600, core=["product_id"])
    assert [s.path for s in snippets] == ["b_value.php"]
    assert cc.find_snippets(sources, ["menu_page"], [], budget=10, core=["product_id"]) == []


def test_a_file_named_without_its_folder_is_still_opened(tmp_path: Path) -> None:
    (tmp_path / "views").mkdir()
    (tmp_path / "views" / "page.php").write_text("<?php\necho 1;\n")
    sources = cc.load_sources(tmp_path)
    assert [s.path for s in cc.find_snippets(sources, [], ["page.php"])] == ["views/page.php"]


def test_the_answer_of_the_local_model_is_read_leniently() -> None:
    answer = 'Ecco: {"cosa": ["product id", "price"], "simile": ["add_menu"], "file": ["a.php"]}'
    assert cc.parse_terms(answer) == (["product", "price"], ["add_menu"], ["a.php"])
    assert cc.parse_terms("non so") == ([], [], [])


def test_italian_words_become_code_words_without_a_model() -> None:
    terms = cc.request_terms("rendere il prodotto impostabile nella sezione amministrativa")
    assert {"product", "option", "admin", "menu_page"} <= set(terms)


async def test_the_search_still_works_if_the_model_fails(tmp_path: Path) -> None:
    async def broken(_: str) -> str:
        raise RuntimeError("Ollama spento")

    text, snippets = await cc.relevant_code(project(tmp_path), "cambia il prodotto", broken)
    assert snippets and "PRODUCT_IDS" in text


def test_the_final_newline_is_not_an_extra_line(tmp_path: Path) -> None:
    """Visto nel benchmark: «righe 88-127» di un file di 126, e la modifica giusta rifiutata."""
    (tmp_path / "a.ts").write_text("uno\ndue\n")
    (tmp_path / "vuoto.ts").write_text("")
    sources = cc.load_sources(tmp_path, {"b.ts": "uno\r\ndue"})
    assert {s.path: s.lines for s in sources} == {
        "a.ts": ["uno", "due"],
        "b.ts": ["uno", "due"],
        "vuoto.ts": [""],
    }


def test_the_readme_says_how_the_project_should_behave(tmp_path: Path) -> None:
    assert cc.project_readme(tmp_path) == ""
    assert cc.project_readme(tmp_path / "manca") == ""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "README.md").write_text("altro")
    assert cc.project_readme(tmp_path) == ""  # conta quello del progetto
    (tmp_path / "Readme.md").write_text("Da 7 giorni in su, sconto.\n")
    assert cc.project_readme(tmp_path) == "Da 7 giorni in su, sconto."
    assert cc.project_readme(tmp_path, 8) == "Da 7 gio\n[… README troncato]"


def test_a_long_readme_keeps_the_start_and_the_rules_about_the_request(tmp_path: Path) -> None:
    assert cc.readme_context(tmp_path, "x") == ""
    (tmp_path / "README.md").write_text("Corto.")
    assert cc.readme_context(tmp_path, "x") == "Corto."
    filler = "\n".join(f"Riga di introduzione {i}." for i in range(300))
    (tmp_path / "README.md").write_text(
        f"# Bollette\n{filler}\n\n- Rate: i centesimi vanno sulle prime rate.\n- Altro.\n"
    )
    text = cc.readme_context(tmp_path, "Alle prime rate mancano dei centesimi", 1_000)
    assert text.startswith("# Bollette") and "i centesimi vanno sulle prime rate" in text
    assert "Altro." not in text and "troncato" in text and len(text) <= 1_100
    assert "Più avanti" not in cc.readme_context(tmp_path, "Ciao", 1_000)


def test_a_readme_outside_the_project_is_not_read(tmp_path: Path) -> None:
    (tmp_path / "segreto.md").write_text("fuori")
    root = tmp_path / "p"
    root.mkdir()
    (root / "README.md").symlink_to(tmp_path / "segreto.md")
    assert cc.project_readme(root) == ""


def test_only_the_readme_rules_about_the_request_are_kept() -> None:
    readme = (
        "# Prenotazioni\n\nPreventivo di un posto auto.\n\nRegole di prezzo:\n"
        "- ogni giorno iniziato si paga intero (minimo un giorno);\n"
        "- auto 8 €, moto 5 € al giorno;\n"
        "- da 7 giorni in su,\n  sconto del 10%.\n\n"
        "Due prenotazioni dello stesso posto non si sovrappongono.\n"
        f"- {'sconto 7 giorni ' * 30}\n"
    )
    request = "Chi resta esattamente 7 giorni non ha lo sconto."
    assert cc.readme_rules(readme, request) == "- da 7 giorni in su, sconto del 10%."
    assert cc.readme_rules(readme, "Il preventivo non si apre") == ""  # una parola sola
    assert cc.readme_rules("", request) == ""
    many = "\n".join(f"- sconto da {n} giorni" for n in range(9))
    assert cc.readme_rules(many, "sconto e giorni").count("\n") == 2  # al massimo tre
