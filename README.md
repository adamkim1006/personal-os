# Personal OS

A self-hosted, LLM-powered learning system that tracks *real* learning instead of vibes — built around a
hard trust boundary: **the language model can propose, but the server is the sole writer of truth.**

It runs an AI tutor over a local Obsidian vault to teach and drill multiple tracks (Korean, software-
engineering fundamentals, DSA, career prep) with spaced retrieval, prerequisite-aware sequencing, honest
mastery tracking, and an in-browser code editor.

---

## Why

Off-the-shelf LLM tutors are stateless and sycophantic — they'll congratulate you on "mastering" something
with no memory and no rigor. Personal OS fixes that by refusing to let the model own the truth.

## The core idea: a determinism boundary

The model never writes application state. It *proposes* changes by emitting structured **protocol blocks**
in its output (`PROGRESS:`, `PREREQ:`, `VOCAB:`, `TESTS:`, …). The server parses those, validates them, and
is the only thing that writes state — with its own timestamps and a server-enforced **mastery gate**
(a topic only counts as "mastered" after it's been retrieved correctly on ≥2 *separate days*, so cramming
can't fake durable learning).

```
 Browser (single-page app)
   │  POST /stream  (Server-Sent Events)
   ▼
 FastAPI app ── streams tokens from a warm Claude CLI process pool
   │
   ▼  model output = text + PROTOCOL BLOCKS
 ── the determinism boundary ──
   server parses PROGRESS / PREREQ / VOCAB / TESTS / … → writes state itself (timestamped, mastery-gated)
   server-side answer masking so drill answers can't leak while streaming
   │
   ▼
 spaced-retrieval scheduler · prerequisite DAG · sandboxed code runner · per-track sessions
```

## Features

- **Retrieval-first pedagogy** — recall before re-explanation; mastery gated across days, no numeric scoring.
- **Spaced-retrieval scheduler** with expanding intervals + a per-session warm-up.
- **Prerequisite DAG** — topics unlock in dependency order; the tutor knows what you're ready for.
- **Token streaming** over SSE, with a **warm process pool** that cuts per-turn latency from ~3s to ~0.4s.
- **Server-enforced answer masking** — drill answers are hidden until clicked and can't flash mid-stream.
- **In-browser code editor** (CodeMirror) with a sandboxed Python runner + LeetCode-style test cases for the
  DSA track, plus a dependency-graph roadmap and a saved-solutions archive.
- **Multi-track**: language learning (grammar-first, spaced vocab), SE fundamentals, DSA, and career prep.

## Tech stack

Python · FastAPI · Server-Sent Events · the Claude CLI (subprocess, streamed) · vanilla JS + CodeMirror
front end · an Obsidian (markdown) vault as the data store.

## Architecture notes

- `personal_os_ui.py` — the logic core (state, scheduling, the prereq graph, protocol-block parsing, the
  vault context builder, the streaming Claude subprocess + warm pool).
- `pos_api/` — a FastAPI transport layer over that core: modular routers (`system`, `session`), Pydantic
  request models, SSE streaming, and the single-page front end in `static/`.
- State is owned by the server and persisted to the vault; the model only ever proposes.

## Running it

This is a personal tool — it expects a local Obsidian vault and the Claude CLI installed and authenticated.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r pos_api/requirements.txt
uvicorn pos_api.app:app --port 7337 --reload
```

The vault path is configured at the top of `personal_os_ui.py`. (Your vault — your notes and progress — is
your own private data and is not part of this repository.)

## License

MIT — see [LICENSE](LICENSE).
