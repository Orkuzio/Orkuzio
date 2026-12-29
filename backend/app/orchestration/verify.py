"""Risultato prodotto ≠ risultato verificato.

Una revisione dice OK o DA CORREGGERE; la verifica guarda le **prove**: i comandi eseguiti
davvero (tabella `command_runs`, con l'exit code) nel lavoro. Esiti, dal più forte:

- `verified`: revisione OK e almeno un comando di verifica (test, build, lint, typecheck)
  riuscito, nessuno fallito nell'ultima esecuzione;
- `approved`: revisione OK senza prove (solo lettura del codice);
- `contradicted`: revisione OK ma l'ultima esecuzione di un comando di verifica è fallita;
- `rejected`: la revisione chiede correzioni;
- `unreviewed`: nessuna revisione.
"""

import re
from dataclasses import dataclass, field

from app.tools.commands import exit_code_counts

# Un comando è una verifica se **esegue** un controllo, non se ne parla: `ls tests/` o
# `grep -n x tests/a.php` contengono «test» ma non provano niente (visto dal vivo: un lavoro con i
# test che passavano risultava «contraddetto dalle prove» per un `find` andato a vuoto).
CHECK = re.compile(
    r"""^(?:
        (?:pytest|jest|vitest|mocha|tsc|eslint|ruff|mypy|pyright|phpunit|phpstan)\b
      | playwright\s+test\b
      | (?:npm|pnpm|yarn|bun)\s+(?:run\s+)?[\w:-]*(?:test|lint|build|check|typecheck)\b
      | cargo\s+(?:test|build|check|clippy)\b
      | go\s+(?:test|vet|build)\b
      | (?:gradle|gradlew|mvn|mvnw)\b
      | make\s+[\w:-]*(?:test|lint|build|check)\b
      | php\s+(?:-l\b|\S*test\S*)
      | (?:python3?|node)\s+(?:-m\s+(?:pytest|unittest|mypy|ruff)\b|--test\b|\S*test\S*)
      | prova\ WordPress\b  # prova funzionale automatica dei plugin (sandbox/wordpress.py)
    )""",
    re.I | re.X,
)
# Davanti al comando vero: variabili d'ambiente, lanciatori e il percorso del programma.
PREFIX = re.compile(
    r"^(?:\w+=\S*\s+|(?:npx|bunx|poetry\s+run|uv\s+run|timeout\s+\S+|time)\s+"
    r"|(?:\./)?(?:[\w.-]+/)+(?=(?:pytest|jest|vitest|tsc|eslint|ruff|mypy|pyright|phpunit|phpstan|"
    r"gradlew|mvnw)\b)|\./(?=(?:gradlew|mvnw)\b))+"
)
SEPARATOR = re.compile(r"&&|\|\||;|\n|(?<![>&])\|")
REDIRECT = re.compile(r"\s*\d?>&?\s*\S+")
# Pezzi che non cambiano il significato dell'esito.
NEUTRAL = ("cd", "echo", "export", "set", "true")

LABELS = {
    "verified": "verificato: le prove passano",
    "approved": "approvato senza prove (solo lettura)",
    "contradicted": "approvato ma contraddetto dalle prove",
    "rejected": "da correggere",
    "unreviewed": "non rivisto",
}
# Come in frontend/src/i18n/server.en.json.
LABELS_EN = {
    "verified": "verified: the checks pass",
    "approved": "approved without evidence (read-only)",
    "contradicted": "approved but contradicted by the evidence",
    "rejected": "to fix",
    "unreviewed": "not reviewed",
}


# Solo i comandi partiti davvero sono prove: rifiutati, non approvati o scaduti in attesa della
# conferma non dicono niente sul codice.
EXECUTED = ("done", "failed")
# Exit code della shell per «comando non trovato» (127) e «non eseguibile» (126): il comando non è
# partito, quindi non dice niente sul codice (es. npm assente nella sandbox).
NOT_RUNNABLE = (126, 127)
# Tutti i test del progetto, senza filtri né opzioni.
WHOLE_SUITE = re.compile(r"(?:npm|pnpm|yarn)(?: run)? test|jest|vitest|pytest|phpunit")


@dataclass(frozen=True)
class Command:
    command: str
    exit_code: int | None  # None: non eseguito
    status: str = "done"  # done | failed (eseguito) | rejected | timeout | pending


@dataclass
class Verification:
    status: str
    evidence: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return LABELS[self.status]

    def as_dict(self) -> dict[str, object]:
        return {"status": self.status, "label": self.label, "evidence": self.evidence}


def _parts(command: str) -> tuple[list[str], bool]:
    """I controlli dentro un comando (normalizzati) e se c'è anche dell'altro."""
    if command.startswith("prova WordPress"):
        return [command], False
    checks: list[str] = []
    other = False
    for raw in SEPARATOR.split(command):
        part = PREFIX.sub("", REDIRECT.sub("", raw).strip()).replace("/work/", "")
        if CHECK.match(part):
            checks.append(" ".join(part.split()))
        elif part and part.split()[0] not in NEUTRAL:
            other = True
    return checks, other


def is_check(command: str) -> bool:
    return bool(_parts(command)[0])


def verify(review_ok: bool | None, commands: list[Command]) -> Verification:
    """`commands` in ordine di esecuzione: conta l'ultima esecuzione di ogni controllo, anche se
    rilanciato scritto in un altro modo (`php -l a.php && php t.php`, poi solo `php t.php`)."""
    last: dict[str, Command] = {}
    skipped: dict[str, Command] = {}
    for c in commands:
        checks, other = _parts(c.command.strip())
        if not checks:
            continue
        if c.status in EXECUTED and c.exit_code not in NOT_RUNNABLE:
            # Fallito un comando che fa anche altro (`php -l a.php && grep x a.php`): non si sa
            # chi dei due, quindi non è una prova contro.
            if c.exit_code != 0 and other:
                continue
            # Con la shell l'uscita 0 può nascondere un errore: non prova niente.
            if c.exit_code == 0 and not exit_code_counts(c.command):
                continue
            for check in checks:
                # Tutti i test passano dopo un giro filtrato fallito (visto dal vivo: un filtro
                # scritto male non trovava test, poi `npm test` passava): vale il giro completo.
                if c.exit_code == 0 and WHOLE_SUITE.fullmatch(check):
                    for narrower in [k for k in last if k.startswith(check + " ")]:
                        del last[narrower]
                last[check] = c
                skipped.pop(check, None)
        else:
            for check in checks:
                if check not in last:
                    skipped[check] = c
    ran = list({c.command: c for c in last.values()}.values())
    evidence = [f"$ {c.command} → uscita {c.exit_code}" for c in ran] + [
        f"$ {c.command} → non eseguibile (uscita {c.exit_code}: comando o permessi mancanti)"
        if c.exit_code in NOT_RUNNABLE
        else f"$ {c.command} → non eseguito ({c.status})"
        for c in {c.command: c for c in skipped.values()}.values()
    ]
    if review_ok is None:
        return Verification("unreviewed", evidence)
    if not review_ok:
        return Verification("rejected", evidence)
    if any(c.exit_code != 0 for c in ran):
        return Verification("contradicted", evidence)
    if ran:
        return Verification("verified", evidence)
    return Verification("approved", evidence)
