import pytest

from app.agents.language import detect_language, language_instruction, output_rule, written_in


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Riassumi questo file in due frasi.", "Italian"),
        ("Cosa cambia per l'IVA in questa versione?", "Italian"),
        ("Dove è definita la funzione computeTotal?", "Italian"),
        ("Summarize this file in two sentences.", "English"),
        ("What changed about VAT in this release?", "English"),
        ("¿Qué es una API? Explica por qué es útil.", "Spanish"),
        ("Pourquoi le test échoue avec cette erreur ?", "French"),
        ("Warum ist der Test fehlgeschlagen? Erkläre bitte.", "German"),
        ("ciao", "Italian"),
        ("thanks", None),  # non nel vocabolario: meglio non decidere
        ("ok", None),
        ("", None),
    ],
)
def test_detect_language(text: str, expected: str | None) -> None:
    assert detect_language(text) == expected


def test_code_does_not_decide_the_language() -> None:
    # Codice in inglese dentro una domanda in italiano.
    text = (
        "Perché questo non funziona?\n```ts\nexport function getTheTotal(items) { return the }\n```"
    )
    assert detect_language(text) == "Italian"


def test_instruction() -> None:
    assert language_instruction("What is this file about?") == (
        "The user's latest message is written in English: reply in English."
    )
    assert language_instruction("ok") is None


def test_the_work_table_is_told_the_language_only_when_it_is_not_italian() -> None:
    assert output_rule("Correggi il test che fallisce nel modulo della cassa.") == ""
    assert output_rule("ok") == ""  # non chiaro: resta la regola generale
    rule = output_rule("The Budget test is failing. Find the cause and fix it.")
    assert "Write everything you say in English" in rule and "ESITO: OK" in rule
    assert written_in("Pourquoi le test échoue avec cette erreur ?") == "French"
