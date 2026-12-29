# Third-party components

ORKUZIO uses libraries under their own licenses. Almost all are permissive (MIT, BSD, ISC, Apache 2.0). These add
conditions for anyone who **redistributes** ORKUZIO already built:

| Component | License | Where |
|---|---|---|
| `sharp` (libvips) | LGPL-3.0 | interface |
| `av` (FFmpeg with `x264` and `x265`) | BSD-3-Clause; the libraries bundled in the package are LGPL and **GPL** | dictation, through `faster-whisper` |
| `certifi`, `tqdm` | MPL-2.0 | backend |
| `lightningcss`, `axe-core` | MPL-2.0 | only to build and check |
| `caniuse-lite` | CC-BY-4.0 | data used to build |

The installer and the desktop app do not contain the Python libraries: they are downloaded from their authors on the
computer of whoever installs. A ready-made Docker image of the backend, instead, would contain `av`, with the obligations
of the GPL.

**Interface icons:** [Lucide](https://lucide.dev), ISC. **Fonts:** Instrument Sans and Geist Mono, SIL Open Font License 1.1.

**Separate programs**, not included: Ollama, PostgreSQL, Qdrant, Docker, ComfyUI. **Models:** not included, each has its own
license. Some do not allow commercial use, for example Qwen-Image 2.1 (Qwen Research).

List compiled on 29 December 2026 from `frontend/package-lock.json`, `desktop/package-lock.json` and the installed Python
packages: compile it again when dependencies change.
