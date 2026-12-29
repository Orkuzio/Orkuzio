"""Modelli consigliati dalla libreria pubblica di Ollama (ollama.com), per la GPU di questa
macchina.

Ollama non ha un elenco ufficiale di «consigliati» né un'API della libreria: si legge la pagina
di ricerca con il filtro «tools» (i modelli che usano gli strumenti, gli unici utili agli
agenti) e, per i più scaricati, la pagina delle varianti con le dimensioni. Le pagine possono
cambiare: se la lettura non trova niente lo diciamo, senza inventare. Le varianti MLX (Mac) si
escludono; per ogni modello si sceglie la variante più grande che sta nella memoria della GPU.
"""

import html
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

BASE = "https://ollama.com"
SEARCH_URL = f"{BASE}/search?c=tools"
USER_AGENT = "orkuzio (catalogo modelli)"
CACHE_S = 24 * 3600
MAX_MODELS = 12  # i più scaricati di cui leggere le varianti
# Memoria da lasciare libera oltre al modello: contesto e lavoro (stima prudente).
VRAM_MARGIN_GB = 1.5

_CARD = re.compile(r'<a href="/library/(?P<name>[a-z0-9][a-z0-9._-]*)"(?P<body>.*?)</a>', re.S)
_CAP = re.compile(r"text-indigo-600[^>]*>(?P<cap>[a-z]+)</span>")
_SIZE = re.compile(r"text-blue-600[^>]*>(?P<size>[0-9.]+[mbk]?)</span>", re.I)
_DOWNLOADS = re.compile(r'title="(?P<n>[0-9,]+) downloads"')
_DESC = re.compile(r"<p[^>]*>(?P<desc>.*?)</p>", re.S)
_TAG_LINE = re.compile(
    r"(?P<tag>[a-z0-9][a-z0-9._-]*:[A-Za-z0-9._-]+)\s+(?:latest\s+)?(?P<mlx>MLX\s+)?"
    r"[0-9a-f]{12}\s*•\s*"
    r"(?P<size>[0-9.]+)\s*(?P<unit>GB|MB)\s*•\s*(?P<ctx>[0-9.]+[KM]?) context window"
)


@dataclass
class Variant:
    tag: str
    size_gb: float
    context: str


@dataclass
class LibraryModel:
    name: str
    description: str
    capabilities: list[str]
    downloads: int
    sizes: list[str] = field(default_factory=list)
    variants: list[Variant] = field(default_factory=list)


def _text(fragment: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", fragment)).split())


def parse_search(page: str) -> list[LibraryModel]:
    """Le schede dei modelli della pagina di ricerca."""
    out: dict[str, LibraryModel] = {}
    for card in _CARD.finditer(page):
        body = card.group("body")
        if "<h2" not in body:
            continue  # link non di scheda
        downloads = _DOWNLOADS.search(body)
        desc = _DESC.search(body)
        out.setdefault(card.group("name"), LibraryModel(
            name=card.group("name"),
            description=_text(desc.group("desc")) if desc else "",
            capabilities=sorted(set(_CAP.findall(body))),
            downloads=int(downloads.group("n").replace(",", "")) if downloads else 0,
            sizes=_SIZE.findall(body),
        ))  # fmt: skip
    return list(out.values())


def parse_tags(page: str) -> list[Variant]:
    """Le varianti (tag) di un modello con la dimensione; niente MLX (solo Mac)."""
    flat = " ".join(_text(page).split())
    seen: dict[str, Variant] = {}
    for m in _TAG_LINE.finditer(flat):
        if m.group("mlx"):
            continue
        size = float(m.group("size")) / (1024 if m.group("unit") == "MB" else 1)
        seen.setdefault(m.group("tag"), Variant(m.group("tag"), size, m.group("ctx")))
    return list(seen.values())


def best_variant(variants: list[Variant], vram_gb: float | None) -> Variant | None:
    """La variante più grande che sta nella GPU (con margine); senza GPU nota, la più piccola."""
    usable = [v for v in variants if not v.tag.endswith(":latest")] or variants
    if not usable:
        return None
    if vram_gb is None:
        return min(usable, key=lambda v: v.size_gb)
    fitting = [v for v in usable if v.size_gb + VRAM_MARGIN_GB <= vram_gb]
    # A parità di dimensione la quantizzazione di default (q4_K_M o il tag corto).
    return (
        max(fitting, key=lambda v: (v.size_gb, "q8" not in v.tag, -len(v.tag))) if fitting else None
    )


async def fetch_catalog(client: httpx.AsyncClient, vram_gb: float | None) -> list[dict[str, Any]]:
    """I modelli con strumenti più scaricati, con la variante che sta nella GPU."""
    response = await client.get(SEARCH_URL, follow_redirects=True)
    response.raise_for_status()
    models = sorted(parse_search(response.text), key=lambda m: -m.downloads)[:MAX_MODELS]
    out = []
    for model in models:
        try:
            tags = await client.get(f"{BASE}/library/{model.name}/tags", follow_redirects=True)
            tags.raise_for_status()
            model.variants = parse_tags(tags.text)
        except httpx.HTTPError:
            continue
        if not model.variants:
            continue  # solo cloud o pagina cambiata: niente da installare in locale
        pick = best_variant(model.variants, vram_gb)
        out.append({
            **{k: v for k, v in asdict(model).items() if k != "variants"},
            "tag": pick.tag if pick else None,
            "size_gb": round(pick.size_gb, 1) if pick else None,
            "context": pick.context if pick else None,
            "fits": pick is not None,
            "smallest_gb": round(min((v.size_gb for v in model.variants), default=0), 1),
        })  # fmt: skip
    return out


_cache: dict[str, Any] = {}


async def catalog(vram_gb: float | None, *, refresh: bool = False) -> dict[str, Any]:
    """Catalogo in cache per un giorno; `error` se ollama.com non risponde o è cambiato."""
    now = time.time()
    if not refresh and _cache and now - _cache["fetched"] < CACHE_S:
        return _cache["data"]
    try:
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": USER_AGENT}) as client:
            items = await fetch_catalog(client, vram_gb)
        data = {
            "items": items,
            "error": None
            if items
            else "La pagina della libreria di Ollama non ha dato modelli: forse è cambiata.",
        }
    except httpx.HTTPError as exc:
        data = {"items": [], "error": f"Libreria di Ollama non raggiungibile: {exc}"}
    data |= {"fetched_at": now, "vram_gb": vram_gb, "source": SEARCH_URL}
    if data["items"]:
        _cache.update(fetched=now, data=data)
    return data
