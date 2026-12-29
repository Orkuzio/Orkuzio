"""Grafo dei compiti di un lavoro: dipendenze, compiti pronti, risultati, compiti aggiunti."""

from collections.abc import Iterable


class TaskGraph[R]:
    """Compiti numerati 0..n-1. Un compito parte quando tutti quelli da cui dipende hanno un
    risultato (anche un errore: chi viene dopo lo saprà dal risultato). Le dipendenze verso
    compiti inesistenti, verso sé stessi o in avanti si scartano: niente cicli, niente attese
    infinite."""

    def __init__(self) -> None:
        self.depends: list[tuple[int, ...]] = []
        self.results: dict[int, R] = {}
        self.waiting: set[int] = set()
        self.running: set[int] = set()

    def add(self, depends: Iterable[int] = (), *, result: R | None = None) -> int:
        index = len(self.depends)
        self.depends.append(tuple(sorted({d for d in depends if 0 <= d < index})))
        if result is not None:
            self.results[index] = result
        else:
            self.waiting.add(index)
        return index

    def __len__(self) -> int:
        return len(self.depends)

    def ready(self) -> list[int]:
        """Compiti che possono partire ora (passano a «in corso»)."""
        out = [i for i in sorted(self.waiting) if all(d in self.results for d in self.depends[i])]
        self.waiting.difference_update(out)
        self.running.update(out)
        return out

    def finish(self, index: int, result: R) -> None:
        self.running.discard(index)
        self.results[index] = result

    def redirect(self, old: int, new: int, before: int) -> list[int]:
        """I compiti in attesa (con indice < `before`, cioè non quelli appena aggiunti) che
        dipendono da `old` aspettano invece `new` (es. una revisione bocciata: chi veniva dopo
        aspetta la nuova revisione). `new` non deve dipendere da loro. Ritorna gli spostati."""
        moved = []
        for i in sorted(self.waiting):
            if i < before and old in self.depends[i] and i != new:
                self.depends[i] = tuple(sorted({*(d for d in self.depends[i] if d != old), new}))
                moved.append(i)
        return moved

    def close_waiting(self) -> list[int]:
        """Il lavoro si ferma (budget): i compiti non partiti escono dall'attesa."""
        closed = sorted(self.waiting)
        self.waiting.clear()
        return closed

    @property
    def finished(self) -> bool:
        return not self.waiting and not self.running

    def ordered(self) -> list[R]:
        return [self.results[i] for i in sorted(self.results)]
