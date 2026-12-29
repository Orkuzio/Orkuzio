"""Lo specialista più adatto a un compito.

Un agente del tavolo con un profilo di base (generale, coding, debug, research, devops) lavora
su un progetto che ha uno specialista adatto (predefinito del progetto, o scelto dallo stack e
dall'istruzione): per quel compito riceve istruzioni, skill e note curate dello specialista.
Solo se lo specialista ha lo **stesso profilo di base** dell'agente: strumenti e permessi non
cambiano mai. Un agente che è già uno specialista resta com'è.
"""

from dataclasses import dataclass

from app.agents.profiles import PROFILES
from app.agents.specialists import SpecialistInfo, get_specialist
from app.db.models import Workspace


@dataclass(frozen=True)
class Assignment:
    specialist: SpecialistInfo | None  # lo specialista con cui lavora l'agente
    chosen: bool = False  # scelto per il compito (non era il profilo dell'agente)
    reason: str = ""


def best_specialist(
    profile: str | None, workspace: Workspace | None, stack: list[str], instruction: str
) -> Assignment:
    from app.services.project import choose_specialist

    own = get_specialist(profile)
    base = own.base_profile if own else (profile or "general")
    if own is not None and own.slug not in PROFILES:
        return Assignment(own)  # già uno specialista
    if workspace is None:
        return Assignment(own)
    spec, reason, _ = choose_specialist(None, workspace, stack, instruction)
    if spec is None or spec.slug in PROFILES or spec.base_profile != base:
        return Assignment(own)
    return Assignment(spec, True, reason)
