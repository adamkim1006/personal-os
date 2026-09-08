#!/usr/bin/env python3
"""
Personal OS — Web UI
Uses Claude Code SDK (full filesystem access, Max subscription, no API key needed)
Usage: python3 ~/Desktop/personal-os-app/personal_os_ui.py
Opens at http://localhost:7337
"""

import os, json, subprocess, glob, sys, tempfile, threading, re
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
from datetime import date, datetime

# Per-instance config via env vars so a SECOND person (e.g. Dad) can run their own copy — their own
# vault, their own Anki deck, their own AnkiConnect — off the SAME codebase. Defaults reproduce the
# original single-user setup exactly, so nothing changes for the primary instance.
VAULT = os.path.expanduser(os.environ.get("POS_VAULT", "~/Desktop/Personal_OS"))
ANKI_URL = os.environ.get("POS_ANKI_URL", "http://localhost:8765")
ANKI_DECK = os.environ.get("POS_ANKI_DECK", "Personal OS")
# Which learning tracks this instance exposes. A scoped instance (e.g. Dad's = "korean") hides the
# others from the UI AND refuses to build their prompts — so this instance's Claude never sees the
# personal SE/DSA/Career context (dossiers, resume, job apps, "Adam's lane" checklists). Default = all.
ALLOWED_TRACKS = [t.strip() for t in os.environ.get("POS_TRACKS", "korean,se,dsa,career,review").split(",") if t.strip()]
# The learner this instance belongs to. Used in place of a hardcoded "Adam" in prompts + the UI
# tagline so a second instance (Dad's) never reveals the owner's name/traits to its Claude. Default
# keeps the original single-user experience unchanged.
POS_LEARNER_NAME = os.environ.get("POS_LEARNER_NAME", "Adam")
# Whether this instance auto-creates Anki cards from lesson vocab. Off (POS_ANKI_AUTOCARD=0) for a
# learner who reviews their OWN deck (e.g. Dad's Topik6000) — the app still shows vocab + drives the
# in-app reviewer on POS_ANKI_DECK, it just never writes cards. Default on (original behavior).
POS_ANKI_AUTOCARD = os.environ.get("POS_ANKI_AUTOCARD", "1") != "0"

def track_allowed(track):
    """True if this instance serves `track` (empty/general is always allowed)."""
    return (not track) or (track in ALLOWED_TRACKS)
PORT = 7337

# ── Data layer: atomic writes + visible failures ──────────────────────────────
# All persisted JSON state goes through save_json/load_json so that (a) a crash mid-write can never
# corrupt a state file (write to a temp file, then atomic os.replace), and (b) failures are LOGGED
# instead of vanishing into a bare `except Exception: pass` (the silent-failure class of "why did the state
# get weird" bugs).
def _log(msg):
    """Append a timestamped line to 90-Sessions/error.log. Never raises (logging must not crash a caller)."""
    try:
        path = os.path.join(VAULT, "90-Sessions", "error.log")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')}  {msg}\n")
    except Exception:
        pass

def save_json(path, data):
    """Atomically write `data` as JSON to `path`. Serializes to a temp file in the same directory,
    fsyncs, then os.replace()s it over the target — so a crash can't leave a half-written file."""
    try:
        d = os.path.dirname(path)
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                try: os.remove(tmp)
                except Exception: pass
        return True
    except Exception as e:
        _log(f"save_json failed for {path}: {type(e).__name__}: {e}")
        return False

def load_json(path, default):
    """Load JSON from `path`; return `default` if missing, and LOG (not swallow) a corrupt file."""
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception as e:
        _log(f"load_json corrupt/failed for {path}: {type(e).__name__}: {e}")
        return default

# ── Build stamp ────────────────────────────────────────────────────────────────
# Lets the UI show whether the RUNNING server is current. We snapshot the source
# file's mtime at startup; if the file is later edited without a restart, the live
# mtime exceeds the snapshot and the UI flags "server stale — restart to apply".
SERVER_FILE = os.path.abspath(__file__)
try:
    SERVER_BUILD_MTIME = os.path.getmtime(SERVER_FILE)
except OSError:
    SERVER_BUILD_MTIME = 0
SERVER_STARTED_AT = datetime.now()

def build_info():
    try:
        current = os.path.getmtime(SERVER_FILE)
    except OSError:
        current = SERVER_BUILD_MTIME
    return {
        "build": datetime.fromtimestamp(SERVER_BUILD_MTIME).strftime("%b %d %H:%M"),
        "started": SERVER_STARTED_AT.strftime("%b %d %H:%M"),
        "stale": current > SERVER_BUILD_MTIME + 1,  # source edited since this process started
        "file": SERVER_FILE,
        "port": PORT,
        # Correct restart command post-cutover (the app is uvicorn now, not `python3 …`).
        "restart_cmd": f"lsof -ti:{PORT} | xargs kill; (cd ~/Desktop/personal-os-app && ~/Desktop/.pos-venv/bin/uvicorn pos_api.app:app --port {PORT} --reload)",
    }

# ── DSA code runner ────────────────────────────────────────────────────────────
def run_python(code, stdin="", timeout=10):
    """Execute a snippet of Python for the DSA code editor and capture stdout/stderr. Writes to a
    temp .py file so tracebacks carry real line numbers (which the tutor can point at). Local,
    single-user, so arbitrary execution is acceptable — the timeout + output cap are the guards."""
    code = code or ""
    if not code.strip():
        return {"stdout": "", "stderr": "", "ok": True, "timed_out": False}
    fd, path = tempfile.mkstemp(suffix=".py", prefix="dsa_")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(code)
        timed = False
        try:
            r = subprocess.run([sys.executable or "python3", path], input=stdin or "",
                               capture_output=True, text=True, timeout=timeout)
            out, err, ok = r.stdout, r.stderr, r.returncode == 0
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or "") if isinstance(e.stdout, str) else ""
            err = ((e.stderr or "") if isinstance(e.stderr, str) else "") + f"\n[timed out after {timeout}s]"
            ok, timed = False, True
        cap = 20000
        if len(out) > cap: out = out[:cap] + "\n…[output truncated]"
        if len(err) > cap: err = err[:cap] + "\n…[output truncated]"
        err = err.replace(path, "<your code>")  # scrub temp path so line refs read cleanly
        return {"stdout": out, "stderr": err, "ok": ok, "timed_out": timed}
    finally:
        try: os.remove(path)
        except Exception: pass

def run_tests(code, entry, cases, compare="exact", timeout=10):
    """Run Adam's code against tutor-defined, LeetCode-style cases. Appends a harness that calls
    `entry(*case['args'])` and compares to `case['expect']`, printing one sentinel line per case.
    compare='unordered' compares sorted sequences (order doesn't matter). Returns per-case pass/fail
    (+ what it got) plus any of the user's own stdout/stderr."""
    code = code or ""
    entry = (entry or "").strip()
    if not code.strip() or not isinstance(cases, list) or not cases:
        return {"error": "need code and at least one test case", "results": []}
    if not entry.isidentifier():
        return {"error": f"invalid entry function name: {entry!r}", "results": []}
    cmp_line = ("        _ok = (sorted(_got) == sorted(_c.get('expect')))\n"
                if compare == "unordered" else
                "        _ok = (_got == _c.get('expect'))\n")
    harness = (
        code + "\n\n"
        "import json as _json, traceback as _tb\n"
        "_cases = _json.loads(r'''" + json.dumps(cases) + "''')\n"
        "for _i, _c in enumerate(_cases):\n"
        "    try:\n"
        "        _got = " + entry + "(*_c.get('args', []))\n"
        + cmp_line +
        "        try: _g = _json.dumps(_got)\n"
        "        except Exception: _g = repr(_got)\n"
        "        print('\\u00a7CASE\\u00a7' + _json.dumps({'i': _i, 'ok': bool(_ok), 'got': _g}))\n"
        "    except Exception:\n"
        "        _last = (_tb.format_exc().strip().splitlines() or ['error'])[-1]\n"
        "        print('\\u00a7CASE\\u00a7' + _json.dumps({'i': _i, 'ok': False, 'got': 'ERROR: ' + _last}))\n"
    )
    r = run_python(harness, timeout=timeout)
    results, user_out = [], []
    for line in (r.get("stdout") or "").split("\n"):
        if line.startswith("§CASE§"):
            try: results.append(json.loads(line[len("§CASE§"):]))
            except Exception: pass
        elif line:
            user_out.append(line)
    return {"results": results, "stdout": "\n".join(user_out),
            "stderr": r.get("stderr", ""), "timed_out": r.get("timed_out", False)}

# ── DSA solutions archive + roadmap ────────────────────────────────────────────
DSA_SOLUTIONS_DIR = os.path.join(VAULT, "10-Knowledge", "DSA", "solutions")
DSA_SOLUTIONS_INDEX = os.path.join(DSA_SOLUTIONS_DIR, "index.json")

def _slugify(s):
    import re
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or "solution"

def save_solution(entry, title, code, topic="", seconds=0, passed=0, total=0):
    """Save a DSA solution to the vault (one .py per problem) + a JSON index, so it shows on the
    roadmap and can be reviewed / re-solved later."""
    if not (code or "").strip():
        return {"ok": False, "error": "empty code"}
    slug = _slugify(title or entry)
    mm = f"{int(seconds)//60:02d}:{int(seconds)%60:02d}" if seconds else "—"
    header = (f"# {title or entry}  (entry: {entry} · topic: {topic or 'unspecified'})\n"
              f"# Saved {date.today()} · Time {mm} · Tests {passed}/{total}\n\n")
    try:
        os.makedirs(DSA_SOLUTIONS_DIR, exist_ok=True)
        with open(os.path.join(DSA_SOLUTIONS_DIR, f"{slug}.py"), "w") as f:
            f.write(header + (code or ""))
    except Exception as e:
        return {"ok": False, "error": str(e)}
    idx = load_json(DSA_SOLUTIONS_INDEX, {})
    if not isinstance(idx, dict):
        idx = {}
    idx[slug] = {"slug": slug, "entry": entry, "title": title or entry, "topic": topic or "",
                 "date": str(date.today()), "seconds": int(seconds or 0),
                 "passed": int(passed or 0), "total": int(total or 0)}
    save_json(DSA_SOLUTIONS_INDEX, idx)
    return {"ok": True, "slug": slug}

def list_solutions():
    idx = load_json(DSA_SOLUTIONS_INDEX, {})
    return sorted(idx.values(), key=lambda x: x.get("date", ""), reverse=True) if isinstance(idx, dict) else []

def read_solution(slug):
    try:
        with open(os.path.join(DSA_SOLUTIONS_DIR, f"{_slugify(slug)}.py")) as f:
            return f.read()
    except Exception:
        return ""

def dsa_roadmap():
    """The DSA topic dependency roadmap — each topic with its status + prereqs, in topological order.
    Built from the prereq graph (`prereqs.json['dsa']`) + progress. status ∈ mastered | needs_review
    | in_progress | ready (prereqs done, not started) | locked (prereqs unmet)."""
    graph = load_prereqs().get("dsa", {})
    prog = {i.get("id"): i for i in load_progress().get("dsa", {}).get("items", [])}
    nodes = set(graph.keys())
    for reqs in graph.values():
        nodes.update(reqs or [])
    order, placed, remaining = [], set(), set(nodes)
    while remaining:  # Kahn-style layered topological sort: prereqs first
        layer = [n for n in remaining if all(p in placed for p in graph.get(n, []))]
        if not layer:
            layer = sorted(remaining)  # cycle/dangling guard
        for n in sorted(layer):
            order.append(n); placed.add(n); remaining.discard(n)
    out = []
    for n in order:
        it = prog.get(n)
        if it:
            status = it.get("status", "in_progress")
        else:
            status = "ready" if all(p in prog for p in graph.get(n, [])) else "locked"
        out.append({"id": n, "status": status, "prereqs": graph.get(n, [])})
    return out

# ── Accountability config ──────────────────────────────────────────────────────
# Tracks held to a daily expectation (Review is excluded — it's not a daily lesson).
# Daily completion + streaks are tracked in 90-Sessions/daily-log.json and shown in
# the in-app History & Streaks view.
DAILY_TRACKS = ["korean", "se", "dsa", "career"]

# ── Vault helpers ─────────────────────────────────────────────────────────────

def read_file(path, fallback=""):
    try:
        with open(os.path.join(VAULT, path)) as f:
            return f.read()
    except Exception:
        return fallback

def latest_notes(folder, exclude=("template","Index","README"), n=3):
    pattern = os.path.join(VAULT, folder, "*.md")
    files = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
    filtered = [f for f in files if not any(x.lower() in f.lower() for x in exclude)]
    parts = []
    for f in filtered[:n]:
        try:
            with open(f) as fh:
                parts.append(fh.read())
        except Exception:
            pass
    return "\n\n---\n\n".join(parts) or "None yet."

def add_anki_card(front, back, tags=None):
    note = {
        "deckName": ANKI_DECK, "modelName": "Basic",
        "fields": {"Front": front, "Back": back},
        "options": {"allowDuplicate": False},
    }
    if tags:
        note["tags"] = tags
    payload = json.dumps({"action": "addNote", "version": 6, "params": {"note": note}})
    try:
        r = subprocess.run(
            ["curl", "-s", "-X", "POST", ANKI_URL,
             "-H", "Content-Type: application/json", "-d", payload],
            capture_output=True, text=True, timeout=5
        )
        # AnkiConnect ALWAYS returns an "error" key (null on success), so a substring
        # check is wrong — parse the JSON. Distinguish duplicate (already in deck) from a
        # real failure so we don't queue duplicates forever.
        resp = json.loads(r.stdout)
        if resp.get("error") is None and resp.get("result") is not None:
            return "added"
        if "duplicate" in (resp.get("error") or "").lower():
            return "duplicate"
        return "failed"
    except Exception:
        return "offline"

def anki_running():
    try:
        r = subprocess.run(["curl","-s","--max-time","2",ANKI_URL], capture_output=True, timeout=3)
        return r.returncode == 0
    except Exception:
        return False

# ── Durable Anki queue ─────────────────────────────────────────────────────────
# Cards are processed once per response and then discarded — so if Anki happens to be
# closed (or unreachable) when a session runs, the cards were silently LOST. That's the
# worst failure for a retention system. Instead, any card that fails to add is persisted
# to pending-anki.json and flushed automatically the next time Anki is reachable.

PENDING_ANKI_PATH = os.path.join(VAULT, "90-Sessions", "pending-anki.json")

def _load_pending_anki():
    try:
        with open(PENDING_ANKI_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []

def _save_pending_anki(cards):
    try:
        save_json(PENDING_ANKI_PATH, cards)
    except Exception:
        pass

def queue_anki_card(front, back, tags=None):
    """Persist a card that couldn't be added now (Anki unreachable) for a later flush."""
    cards = _load_pending_anki()
    cards.append({"front": front, "back": back, "tags": tags or []})
    _save_pending_anki(cards)

def add_or_queue_anki(front, back, tags=None):
    """Add to Anki. Returns 'added' | 'duplicate' (already in deck — not queued) | 'queued'
    (Anki unreachable — persisted for a later flush). Duplicates are NOT queued, so they can't
    pile up in the pending file retrying forever."""
    status = add_anki_card(front, back, tags=tags)
    if status in ("added", "duplicate"):
        return status
    queue_anki_card(front, back, tags=tags)
    return "queued"

def flush_pending_anki():
    """Add any queued cards if Anki is now reachable. Drops cards that are already in the deck
    (duplicates) so the queue can't grow unboundedly. Returns count actually added."""
    pending = _load_pending_anki()
    if not pending or not anki_running():
        return 0
    kept, flushed = [], 0
    for c in pending:
        status = add_anki_card(c.get("front",""), c.get("back",""), tags=c.get("tags"))
        if status == "added":
            flushed += 1
        elif status == "duplicate":
            pass  # already in deck — drop from the queue
        else:
            kept.append(c)  # offline/failed — keep for a later retry
    _save_pending_anki(kept)
    return flushed

# ── Session persistence ────────────────────────────────────────────────────────

SESSIONS_DIR = os.path.join(VAULT, "90-Sessions")

def sessions_dir():
    os.makedirs(SESSIONS_DIR, exist_ok=True)
    return SESSIONS_DIR

def session_path(track):
    return os.path.join(sessions_dir(), f"{track}-session.json")

def load_session(track):
    """Return {msgs, track} or None."""
    try:
        with open(session_path(track)) as f:
            data = json.load(f)
        if isinstance(data.get("msgs"), list) and len(data["msgs"]) > 0:
            return data
    except Exception:
        pass
    return None

def save_session(track, msgs):
    try:
        save_json(session_path(track), {"track": track, "msgs": msgs, "saved": str(date.today())})
        return True
    except Exception:
        return False

def archive_session(track):
    """Move current session to an archive file, then delete active."""
    src = session_path(track)
    if not os.path.exists(src):
        return
    try:
        archive_dir = os.path.join(sessions_dir(), "archive")
        os.makedirs(archive_dir, exist_ok=True)
        from datetime import datetime
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = os.path.join(archive_dir, f"{track}-{stamp}.json")
        import shutil
        shutil.move(src, dst)
    except Exception:
        pass

# ── Active lesson persistence ──────────────────────────────────────────────────

def active_lesson_path(track):
    """e.g. 90-Sessions/korean-active-lesson.md"""
    return os.path.join(sessions_dir(), f"{track}-active-lesson.md")

def read_active_lesson(track):
    try:
        with open(active_lesson_path(track)) as f:
            return f.read()
    except Exception:
        return ""

def clear_active_lesson(track):
    try:
        p = active_lesson_path(track)
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        pass

# ── HTSK live source (gold-standard: teach from the REAL lesson page) ──────────
# At the start of a fresh Korean session the server fetches the actual HTSK lesson
# page (mapped in htsk-urls.json), strips it to the lesson body, caches it to the
# vault, and injects it so the model teaches from verbatim source — not memory.

HTSK_URLS_PATH = os.path.join(SESSIONS_DIR, "htsk-urls.json")
HTSK_CACHE_DIR = os.path.join(VAULT, "10-Knowledge", "Korean", "HTSK-source")
# Canonical, pre-synthesized lessons (clean + accurate, drafted ahead of time). Preferred over the
# raw HTSK auto-extraction (which is noisy and sometimes drops content). The app SERVES these
# deterministically; the in-app model only drills on top.
SYNTH_LESSON_DIR = os.path.join(VAULT, "10-Knowledge", "Korean", "Lessons")
KOREAN_LESSON_PATH = os.path.join(SESSIONS_DIR, "korean-lesson.json")
_HTSK_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"

def synthesized_lesson(unit, lesson):
    """Return the pre-synthesized canonical lesson markdown, or None if not drafted yet."""
    try:
        with open(os.path.join(SYNTH_LESSON_DIR, f"u{unit}l{lesson}.md")) as f:
            return f.read()
    except Exception:
        return None

def _lesson_vocab(unit, lesson):
    """Parse the (server-owned) synthesized lesson's Vocabulary table into (kor, eng) pairs.
    Lets the server card vocab DETERMINISTICALLY from the lesson itself instead of relying on the
    model to emit a well-formed VOCAB block. Combined rows like 'A / B' = 'x / y' are split."""
    body = synthesized_lesson(unit, lesson)
    if not body:
        return []
    pairs, in_vocab = [], False
    for line in body.split("\n"):
        s = line.strip()
        if s.startswith("#"):
            in_vocab = "vocab" in s.lower()  # enter the section on a "## Vocabulary" heading, leave on the next heading
            continue
        if not in_vocab or not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 2:
            continue
        kor, eng = cells[0], cells[1]
        if not kor or not eng or set(kor) <= set("-: "):       # separator row
            continue
        if "kor" in kor.lower() and "eng" in eng.lower():       # header row
            continue
        # A range like "월요일 … 일요일" = "Monday … Sunday" can't be atomized into one card — skip it
        # (the lesson table should list such sets individually if they're meant to be carded).
        if "…" in kor or "..." in kor:
            continue
        if "/" in kor:
            # Split an aligned "A / B" row into separate cards — but ONLY if it splits cleanly.
            # Reject splits that tear a parenthetical with an internal slash (e.g. kor "형 / 오빠",
            # eng "older brother (male / female speaker)" would mis-split into "older brother (male"
            # + "female speaker)"). A torn paren leaves unbalanced ()s in a part → skip the row
            # entirely rather than emit a garbled card.
            ks = [k.strip() for k in kor.split("/")]
            es = [e.strip() for e in eng.split("/")]
            balanced = lambda x: x.count("(") == x.count(")")
            if (len(ks) == len(es) and all(ks) and all(es)
                    and all(balanced(p) for p in ks + es)):
                pairs.extend(zip(ks, es))
            continue  # multi-term Korean front never becomes a single card
        pairs.append((kor, eng))
    return pairs

def get_korean_lesson():
    try:
        with open(KOREAN_LESSON_PATH) as f:
            d = json.load(f)
        return int(d.get("unit", 1)), int(d.get("lesson", 1))
    except Exception:
        return 1, 1

def _htsk_mapped():
    """{unit: highest mapped lesson} from htsk-urls.json — the curriculum's current extent. Defines
    how far the pointer can advance and which units the progress strip renders. Falls back to Unit 1
    (L1–25) if the map can't be read."""
    try:
        with open(HTSK_URLS_PATH) as f:
            urls = json.load(f)
    except Exception:
        return {1: 25}
    per = {}
    for k in urls:
        m = re.match(r"u(\d+)l(\d+)$", k)
        if m:
            u, l = int(m.group(1)), int(m.group(2))
            per[u] = max(per.get(u, 0), l)
    return per or {1: 25}

def _next_htsk(unit, lesson, mapped):
    """Lesson to serve AFTER completing (unit, lesson): next lesson in the unit, else roll to the
    next mapped unit's L1, else stay put (end of mapped curriculum)."""
    if lesson < mapped.get(unit, 0):
        return (unit, lesson + 1)
    later = sorted(u for u in mapped if u > unit)
    return (later[0], 1) if later else (unit, lesson)

def korean_curriculum():
    """Ordered curriculum extent for the UI: [{'unit': u, 'lessons': n}, ...] from htsk-urls.json."""
    mapped = _htsk_mapped()
    return [{"unit": u, "lessons": mapped[u]} for u in sorted(mapped)]

def current_korean_lesson():
    """The (unit, lesson) to teach now — the lesson AFTER the highest COMPLETED one, rolling ACROSS
    units and bounded by the mapped curriculum (htsk-urls.json). Defaults to the first mapped lesson.
    Derived from progress so it AUTO-ADVANCES as lessons complete; the next session always loads the
    right page with no manual pointer to drift.

    COMPLETION GATE (server-enforced): a lesson advances once the tutor has JUDGED it — status
    'mastered', 'needs_review' (studied but shaky), or 'pending_mastery' (a same-day mastery claim).
    A shaky lesson does NOT block new material — it stays in the spaced warm-up rotation. Only a
    plain 'in_progress' (incomplete/abandoned session, no judgment) is re-served. The "New lesson"
    button (advance_korean_lesson) is the deterministic override for that last case."""
    mapped = _htsk_mapped()
    best = None  # highest completed (unit, lesson), by natural order
    for it in load_progress().get("korean", {}).get("items", []):
        m = re.match(r"htsk-u(\d+)-l(\d+)\b", (it.get("id") or ""))
        # "done — advance past it" = tutor JUDGED it (mastered / pending_mastery / needs_review).
        # A plain 'in_progress' (abandoned session) is NOT counted, so it's re-served.
        if m and (it.get("status") in ("mastered", "needs_review") or it.get("pending_mastery")):
            key = (int(m.group(1)), int(m.group(2)))
            if best is None or key > best:
                best = key
    if best is None:
        return (min(mapped), 1)
    return _next_htsk(best[0], best[1], mapped)

def _korean_lesson_tag():
    """The `htsk-uU-lL` tag for the lesson being drilled THIS session (the pointer set at session
    start). Stamped on every Korean Anki card — including the model-driven VOCAB/ANKI_CARDS paths —
    so per-lesson maturity (korean_lesson_maturity) has a complete, uniform index to read."""
    u, l = get_korean_lesson()
    return f"htsk-u{u}-l{l}"

def set_korean_lesson(unit, lesson):
    try:
        save_json(KOREAN_LESSON_PATH, {"unit": int(unit), "lesson": int(lesson)})
    except Exception:
        pass

def advance_korean_lesson():
    """Deterministically advance past the ACTIVE Korean lesson — the user-driven 'New lesson'
    escape hatch, independent of the tutor's PROGRESS judgment. Marks the lesson currently being
    served (the pointer, set at session start) as done so current_korean_lesson() moves on, then
    returns the next (unit, lesson). Idempotent: if the tutor already recorded the lesson as done,
    this changes nothing (no double-skip)."""
    unit, lesson = get_korean_lesson()
    record_progress("korean", {"id": f"htsk-u{unit}-l{lesson}", "status": "mastered"})
    nxt = current_korean_lesson()
    set_korean_lesson(*nxt)
    return nxt

def htsk_url(unit, lesson):
    try:
        with open(HTSK_URLS_PATH) as f:
            urls = json.load(f)
        return urls.get(f"u{unit}l{lesson}")
    except Exception:
        return None

def _strip_html(html):
    """Extract the WordPress entry-content body and convert it to readable MARKDOWN (stdlib only),
    preserving headings and tables so the verbatim lesson displays cleanly."""
    import re, html as _html
    start = html.find('class="entry-content"')
    if start != -1:
        div = html.rfind("<div", 0, start)
        if div != -1:
            start = div
        end = html.find("<footer", start)
        html = html[start:end if end != -1 else len(html)]
    html = re.sub(r"(?is)<(script|style|noscript|iframe|figure|figcaption)[^>]*>.*?</\1>", " ", html)
    notag = lambda s: _html.unescape(re.sub(r"\s+", " ", re.sub(r"(?is)<[^>]+>", " ", s))).strip()

    def conv_table(mt):
        rows = re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", mt.group(0))
        out = []
        for i, row in enumerate(rows):
            cells = [notag(c) for c in re.findall(r"(?is)<t[hd][^>]*>(.*?)</t[hd]>", row)]
            if not cells:
                continue
            out.append("| " + " | ".join(cells) + " |")
            if i == 0:
                out.append("| " + " | ".join("---" for _ in cells) + " |")
        return "\n\n" + "\n".join(out) + "\n\n"
    html = re.sub(r"(?is)<table[^>]*>.*?</table>", conv_table, html)
    html = re.sub(r"(?is)<h[1-6][^>]*>(.*?)</h[1-6]>", lambda m: "\n\n## " + notag(m.group(1)) + "\n\n", html)
    html = re.sub(r"(?is)<(strong|b)[^>]*>(.*?)</\1>", lambda m: " **" + notag(m.group(2)) + "** ", html)
    html = re.sub(r"(?is)<(em|i)[^>]*>(.*?)</\1>", lambda m: " *" + notag(m.group(2)) + "* ", html)
    html = re.sub(r"(?is)<li[^>]*>(.*?)</li>", lambda m: "\n- " + notag(m.group(1)), html)
    html = re.sub(r"(?is)<br\s*/?>", "\n", html)
    html = re.sub(r"(?is)</(p|div|h[1-6])>", "\n\n", html)
    html = re.sub(r"(?is)<[^>]+>", " ", html)
    html = _html.unescape(html)
    html = re.sub(r"[ \t]+", " ", html)
    html = re.sub(r"\n[ \t]+", "\n", html)
    # Drop known HTSK cruft lines (translation banner, workbook/video promos)
    keep = []
    for ln in html.split("\n"):
        low = ln.strip().lower()
        if (not low or "click here for a workbook" in low or "this lesson is also available in" in low
                or low.startswith("the following video") or "youtube" in low or "patreon" in low):
            keep.append("" if not low else "")
            continue
        keep.append(ln)
    html = re.sub(r"\n{3,}", "\n\n", "\n".join(keep))
    return html.strip()

def _clean_jina(md):
    """Trim Jina Reader's metadata header and HTSK footer/promo cruft from its markdown."""
    import re
    # Jina prepends "Title:/URL Source:/Markdown Content:" — keep only what's after it
    m = re.search(r"(?im)^Markdown Content:\s*$", md)
    if m:
        md = md[m.end():]
    keep, cut = [], ("there are 1250 example sentences", "round 1 | round 2", "want to try to create",
                     "want to practice", "want to apply", "you can download all of the vocabulary",
                     "20 second looks at raw korea", "analyzing korean signs", "sentence practice",
                     "dictation practice", "this lesson is also available in", "click here for a workbook")
    for ln in md.split("\n"):
        low = ln.strip().lower()
        if any(c in low for c in cut):
            continue
        # drop bare markdown links/images that Jina leaves (nav)
        if re.fullmatch(r"\s*!?\[[^\]]*\]\([^)]*\)\s*", ln):
            continue
        keep.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(keep)).strip()

def htsk_fetch_lesson(unit, lesson):
    """Return the lesson text from HTSK, cached in the vault. Primary fetch is Jina Reader
    (r.jina.ai → complete, clean markdown — far more reliable than scraping); falls back to a
    direct curl + local HTML strip if Jina is unavailable. None if both fail."""
    key = f"u{unit}l{lesson}"
    cache = os.path.join(HTSK_CACHE_DIR, f"{key}.md")
    try:
        with open(cache) as f:
            return f.read()
    except Exception:
        pass
    url = htsk_url(unit, lesson)
    if not url:
        return None
    text = None
    # Primary: Jina Reader — returns the full page as clean markdown.
    try:
        r = subprocess.run(["curl", "-sL", "--max-time", "40", "https://r.jina.ai/" + url],
                           capture_output=True, text=True, timeout=45)
        out = _clean_jina(r.stdout or "")
        if len(out) > 800:
            text = out
    except Exception:
        pass
    # Fallback: direct fetch + local HTML→markdown strip.
    if not text:
        try:
            r = subprocess.run(["curl", "-sL", "--max-time", "20", "-A", _HTSK_UA, url],
                               capture_output=True, text=True, timeout=25)
            stripped = _strip_html(r.stdout or "")
            if len(stripped) > 500:
                text = stripped
        except Exception:
            pass
    if not text:
        return None
    os.makedirs(HTSK_CACHE_DIR, exist_ok=True)
    body = f"# HTSK source — Unit {unit} Lesson {lesson}\nSource: {url}\n\n{text}"
    try:
        with open(cache, "w") as f:
            f.write(body)
    except Exception:
        pass
    return body

# ── Progress store (server-owned ground truth) ─────────────────────────────────
# progress.json is written ONLY by the server, never by Claude. Claude proposes
# updates via PROGRESS: protocol blocks; the server records them as fact.
# No scoring — status is explicit (Claude's honest judgment), the server timestamps
# and counts reviews. Retention for Korean comes from Anki (FSRS); other tracks
# use recency.

PROGRESS_PATH = os.path.join(SESSIONS_DIR, "progress.json")
PREREQS_PATH = os.path.join(SESSIONS_DIR, "prereqs.json")
APPS_PATH = os.path.join(SESSIONS_DIR, "applications.json")
TRACKS = ["korean", "se", "dsa", "career", "review"]
VALID_STATUS = ("in_progress", "needs_review", "mastered")

def _empty_progress():
    return {t: {"items": []} for t in TRACKS}

def load_progress():
    try:
        with open(PROGRESS_PATH) as f:
            data = json.load(f)
        for t in TRACKS:
            data.setdefault(t, {"items": []})
            data[t].setdefault("items", [])
        return data
    except Exception:
        return _empty_progress()

def _save_progress(data):
    try:
        save_json(PROGRESS_PATH, data)
        return True
    except Exception:
        return False

def record_progress(track, item):
    """item: {id, title, status?}. No scoring — status is Claude's explicit honest
    judgment (in_progress | needs_review | mastered). Server timestamps + counts reviews.

    MASTERY GATE (server-enforced): "mastered" only sticks once the item has been
    retrieved on >= 2 distinct days. A same-day mastery claim is recorded as
    in_progress + pending_mastery and scheduled for a next-day confirmation
    retrieval — cramming can't produce a 'mastered' the schedule then ignores."""
    if track not in TRACKS:
        return None
    data = load_progress()
    items = data[track]["items"]
    iid = item.get("id") or (item.get("title", "").lower().replace(" ", "-")[:48])
    if not iid:
        return None
    today = str(date.today())
    status = item.get("status")
    if status not in VALID_STATUS:
        status = None  # leave existing / default to in_progress
    existing = next((x for x in items if x.get("id") == iid), None)

    if existing:
        if existing.get("last_reviewed") != today:
            existing["days_reviewed"] = existing.get("days_reviewed", 1) + 1
        else:
            existing.setdefault("days_reviewed", 1)
        existing["last_reviewed"] = today
        existing["reviews"] = existing.get("reviews", 0) + 1
        if item.get("title"):
            existing["title"] = item["title"]
        if status:
            if status == "mastered" and existing.get("days_reviewed", 1) < 2:
                existing["status"] = "in_progress"
                existing["pending_mastery"] = True
            else:
                existing["status"] = status
                existing.pop("pending_mastery", None)
        stored = existing
    else:
        gated = status == "mastered"  # brand-new item can't be mastered same-day
        new_item = {
            "id": iid,
            "title": item.get("title", iid),
            "first_seen": today,
            "last_reviewed": today,
            "reviews": 1,
            "days_reviewed": 1,
            "status": "in_progress" if gated else (status or "in_progress"),
        }
        if gated:
            new_item["pending_mastery"] = True
        items.append(new_item)
        stored = new_item

    _save_progress(data)
    return stored

def migrate_progress():
    """One-time data upgrade at startup: backfill days_reviewed; demote unconfirmed 'mastered' to
    pending; and the COMPLETION GATE — a Korean lesson studied across >=2 distinct days that's still
    'in_progress' means the tutor never emitted a completion judgment, so the server promotes it to
    'needs_review'. This makes real study always register (and the lesson pointer advance) without
    depending on a soft prompt directive. It never touches the lesson currently being served, and never
    fabricates 'mastered' (that still requires a real later-day retrieval)."""
    data = load_progress()
    changed = False
    for t in TRACKS:
        for it in data[t]["items"]:
            if "days_reviewed" not in it:
                spread = days_since(it.get("first_seen", "")) - days_since(it.get("last_reviewed", ""))
                it["days_reviewed"] = 2 if spread >= 1 else 1
                changed = True
            if it.get("status") == "mastered" and it.get("days_reviewed", 1) < 2:
                it["status"] = "in_progress"
                it["pending_mastery"] = True
                changed = True
    # Completion gate (Korean lessons): promote lingering, genuinely-studied 'in_progress' lessons.
    try:
        _cu, _cl = get_korean_lesson()
        _current_id = f"htsk-u{_cu}-l{_cl}"
    except Exception:
        _current_id = ""
    for it in data["korean"]["items"]:
        if (it.get("status") == "in_progress" and it.get("days_reviewed", 1) >= 2
                and it.get("id") != _current_id):
            it["status"] = "needs_review"
            changed = True
    if changed:
        _save_progress(data)

def progress_summary():
    """Per-track counts for the dashboard, all derived from progress.json (server facts)."""
    data = load_progress()
    out = {}
    for t in TRACKS:
        items = data[t]["items"]
        out[t] = {
            "total": len(items),
            "mastered": sum(1 for i in items if i.get("status") == "mastered"),
            "in_progress": sum(1 for i in items if i.get("status") == "in_progress"),
            "needs_review": sum(1 for i in items if i.get("status") == "needs_review"),
        }
    return out

def days_since(iso_date):
    try:
        from datetime import datetime
        d = datetime.strptime(iso_date, "%Y-%m-%d").date()
        return (date.today() - d).days
    except Exception:
        return 9999

# ── Spaced retrieval scheduler (all tracks, server-owned) ──────────────────────
# Expanding intervals keyed to how many DISTINCT DAYS an item has been retrieved on.
# Same-day repetitions (massed practice) don't advance the schedule — only spaced
# retrievals do. needs_review and pending-mastery items are due immediately/next day.
# Korean still defers to Anki (FSRS) when it's running; this is the fallback and the
# scheduler for SE/career/review items, which previously had only flat 4-day recency.

REVIEW_INTERVALS = [1, 2, 4, 8, 16, 32]  # days until next retrieval, by days_reviewed

def review_interval(item):
    if item.get("status") == "needs_review":
        return 0  # due immediately
    if item.get("pending_mastery"):
        return 1  # claimed mastery must be confirmed by delayed retrieval
    n = max(1, item.get("days_reviewed", 1))
    return REVIEW_INTERVALS[min(n - 1, len(REVIEW_INTERVALS) - 1)]

def days_until_due(item):
    return review_interval(item) - days_since(item.get("last_reviewed", ""))

def is_due(item):
    return days_until_due(item) <= 0

# ── Prerequisite graph (lazy — edges discovered as topics are taught) ──────────
# prereqs.json: {track: {item_id: [prereq_id, ...]}}. Claude emits PREREQ: blocks;
# the server stores edges as they're discovered. No upfront authoring.

def load_prereqs():
    try:
        with open(PREREQS_PATH) as f:
            return json.load(f)
    except Exception:
        return {t: {} for t in TRACKS}

def record_prereqs(track, item_id, prereqs):
    if track not in TRACKS or not item_id:
        return
    data = load_prereqs()
    data.setdefault(track, {})
    existing = set(data[track].get(item_id, []))
    existing.update(p for p in (prereqs or []) if p)
    data[track][item_id] = sorted(existing)
    try:
        save_json(PREREQS_PATH, data)
    except Exception:
        pass

def readiness(track):
    """Given the lazily-built graph + progress, return (ready, blocked) topic id lists.
    ready = known prereqs all mastered but the item itself isn't yet."""
    graph = load_prereqs().get(track, {})
    prog = {i["id"]: i.get("status") for i in load_progress().get(track, {}).get("items", [])}
    ready, blocked = [], []
    for item_id, reqs in graph.items():
        if prog.get(item_id) == "mastered":
            continue
        unmet = [r for r in reqs if prog.get(r) != "mastered"]
        if unmet:
            blocked.append({"id": item_id, "missing": unmet})
        else:
            ready.append(item_id)
    return ready, blocked

def _format_prereqs_for_context(track):
    graph = load_prereqs().get(track, {})
    if not graph:
        return "No prerequisite edges recorded yet."
    ready, blocked = readiness(track)
    lines = []
    for item_id, reqs in graph.items():
        lines.append(f"- {item_id} requires: {', '.join(reqs) if reqs else '(none)'}")
    out = "\n".join(lines)
    if ready:
        out += f"\n\nREADY TO LEARN (prereqs met): {', '.join(ready)}"
    if blocked:
        out += "\n\nBLOCKED: " + "; ".join(f"{b['id']} (needs {', '.join(b['missing'])})" for b in blocked)
    return out

# ── Application tracker (career) ───────────────────────────────────────────────
# applications.json: list of structured entries. Claude emits CAREER_UPDATE: blocks.

VALID_STAGES = ("researching", "applied", "screen", "onsite", "offer", "rejected")

def load_applications():
    try:
        with open(APPS_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []

def record_application(entry):
    """Upsert by (company, role). entry: {company, role?, stage?, next_action?, next_action_date?, notes?}"""
    company = (entry.get("company") or "").strip()
    if not company:
        return None
    role = (entry.get("role") or "").strip()
    stage = entry.get("stage")
    if stage and stage not in VALID_STAGES:
        stage = None
    apps = load_applications()
    today = str(date.today())
    match = next((a for a in apps if a.get("company","").lower()==company.lower()
                  and a.get("role","").lower()==role.lower()), None)
    if match:
        if stage: match["stage"] = stage
        for k in ("next_action", "next_action_date", "notes"):
            if entry.get(k) is not None:
                match[k] = entry[k]
        if stage == "applied" and not match.get("date_applied"):
            match["date_applied"] = today
        match["updated"] = today
        stored = match
    else:
        stored = {
            "company": company, "role": role,
            "stage": stage or "researching",
            "date_applied": today if stage == "applied" else "",
            "next_action": entry.get("next_action", ""),
            "next_action_date": entry.get("next_action_date", ""),
            "notes": entry.get("notes", ""),
            "updated": today,
        }
        apps.append(stored)
    try:
        save_json(APPS_PATH, apps)
    except Exception:
        pass
    return stored

def applications_summary():
    apps = load_applications()
    by_stage = {s: 0 for s in VALID_STAGES}
    for a in apps:
        st = a.get("stage", "researching")
        by_stage[st] = by_stage.get(st, 0) + 1
    # "Sent" = anything past researching
    sent = sum(v for s, v in by_stage.items() if s != "researching")
    return {"total": len(apps), "sent": sent, "by_stage": by_stage}

def _format_applications_for_context():
    apps = load_applications()
    if not apps:
        return "No applications tracked yet."
    lines = []
    for a in apps:
        na = f" → next: {a['next_action']}" + (f" ({a['next_action_date']})" if a.get('next_action_date') else "") if a.get("next_action") else ""
        lines.append(f"- {a.get('company')} — {a.get('role','')} [{a.get('stage')}]{na}")
    return "\n".join(lines)

# ── Anki review signals (Korean only; FSRS-driven; degrades gracefully) ────────

def _anki_call(action, params=None):
    payload = json.dumps({"action": action, "version": 6, "params": params or {}})
    r = subprocess.run(
        ["curl", "-s", "--max-time", "2", "-X", "POST", ANKI_URL,
         "-H", "Content-Type: application/json", "-d", payload],
        capture_output=True, text=True, timeout=4
    )
    return json.loads(r.stdout)

def anki_review_stats():
    """Due count + reviews this week in the Personal OS deck. available=False if offline."""
    deck = ANKI_DECK
    try:
        due = _anki_call("findCards", {"query": f'deck:"{deck}" is:due'})
        recent = _anki_call("findCards", {"query": f'deck:"{deck}" rated:7'})
        return {
            "available": True,
            "due": len(due.get("result", []) or []),
            "reviewed_week": len(recent.get("result", []) or []),
        }
    except Exception:
        return {"available": False, "due": 0, "reviewed_week": 0}

def _anki_clean(s):
    """Strip a card field/side down to readable text: drop [sound:] refs, <style>/<script>, and tags."""
    if not s:
        return ""
    import html as _htmlmod
    s = re.sub(r"\[sound:[^\]]*\]", "", s)        # audio file refs
    s = re.sub(r"\[anki:[^\]]*\]", "", s)          # TTS/playback markers, e.g. [anki:play:q:0]
    s = re.sub(r"(?is)<(style|script)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?is)<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", _htmlmod.unescape(s)).strip()

def _anki_card_text(cur):
    """(front, back, has_audio) for a guiCurrentCard result — taken from the card's RENDERED
    question/answer so it matches exactly what Anki shows, for ANY note type (not just 2-field
    Basic). Anki's answer HTML is question + <hr id=answer> + back, so we keep only the back half.
    Falls back to the first two raw fields if the rendered sides are unavailable."""
    q = cur.get("question") or ""
    a = cur.get("answer") or ""
    has_audio = any(m in q or m in a for m in ("[sound:", "[anki:play", "[anki:tts"))
    parts = re.split(r"(?is)<hr[^>]*\bid=[\"']?answer[\"']?[^>]*>", a)
    back_html = parts[-1] if len(parts) > 1 else a
    front, back = _anki_clean(q), _anki_clean(back_html)
    if (not front or not back) and cur.get("fields"):
        fields = sorted(cur["fields"].items(), key=lambda kv: kv[1].get("order", 0))
        vals = [v.get("value", "") for _, v in fields]
        front = front or _anki_clean(vals[0] if vals else "")
        back = back or _anki_clean(vals[1] if len(vals) > 1 else "")
    return front, back, has_audio

def anki_deck_counts(deck=ANKI_DECK):
    """New / Learning / Review counts for the deck (+ its sub-decks), matching Anki's deck screen."""
    try:
        all_decks = _anki_call("deckNames").get("result", []) or []
        scope = [d for d in all_decks if d == deck or d.startswith(deck + "::")] or [deck]
        ds = _anki_call("getDeckStats", {"decks": scope}).get("result", {}) or {}
        n = l = r = 0
        for _id, dd in ds.items():
            n += dd.get("new_count", 0); l += dd.get("learn_count", 0); r += dd.get("review_count", 0)
        return {"new": n, "learn": l, "review": r}
    except Exception:
        return {"new": 0, "learn": 0, "review": 0}

def anki_health(deck=ANKI_DECK):
    """Rich Anki readout via AnkiConnect: due, reviewed this week, total / mature / new / leech counts,
    mature %, and the card currently open in the reviewer. available=False if Anki is offline."""
    if not anki_running():
        return {"available": False}
    def count(query):
        try:
            return len(_anki_call("findCards", {"query": query}).get("result", []) or [])
        except Exception:
            return 0
    q = f'deck:"{deck}"'
    total = count(q)
    mature = count(q + " prop:ivl>=21")
    stats = {
        "available": True, "deck": deck, "total": total,
        "due": count(q + " is:due"),
        "mature": mature,
        "new": count(q + " is:new"),
        "leeches": count(q + " tag:leech"),
        "reviewed_week": count(q + " rated:7"),
        "added_week": count(q + " added:7"),
        "mature_pct": round(100 * mature / total) if total else 0,
        "current": None,
    }
    stats["young"] = max(0, total - stats["new"] - mature)
    # New / Learning / Review — the exact trio Anki shows on the deck screen (respecting daily limits),
    # aggregated across the deck AND its sub-decks so it matches the parent row.
    _c = anki_deck_counts(deck)
    stats["new_count"], stats["learn_count"], stats["review_count"] = _c["new"], _c["learn"], _c["review"]
    try:
        cur = _anki_call("guiCurrentCard").get("result")
        if isinstance(cur, dict):
            f, b, _ = _anki_card_text(cur)
            stats["current"] = {"deck": cur.get("deckName", ""), "front": f, "back": b}
    except Exception:
        pass
    return stats

def korean_lesson_maturity(deck=ANKI_DECK):
    """Per-lesson SRS maturity for the Korean track: for each mapped htsk-uU-lN, how many of its Anki
    cards are MATURE (interval >= 21d, Anki's own threshold). Read-only — feeds a non-destructive
    ✦ indicator on the lesson strip so a 'mastered' lesson whose vocab has actually stuck to
    long-term memory is visually distinguished from one only recently learned. Never changes
    progress/mastery state (that stays tutor-judged); this is a view on top.

    Cards are matched by BOTH the plain lesson tag and the legacy `item:` form so no card is
    missed. mature=all → the lesson's vocab is fully consolidated."""
    if not anki_running():
        return {}
    def count(query):
        try:
            return len(_anki_call("findCards", {"query": query}).get("result", []) or [])
        except Exception:
            return 0
    out = {}
    for u, maxl in _htsk_mapped().items():
        for n in range(1, maxl + 1):
            tag = f"htsk-u{u}-l{n}"
            sel = f'(tag:{tag} OR tag:item:{tag})'
            total = count(f'deck:"{deck}" {sel}')
            if not total:
                continue
            mature = count(f'deck:"{deck}" {sel} prop:ivl>=21')
            out[f"u{u}l{n}"] = {"total": total, "mature": mature,
                                "mature_pct": round(100 * mature / total),
                                "consolidated": mature == total}
    return out

def _anki_current():
    """Parse the card currently in the Anki reviewer (guiCurrentCard) into a compact dict, or None."""
    try:
        cur = _anki_call("guiCurrentCard").get("result")
    except Exception:
        return None
    if not isinstance(cur, dict):
        return None
    front, back, has_audio = _anki_card_text(cur)
    return {
        "cardId": cur.get("cardId"),
        "front": front,
        "back": back,
        "hasAudio": has_audio,
        "deck": cur.get("deckName", ""),
        "buttons": cur.get("buttons", []) or [],
        "nextReviews": cur.get("nextReviews", []) or [],
    }

def anki_review_start(deck=ANKI_DECK):
    """Open Anki's reviewer on the deck and return the current card. Drives the in-app reviewer."""
    if not anki_running():
        return {"available": False}
    try:
        _anki_call("guiDeckReview", {"name": deck})
    except Exception:
        return {"available": False}
    prewarm_explain()  # boot a Haiku process now so 💡 is instant during the session
    return {"available": True, "card": _anki_current(), "counts": anki_deck_counts(deck)}

def anki_review_show():
    """Flip the current card to its answer side (needed before it can be graded)."""
    try:
        _anki_call("guiShowAnswer")
    except Exception:
        pass
    return {"card": _anki_current()}

def anki_review_answer(ease):
    """Grade the current card (ease 1=Again, 2=Hard, 3=Good, 4=Easy), then return the next card."""
    try:
        ease = int(ease)
    except Exception:
        ease = 3
    ease = min(4, max(1, ease))
    try:
        _anki_call("guiAnswerCard", {"ease": ease})
    except Exception:
        pass
    return {"card": _anki_current(), "counts": anki_deck_counts()}

def anki_due_item_ids():
    """Return the set of Korean progress item ids that have due Anki cards, via card tags.
    Cards are tagged `item:<id>` when created. Empty set if Anki offline or untagged."""
    deck = ANKI_DECK
    try:
        due = _anki_call("findCards", {"query": f'deck:"{deck}" is:due'})
        card_ids = due.get("result", []) or []
        if not card_ids:
            return set()
        info = _anki_call("cardsInfo", {"cards": card_ids})
        ids = set()
        for c in info.get("result", []) or []:
            for tag in c.get("tags", []) or []:
                if tag.startswith("item:"):
                    ids.add(tag[len("item:"):])
        return ids
    except Exception:
        return set()

def review_agenda():
    """Server-computed agenda. Korean retention comes from Anki due state (FSRS);
    everything else uses the expanding-interval scheduler. needs_review and
    unconfirmed-mastery items always surface."""
    data = load_progress()
    due_korean = anki_due_item_ids()
    anki_live = bool(due_korean) or anki_review_stats()["available"]
    agenda = []
    for t in TRACKS:
        for it in data[t]["items"]:
            iid = it.get("id", "")
            reason = None
            if it.get("status") == "needs_review":
                reason = "marked needs-review"
            elif it.get("pending_mastery") and is_due(it):
                reason = "mastery claimed — confirm with delayed retrieval"
            elif t == "korean" and anki_live:
                if iid in due_korean:
                    reason = "Anki card due"
            elif is_due(it):
                reason = f"retrieval due ({review_interval(it)}d interval elapsed)"
            if reason:
                agenda.append({
                    "track": t,
                    "title": it.get("title", iid or "?"),
                    "days_since": days_since(it.get("last_reviewed", "")),
                    "status": it.get("status", "in_progress"),
                    "reason": reason,
                })
    agenda.sort(key=lambda a: -a["days_since"])
    return agenda

# ── Git backup (vault snapshot after each session checkpoint) ──────────────────

def git_backup(message="session checkpoint"):
    """Commit the vault to git so progress is never lost. Runs in a thread; best-effort."""
    def _run():
        try:
            if not os.path.isdir(os.path.join(VAULT, ".git")):
                subprocess.run(["git", "init"], cwd=VAULT, capture_output=True, timeout=10)
                subprocess.run(["git", "add", "-A"], cwd=VAULT, capture_output=True, timeout=15)
                subprocess.run(["git", "commit", "-m", "initial vault snapshot"],
                               cwd=VAULT, capture_output=True, timeout=15)
                return
            subprocess.run(["git", "add", "-A"], cwd=VAULT, capture_output=True, timeout=15)
            # Only commit if there are staged changes
            diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=VAULT, capture_output=True, timeout=10)
            if diff.returncode != 0:
                subprocess.run(["git", "commit", "-m", message], cwd=VAULT, capture_output=True, timeout=15)
        except Exception:
            pass
    threading.Thread(target=_run, daemon=True).start()

# ── Accountability (daily completion tracking) ─────────────────────────────────
# daily-log.json records, per day, which tracks you actually showed up for. The
# server marks a track done when a real session completes — it can't be faked, and
# unlike pre-generated lessons it never goes stale. "Missed" is computed: a past day
# (after you started) with no completion. Today is "pending" until done.

DAILY_LOG_PATH = os.path.join(SESSIONS_DIR, "daily-log.json")

def load_daily_log():
    try:
        with open(DAILY_LOG_PATH) as f:
            data = json.load(f)
        data.setdefault("start_date", str(date.today()))
        data.setdefault("days", {})
        return data
    except Exception:
        return {"start_date": str(date.today()), "days": {}}

def _save_daily_log(data):
    try:
        save_json(DAILY_LOG_PATH, data)
    except Exception:
        pass

def mark_daily_activity(track):
    """Mark today complete for a track. Called by the server when a real session ends."""
    if track not in DAILY_TRACKS:
        return
    data = load_daily_log()
    today = str(date.today())
    day = data["days"].setdefault(today, {})
    day[track] = True
    _save_daily_log(data)

def _date_range(start_iso, end_iso):
    from datetime import datetime, timedelta
    try:
        s = datetime.strptime(start_iso, "%Y-%m-%d").date()
        e = datetime.strptime(end_iso, "%Y-%m-%d").date()
    except Exception:
        return []
    out, cur = [], s
    while cur <= e:
        out.append(str(cur))
        cur += timedelta(days=1)
    return out

def _streak(days_map, track, today_iso):
    """Consecutive completed days ending today (or yesterday if today not yet done)."""
    from datetime import datetime, timedelta
    try:
        cur = datetime.strptime(today_iso, "%Y-%m-%d").date()
    except Exception:
        return 0
    # If today isn't done yet, the streak is still alive if yesterday was — count from yesterday
    if not days_map.get(today_iso, {}).get(track):
        cur = cur - timedelta(days=1)
    streak = 0
    while True:
        iso = str(cur)
        if days_map.get(iso, {}).get(track):
            streak += 1
            cur -= timedelta(days=1)
        else:
            break
    return streak

def daily_history(window=35):
    """Per-track status for the last `window` days. Status ∈ done|missed|pending|untracked."""
    data = load_daily_log()
    days_map = data["days"]
    start = data["start_date"]
    today = str(date.today())
    from datetime import datetime, timedelta
    end_d = datetime.strptime(today, "%Y-%m-%d").date()
    start_window = str(end_d - timedelta(days=window - 1))
    # Don't show days before you started tracking
    range_start = max(start_window, start) if start else start_window
    dates = _date_range(range_start, today)

    rows = {}
    for track in DAILY_TRACKS:
        cells = []
        for iso in dates:
            done = days_map.get(iso, {}).get(track, False)
            if done:
                status = "done"
            elif iso == today:
                status = "pending"
            elif iso < start:
                status = "untracked"
            else:
                status = "missed"
            cells.append({"date": iso, "status": status})
        rows[track] = {
            "cells": cells,
            "streak": _streak(days_map, track, today),
            "done_total": sum(1 for c in cells if c["status"] == "done"),
            "missed_total": sum(1 for c in cells if c["status"] == "missed"),
        }
    return {"start_date": start, "today": today, "tracks": rows, "dates": dates}

# ── Today's plan (server-decided sequencing) ───────────────────────────────────
# The server, not improvisation, decides what to do next today: tracks not yet done,
# ordered by due retrievals, staleness, and job-goal weight. With a job target ~3
# months out, SE and Career outrank Korean when otherwise tied.

GOAL_WEIGHT = {"dsa": 4, "se": 3, "career": 3, "korean": 1}

def todays_plan():
    log = load_daily_log()
    today = str(date.today())
    done_today = log["days"].get(today, {})
    prog = load_progress()

    def last_done(track):
        ds = [d for d, v in log["days"].items() if v.get(track)]
        return max(ds) if ds else None

    plan = []
    for t in DAILY_TRACKS:
        if done_today.get(t):
            continue
        due = sum(1 for i in prog[t]["items"] if is_due(i))
        ld = last_done(t)
        stale = days_since(ld) if ld else None
        reasons = []
        if due:
            reasons.append(f"{due} item{'s' if due != 1 else ''} due for retrieval")
        if stale is None:
            reasons.append("never started — biggest gap" if not prog[t]["items"] else "no completed day yet")
        elif stale >= 2:
            reasons.append(f"{stale} days since last session")
        score = due * 3 + min(stale if stale is not None else 7, 7) + GOAL_WEIGHT.get(t, 1) * 2
        plan.append({"track": t, "reason": "; ".join(reasons) or "keep the streak alive", "score": score})
    plan.sort(key=lambda p: -p["score"])
    return plan

def _format_progress_for_context(track):
    """Render this track's progress items as compact text for Claude's context. No scores."""
    data = load_progress()
    items = data.get(track, {}).get("items", [])
    if not items:
        return "None recorded yet."
    lines = []
    for it in items:
        d = days_until_due(it)
        due_txt = "DUE NOW" if d <= 0 else f"due in {d}d"
        pend = " — mastery claimed, must be confirmed by retrieval on a later day" if it.get("pending_mastery") else ""
        lines.append(f"- {it.get('title','?')} [{it.get('status','?')}, {it.get('reviews',0)} reviews over {it.get('days_reviewed',1)} day(s), last {it.get('last_reviewed','?')}, {due_txt}]{pend}")
    return "\n".join(lines)

def _due_for_review(track, limit=6):
    """Items due for retrieval — Korean defers to Anki (FSRS) when live; everything
    else (and the Korean fallback) uses the expanding-interval scheduler."""
    data = load_progress()
    items = data.get(track, {}).get("items", [])
    if track == "korean":
        due_ids = anki_due_item_ids()
        if due_ids:
            return [i.get("title","?") for i in items if i.get("id") in due_ids][:limit]
    due = [i for i in items if is_due(i)]
    due.sort(key=lambda i: days_until_due(i))  # most overdue first
    return [i.get("title","?") for i in due[:limit]]

# ── Cases (real projects woven into the curriculum) ────────────────────────────
# A "case" is one of Adam's real projects (the periodontist site, etc.), indexed by
# the SAME stable concept ids the curriculum/prereq graph uses — a CONTROLLED
# VOCABULARY, not freeform tags. The server reads each case's frontmatter and injects
# a compact index so the model can tie a case to a concept the moment it comes up, and
# flags cases whose concepts are active this session. Cases live in 10-Knowledge/Cases/.

CASES_DIR = "10-Knowledge/Cases"
_CASE_LIST_KEYS = ("tracks", "concepts")

def _parse_frontmatter(text):
    """Minimal stdlib YAML-ish frontmatter parser (no PyYAML dep). Supports scalars and
    list values written as [a, b, c] or, for known list keys, comma-separated."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    meta = {}
    for line in text[3:end].splitlines():
        if not line.strip() or ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip(), val.strip()
        if val.startswith("[") and val.endswith("]"):
            val = [v.strip() for v in val[1:-1].split(",") if v.strip()]
        elif key in _CASE_LIST_KEYS:
            val = [v.strip() for v in val.split(",") if v.strip()]
        meta[key] = val
    return meta, text[end+4:]

def load_cases():
    out = []
    for f in sorted(glob.glob(os.path.join(VAULT, CASES_DIR, "*.md"))):
        base = os.path.basename(f)
        if base.startswith("_") or base.lower() in ("readme.md", "index.md"):
            continue
        try:
            with open(f) as fh:
                meta, _ = _parse_frontmatter(fh.read())
        except Exception:
            continue
        def _aslist(v):
            return v if isinstance(v, list) else ([v] if v else [])
        out.append({
            "file": base,
            "title": meta.get("title", base[:-3]),
            "tracks": _aslist(meta.get("tracks")),
            "concepts": _aslist(meta.get("concepts")),
            "hook": meta.get("hook", ""),
            "status": meta.get("status", ""),
        })
    return out

def known_concept_ids():
    """The shared concept vocabulary across prereq graph, progress, and cases. New case
    tags should reuse these ids so cases and curriculum stay on one index."""
    ids = set()
    for graph in load_prereqs().values():
        for k, reqs in graph.items():
            ids.add(k); ids.update(reqs or [])
    prog = load_progress()
    for t in TRACKS:
        for it in prog[t]["items"]:
            if it.get("id"): ids.add(it["id"])
    for c in load_cases():
        ids.update(c["concepts"])
    return sorted(ids)

def _active_concepts(track):
    """Concept ids in play this session — unmastered progress items + prereq-ready topics.
    Used to flag which cases are relevant RIGHT NOW."""
    active = {i["id"] for i in load_progress().get(track, {}).get("items", [])
              if i.get("id") and i.get("status") in ("in_progress", "needs_review")}
    ready, _ = readiness(track)
    active.update(ready)
    return active

def _format_cases_for_context(track):
    cases = [c for c in load_cases() if (not c["tracks"] or track in c["tracks"])]
    if not cases:
        return ""
    active = _active_concepts(track)
    lines = []
    for c in cases:
        rel = " ← RELEVANT NOW" if active & set(c["concepts"]) else ""
        lines.append(f"- {c['title']}  [{', '.join(c['tracks']) or 'any'}]{rel}")
        if c["concepts"]:
            lines.append(f"    demonstrates: {', '.join(c['concepts'])}")
        if c["hook"]:
            lines.append(f"    {c['hook']}")
    return f"""
=== YOUR CASES (real projects — weave in as concrete examples + interview stories) ===
{chr(10).join(lines)}

WHEN you teach a concept a case demonstrates, ground it in what Adam actually built, and have
HIM explain how the concept showed up in his project — that explanation is the learning AND the
STAR story. To LOG a new case: do NOT auto-write it from the repo — interview him (problem,
what he built, key decisions/tradeoffs, what broke), then save to {CASES_DIR}/<slug>.md with
frontmatter: title, tracks, concepts, hook, status. Tag ONLY with concept ids that already
exist in the shared vocabulary below; if one is missing, create the id and emit PREREQ/PROGRESS
so cases and curriculum share one index. Flag any claim you cannot verify from the repo."""

BACKLOG_PATH = "Learning-Backlog.md"

def read_backlog():
    return read_file(BACKLOG_PATH, "")

def backlog_capture(text):
    """Append a captured item under the '📥 Capture' marker in Learning-Backlog.md (server-owned write)."""
    text = (text or "").strip()
    if not text:
        return False
    path = os.path.join(VAULT, BACKLOG_PATH)
    try:
        with open(path, encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return False
    item = f"- 📥 {text}  _(captured {date.today()})_"
    marker = "- 📥 _drop new links/topics here as they pop up…_"
    content = content.replace(marker, item + "\n" + marker, 1) if marker in content \
        else content.rstrip() + "\n" + item + "\n"
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return True
    except Exception:
        return False

# ── To-Do list ────────────────────────────────────────────────────────────────
# A real task list living alongside the learning backlog — the "one-stop shop" surface. Stored as
# markdown in To-Do.md in Obsidian Tasks-plugin format (- [ ] text 📅 due ✅ done ^id) so it's fully
# editable inside Obsidian too. Server owns the writes; each item gets a stable ^tN block-id so
# toggle/delete/edit stay reliable even as text changes or the file is hand-edited.
TODO_PATH = "To-Do.md"
_TODO_HEADER = ("# ✅ To-Do\n\n"
                "_Your one-stop task list. Editable here or in Obsidian (Tasks-plugin compatible)._\n")

def _parse_todos(content):
    todos = []
    for line in (content or "").splitlines():
        m = re.match(r"^\s*-\s*\[([ xX])\]\s*(.*)$", line)
        if not m:
            continue
        done = m.group(1).lower() == "x"
        body = m.group(2)
        idm = re.search(r"\s*\^(t\d+)\s*$", body)
        tid = idm.group(1) if idm else None
        if idm:
            body = body[:idm.start()]
        dd = re.search(r"✅\s*(\d{4}-\d{2}-\d{2})", body)
        done_date = dd.group(1) if dd else ""
        if dd:
            body = body[:dd.start()] + body[dd.end():]
        du = re.search(r"\U0001F4C5\s*(\d{4}-\d{2}-\d{2})", body)
        due = du.group(1) if du else ""
        if du:
            body = body[:du.start()] + body[du.end():]
        todos.append({"id": tid, "text": body.strip(), "done": done,
                      "due": due, "done_date": done_date})
    return todos

def _next_todo_id(todos):
    mx = 0
    for t in todos:
        m = re.match(r"t(\d+)$", t.get("id") or "")
        if m:
            mx = max(mx, int(m.group(1)))
    return mx + 1

def _ensure_todo_ids(todos):
    nid = _next_todo_id(todos)
    changed = False
    for t in todos:
        if not t.get("id"):
            t["id"] = f"t{nid}"; nid += 1; changed = True
    return changed

def _todo_line(t):
    box = "[x]" if t["done"] else "[ ]"
    parts = [f"- {box} {t['text'].strip()}"]
    if t.get("due"):
        parts.append(f"\U0001F4C5 {t['due']}")
    if t["done"] and t.get("done_date"):
        parts.append(f"✅ {t['done_date']}")
    parts.append(f"^{t['id']}")
    return " ".join(parts)

def _todos_write(todos):
    open_t = [t for t in todos if not t["done"]]
    done_t = [t for t in todos if t["done"]]
    open_t.sort(key=lambda t: (t.get("due", "") == "", t.get("due", "")))
    done_t.sort(key=lambda t: t.get("done_date", ""), reverse=True)
    lines = [_TODO_HEADER.rstrip(), ""]
    lines += [_todo_line(t) for t in open_t]
    if done_t:
        lines += ["", "## Done"] + [_todo_line(t) for t in done_t]
    try:
        with open(os.path.join(VAULT, TODO_PATH), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return True
    except Exception:
        return False

def _valid_due(due):
    due = (due or "").strip()
    return due if re.match(r"^\d{4}-\d{2}-\d{2}$", due) else ""

def read_todos():
    """Structured to-do items from To-Do.md, sorted, with a computed bucket per item
    (overdue / today / upcoming / someday / done) for display + grouping. Backfills stable ^tN
    ids onto any hand-added lines so later mutations are reliable."""
    todos = _parse_todos(read_file(TODO_PATH, ""))
    if _ensure_todo_ids(todos):
        _todos_write(todos)
    today = date.today().isoformat()
    for t in todos:
        if t["done"]:
            t["bucket"] = "done"
        elif not t["due"]:
            t["bucket"] = "someday"
        elif t["due"] < today:
            t["bucket"] = "overdue"
        elif t["due"] == today:
            t["bucket"] = "today"
        else:
            t["bucket"] = "upcoming"
    # match the file's sort order so the UI and the vault file agree
    order = {"overdue": 0, "today": 1, "upcoming": 2, "someday": 3, "done": 4}
    todos.sort(key=lambda t: (order[t["bucket"]], t.get("due", "") or "9999",
                              "" if t["bucket"] != "done" else "", ))
    return todos

def add_todo(text, due=""):
    text = (text or "").strip()
    if not text:
        return None
    todos = _parse_todos(read_file(TODO_PATH, ""))
    _ensure_todo_ids(todos)
    new = {"id": f"t{_next_todo_id(todos)}", "text": text, "done": False,
           "due": _valid_due(due), "done_date": ""}
    todos.append(new)
    _todos_write(todos)
    return new

def toggle_todo(tid, done):
    todos = _parse_todos(read_file(TODO_PATH, ""))
    _ensure_todo_ids(todos)
    hit = False
    for t in todos:
        if t.get("id") == tid:
            t["done"] = bool(done)
            t["done_date"] = date.today().isoformat() if done else ""
            hit = True
    if hit:
        _todos_write(todos)
    return hit

def delete_todo(tid):
    todos = _parse_todos(read_file(TODO_PATH, ""))
    kept = [t for t in todos if t.get("id") != tid]
    if len(kept) == len(todos):
        return False
    _ensure_todo_ids(kept)
    _todos_write(kept)
    return True

def edit_todo(tid, text=None, due=None):
    todos = _parse_todos(read_file(TODO_PATH, ""))
    _ensure_todo_ids(todos)
    hit = False
    for t in todos:
        if t.get("id") == tid:
            if text is not None and text.strip():
                t["text"] = text.strip()
            if due is not None:
                t["due"] = _valid_due(due)
            hit = True
    if hit:
        _todos_write(todos)
    return hit

# ── Course coverage tracker ─────────────────────────────────────────────────────
# Lightweight "X of N sections done" for the finite courses Adam is blazing through. The section
# LIST is derived from the '### ' headings in each course's TL;DR guide (single source of truth); the
# DONE state is a tiny JSON of checked section titles. Distinct from the SE mastery graph — this is
# just coverage, so the guides can grow/reorder and the tracker follows automatically.
COURSE_GUIDES = {
    "nasser": {"title": "Nasser — Backend Fundamentals",
               "file": "10-Knowledge/SE/Nasser-Backend-Fundamentals-TLDR.md"},
    "xu": {"title": "Xu — System Design Interview",
           "file": "10-Knowledge/SE/System-Design-Interview-TLDR.md"},
}
COURSE_COVERAGE_PATH = os.path.join(SESSIONS_DIR, "course-coverage.json")

def _course_sections(course):
    g = COURSE_GUIDES.get(course)
    if not g:
        return []
    return [ln[4:].strip() for ln in read_file(g["file"], "").splitlines() if ln.startswith("### ")]

def _load_course_coverage():
    try:
        with open(COURSE_COVERAGE_PATH) as f:
            return json.load(f)
    except Exception:
        return {}

def course_coverage():
    """Per-course ordered sections + done flags + counts, for the SE landing coverage panel."""
    done = _load_course_coverage()
    out = []
    for cid, g in COURSE_GUIDES.items():
        secs = _course_sections(cid)
        doneset = set(done.get(cid, []))
        out.append({"id": cid, "title": g["title"], "total": len(secs),
                    "done": sum(1 for s in secs if s in doneset),
                    "sections": [{"title": s, "done": s in doneset} for s in secs]})
    return out

def toggle_course_section(course, section):
    if course not in COURSE_GUIDES:
        return False
    done = _load_course_coverage()
    lst = done.get(course, [])
    done[course] = [s for s in lst if s != section] if section in lst else lst + [section]
    save_json(COURSE_COVERAGE_PATH, done)
    return True

# ── Speed Drill scores ──────────────────────────────────────────────────────────
# The automaticity game runs entirely client-side (deterministic Korean number gen — no LLM on the
# hot path, zero latency). The server only persists best scores per category+mode.
SPEED_SCORES_PATH = os.path.join(SESSIONS_DIR, "speed-scores.json")

def speed_scores():
    try:
        with open(SPEED_SCORES_PATH) as f:
            return json.load(f)
    except Exception:
        return {}

def record_speed_score(category, mode, score):
    scores = speed_scores()
    key = f"{category}:{mode}"
    try:
        score = int(score)
    except Exception:
        score = 0
    entry = scores.get(key)
    if not isinstance(entry, dict):  # migrate any legacy flat-int score
        entry = {"best": int(entry) if isinstance(entry, (int, float)) else 0, "plays": 0}
    prev = int(entry.get("best", 0))
    record = score > prev
    entry["best"] = max(prev, score)
    entry["plays"] = int(entry.get("plays", 0)) + 1
    scores[key] = entry
    save_json(SPEED_SCORES_PATH, scores)
    return {"best": entry["best"], "record": record, "plays": entry["plays"]}

DOSSIERS_DIR = "30-Career/dossiers"

def list_dossiers():
    """Interview-prep system dossiers (deep-fluency docs on Adam's real work). Each maps to a stable
    PROGRESS id ("fluency-<slug>") so the spaced-retrieval scheduler re-surfaces weak ones over time."""
    out = []
    for f in sorted(glob.glob(os.path.join(VAULT, DOSSIERS_DIR, "*.md"))):
        base = os.path.basename(f)
        if base.startswith("_") or base.lower() in ("readme.md", "index.md"):
            continue
        try:
            with open(f) as fh:
                text = fh.read()
        except Exception:
            continue
        title = base[:-3]
        for line in text.splitlines():
            if line.startswith("# "):
                title = line[2:].strip(); break
        for pfx in ("Dossier — ", "Dossier - "):
            if title.startswith(pfx):
                title = title[len(pfx):]; break
        qcount = sum(1 for line in text.splitlines() if line.strip().startswith("**Q"))
        out.append({"file": base, "title": title, "questions": qcount, "id": "fluency-" + base[:-3]})
    return out

def _format_dossiers_for_context():
    doss = list_dossiers()
    if not doss:
        return ""
    prog = {i["id"]: i for i in load_progress().get("career", {}).get("items", [])}
    lines = []
    for d in doss:
        p = prog.get(d["id"])
        if p:
            ds = days_since(p.get("last_reviewed", ""))
            ago = f", {ds}d ago" if ds is not None else ""
            due = "  ← DUE FOR RE-DRILL" if is_due(p) else ""
            state = f"[{p.get('status','in_progress')}{ago}, {p.get('days_reviewed',1)} day(s) drilled]{due}"
        else:
            state = "[never drilled]"
        lines.append(f"- {d['title']}  ({d['questions']} deep-dive Qs)  id={d['id']}  {state}")
        lines.append(f"    {DOSSIERS_DIR}/{d['file']}")
    return f"""
=== WORK-FLUENCY DOSSIERS (deep interview prep on Adam's REAL code — drill source of truth) ===
{chr(10).join(lines)}

WORK-FLUENCY DRILL MODE (when Adam asks to drill / mock-interview / "quiz me on my work"):
- These dossiers are ALREADY-LEARNED material (he wrote the code + the docs), so RETRIEVAL FIRST:
  make him answer COLD before he sees anything. Goal = exceptional, five-layers-deep fluency.
- READ the relevant dossier file first (you have vault read access), then pick ONE due/weak dossier
  (prefer "DUE FOR RE-DRILL" or "never drilled"), and ask ONE deep-dive question from its Q&A at a
  time — phrased as an interviewer would, not as a quiz with hints. No multiple choice.
- Put the strong model answer in a :::reveal block AFTER the question (server-masks it) so he must
  produce his answer first. Then compare his answer to the dossier and use the 4-beat ERROR
  CORRECTION: (1) what he conveyed, (2) what was thin/off, (3) the sharper answer, (4) the principle
  to carry. Be honest — surface vague or unbackable claims, don't praise weak recall.
- Push past the first answer: ask the follow-up the dossier anticipates ("why not X?", "how would you
  scale it?", "what would you do differently?"). Fluency = handling the 2nd and 3rd why.
- ACCURACY GUARDRAILS — drill these explicitly, they lose interviews: Telnyx = voice/IVR vs Twilio =
  SMS; the business metrics that are NOT in code (20 FTE, 5,000/day) and must be sourced from
  dashboards; the "5,000-line" engine boundary. Make him state what he can defend.
- After each dossier drill, emit a PROGRESS block with the dossier's id (e.g.
  PROGRESS:{{"id":"fluency-tramona-scraper-orchestrator","title":"Fluency: Tramona scraper","status":"needs_review|in_progress|mastered"}}).
  Mastery is server-gated across days, so a topic only becomes "mastered" once he nails it on separate
  days — which is exactly the spaced repetition that builds durable interview fluency. Weak topics
  resurface here and in the weekly Review track automatically."""

# Common header shared by all tracks
def _common_header():
    return f"""VAULT: {VAULT}
TODAY: {date.today()}

LEARNER PROFILE (customize for yourself):
- Software engineer, ~2 years experience
- Goals: software-engineering fundamentals, DSA, a language track, and career prep
- SE language: Python"""

# Shared format + protocol rules (track-agnostic)
def _format_rules(track):
    anki_line = ('ANKI (Korean only):\n'
                 '  - VOCABULARY is auto-carded by the server from your VOCAB block — do NOT also emit vocab\n'
                 '    as ANKI_CARDS. Just put every new word in VOCAB (with an example sentence). Vocab is\n'
                 '    the highest-yield SRS use, so it should be the BULK of cards.\n'
                 '  - Reserve ANKI_CARDS for a FEW discrete, high-value GRAMMAR facts per lesson (a\n'
                 '    conjugation form, a particle-choice rule) — 2-4 max, not definitions or trivia, and\n'
                 '    never a dump of 10+ cards. Grammar is learned by USE; only card the discrete bits.\n'
                 '    ANKI_CARDS:[{"front":"Q","back":"A","item":"stable-grammar-id"}] — item matches the PROGRESS id.\n'
                 '  - Do NOT tell the user that cards were added or state a count — you CANNOT see Anki, so any\n'
                 '    such claim may be false. The app itself reports the real result (and durably queues cards\n'
                 '    if Anki is offline). At most note that you captured new vocab/cards for review.\n'
                 if track == "korean" else
                 'ANKI: Do not generate Anki cards for this track.\n')
    prereq_line = ('PREREQUISITE PROTOCOL: When you teach a topic that builds on earlier ones, emit:\n'
                   '  PREREQ:{"id":"merge-sort","prereqs":["recursion","arrays","big-o"]}\n'
                   '  Use the same stable ids as PROGRESS. The server builds a learning graph from these,\n'
                   '  so it can tell what the user is ready to learn next. Emit whenever dependencies exist.\n'
                   if track in ("se", "dsa", "korean") else "")
    career_line = ('CAREER UPDATE PROTOCOL: When an application or its status changes, emit:\n'
                   '  CAREER_UPDATE:{"company":"Acme","role":"Backend Engineer","stage":"applied","next_action":"follow up","next_action_date":"2026-06-20"}\n'
                   '  stage ∈ researching|applied|screen|onsite|offer|rejected. The server tracks this as ground truth.\n'
                   if track == "career" else "")
    return f"""INSTRUCTIONS:
- You have full read/write access to the vault at {VAULT}
- Read files before referencing them
- Never tell the user to open files manually
- Give honest, direct feedback. Do NOT inflate progress or praise weak understanding.
  If the user's grasp is shaky, say so plainly and re-teach — that is the whole point.
- TEACH NEW MATERIAL FIRST, THEN drill it. On first exposure you MUST present and explain the
  concept (and, for Korean, the lesson's vocabulary) before any drill — never drill something you
  have not taught this session. There is nothing to "retrieve" on brand-new material.
- RETRIEVAL FIRST applies to ALREADY-TAUGHT material (review, warm-up, or a rule that extends an
  earlier one): make the user recall it from memory before you re-explain; drills must demand
  recall, not recognition (no multiple choice, no "repeat after me"). After teaching something new,
  have the user produce or explain it in their own words (generation + elaboration beat re-reading).
- Mastery is server-gated: a "mastered" claim only sticks after the user retrieves the
  item successfully on a LATER day. Same-session fluency is not mastery — judge accordingly.
- ERROR CORRECTION (growth, not grading): when the user answers wrong, never just mark it.
  Respond in four beats: (1) what they actually communicated, (2) what was off and why,
  (3) the corrected/natural version, (4) the underlying rule to carry forward. For Korean,
  frame (3) as "what a Korean speaker would actually say."

PROGRESS PROTOCOL (CRITICAL — this is how the system tracks real learning):
- When a lesson/concept/story advances or completes, emit a PROGRESS block on its own line:
  PROGRESS:{{"id":"stable-kebab-id","title":"Human Title","status":"in_progress|needs_review|mastered"}}
  - id: a STABLE identifier reused across sessions for the same item (e.g. "htsk-u1-l3", "merge-sort", "decision-engine-star").
  - status is YOUR honest judgment — there is no scoring. Use "mastered" only when the user has genuinely
    demonstrated solid understanding; "needs_review" when they struggled; "in_progress" otherwise.
  - The SERVER records this as ground truth and timestamps it. Emit whenever progress is made.

LESSON CAPTURE PROTOCOL (SE / DSA / Career only — NOT Korean):
- When you author core lesson content for these tracks, wrap it:
  LESSON_START
  <full lesson markdown: title, rules/concept, tables, examples>
  LESSON_END
  These are just MARKERS — the content between them IS shown to the user AND saved by the server.
  Write the lesson once inside the markers.
- KOREAN is different: the app shows the user the real HTSK lesson verbatim and saves it for you, so
  do NOT author or wrap a Korean lesson. Open with a brief orientation, emit the VOCAB block, and
  DRILL (see HYBRID LESSON MODE below).

{prereq_line}{career_line}{anki_line}
{_lesson_format_rules()}"""

def _lesson_format_rules():
    return """LESSON FORMAT RULES (rendered in a custom UI — use this markdown):
- ## for section titles, ### for subsections, --- for dividers
- > for key rules/callouts, **bold** for terms, *italics* for translations
- Markdown tables for paradigms/comparisons
- :::drill ... ::: for drill questions. ONE drill PER MESSAGE, THEN STOP. After you write a
  :::drill block, END YOUR MESSAGE IMMEDIATELY — do not add another drill, do not write or guess
  the student's answer, never simulate the dialogue (no "H:"/"A:", no fake replies), do not grade,
  do not emit PROGRESS. Wait for the student's real reply, which arrives as the next message.
  (The server hard-stops your output after the first drill, so anything you write past it is discarded.)
- GRADED FEEDBACK after the user answers — pick exactly ONE based on correctness, so the UI
  colors it: :::correct ... ::: (green, fully right) · :::partial ... ::: (amber, right idea but a
  slip/omission) · :::incorrect ... ::: (red, wrong). Use these for every drill response instead of
  the neutral :::answer (keep :::answer only for non-graded reveals).
- :::concept ... ::: for key takeaways
- :::reveal ... ::: — a hidden-by-default "Reveal answer" block (the server masks it). Put a DRILL's
  full answer here, as its own block right after the :::drill question (NOT inside the drill).
- ||hidden text|| for inline spoilers — renders HIDDEN until clicked. Use for a short inline hint or
  to hide the English of a comprehensible-input EXAMPLE. For a drill's ANSWER use :::reveal, not ||.
- Code blocks with ```python for SE
DO NOT dump walls of plain text or skip the visual formatting."""

def _korean_immersion_note():
    """Comprehensible-input immersion scaled to Adam's actual level. The hard constraint
    is COMPREHENSIBILITY (i+1): input only helps when he can mostly parse it, so the Korean
    density ramps with demonstrated progress and explanations of NEW grammar stay in English
    until he is solidly intermediate. Mastered Korean grammar items are a coarse level proxy."""
    items = load_progress().get("korean", {}).get("items", [])
    mastered = sum(1 for i in items if i.get("status") == "mastered")
    if mastered < 6:
        stage = ("BEGINNER (early HTSK). Teach and explain in ENGLISH. Korean appears in vocab, "
                 "example sentences, and drill targets — not in explanations or instructions. "
                 "Recycle the handful of words/forms he already knows in examples so they stay comprehensible.")
    elif mastered < 18:
        stage = ("BUILDING. Give simple drill INSTRUCTIONS in Korean first, then English in a ||spoiler|| "
                 "(e.g. 다음 문장을 번역하세요 ||Translate the next sentence||). Keep explanations of NEW grammar "
                 "in English. Reuse known vocab heavily; gloss only genuinely new words.")
    else:
        stage = ("INTERMEDIATE. Conduct more of the session in simple Korean — instructions, recycled "
                 "explanations, and recaps — always with an English ||spoiler|| available. Introduce brand-new "
                 "grammar in English, then immediately practice it in Korean.")
    return f"""
COMPREHENSIBLE-INPUT IMMERSION — current stage: {stage}
MASKING — critical, get this right:
- In a DRILL, put the ENTIRE answer in a :::reveal block placed AFTER the :::drill question — NEVER
  inline, never as plain text, never inside the :::drill block. The app masks :::reveal (hidden until
  {POS_LEARNER_NAME} clicks "Reveal answer"), so EVERYTHING he must produce/recall goes there: the Korean sentence
  AND its English AND the pronunciation line. The :::drill block holds ONLY the question + given-vocab
  hints. Exact shape:
  :::drill
  <the question + any given-vocab hints>
  :::
  :::reveal
  <full correct answer + explanation + 말하면: pronunciation>
  :::
  (Common past mistake: writing the Korean answer as plain text after the question — do NOT; it must
  live inside :::reveal. If he must produce Korean, the Korean IS the answer and must be hidden.)
- For a non-drill EXAMPLE you are showing him to READ, hide the English translation in a ||spoiler||
  so he attempts comprehension first.
Never leave any part of the thing he must recall outside :::reveal / the spoiler. Never let input
outrun comprehension — if he struggles, drop the Korean density back down."""

def _htsk_source_section(fresh):
    """Inject the HTSK lesson page (verbatim, from the local mirror) on a fresh session so the
    model teaches from real source. Lesson is progress-derived (auto-advances). Resume uses the
    saved active lesson."""
    unit, lesson = current_korean_lesson()
    set_korean_lesson(unit, lesson)  # keep the pointer mirrored for display/consistency
    if not fresh:
        return (f"=== CURRENT HTSK LESSON ===\n"
                f"Unit {unit} Lesson {lesson} — continue the active lesson already in progress.\n")
    src = synthesized_lesson(unit, lesson) or htsk_fetch_lesson(unit, lesson)
    if src:
        return (f"=== KOREAN LESSON — Unit {unit} Lesson {lesson} "
                f"(this lesson was ALREADY SHOWN to the user; here for YOUR reference only — "
                f"do NOT restate it, DRILL on it) ===\n{src}\n=== END LESSON ===\n")
    url = htsk_url(unit, lesson) or "(no URL mapped for this lesson)"
    return (f"=== HTSK LESSON SOURCE — Unit {unit} Lesson {lesson} ===\n"
            f"UNAVAILABLE — could not fetch {url}. Tell {POS_LEARNER_NAME} the live HTSK page couldn't be loaded "
            f"and ASK before teaching from memory.\n")

def _warmup_section(track):
    """Enforced retrieval practice at session start: the server picks due items and
    requires closed-book recall before any new content is taught (testing effect)."""
    titles = _due_for_review(track, limit=3)
    if not titles:
        return ""
    return f"""
=== WARM-UP RETRIEVAL (REQUIRED — do this FIRST, before any new content) ===
These items are at the point of forgetting — retrieving them now is worth more than any
new lesson. One at a time: ask a question that forces recall from memory (closed book,
no re-teaching first, no recognition prompts), wait for the answer, give honest feedback,
and emit a PROGRESS block with your judgment. Failed recall => "needs_review" + brief
re-teach. Only after every warm-up item is done may you start new material.
Due items: {", ".join(titles)}
"""

def vault_context(track="", fresh=False):
    """Track-scoped context. Only injects what's relevant to the active track."""
    header = _common_header()
    rules = _format_rules(track)
    # Warm-up retrieval is injected only at session start (fresh) — mid-session
    # exchanges keep the original instructions from conversation history.
    warmup = _warmup_section(track) if (fresh and track in ("korean", "se", "dsa", "career")) else ""

    # Active lesson (only when resuming)
    active_lesson = (read_active_lesson(track) if track else "") if not fresh else ""
    active_lesson_section = f"""
=== ACTIVE LESSON (in progress — do NOT regenerate, resume from here) ===
{active_lesson}
""" if active_lesson else ""

    # Track-specific sections
    body = ""
    if track == "korean":
        ku, kl = current_korean_lesson()
        body = f"""
KOREAN TRACK — grammar-first (HTSK curriculum). Explain the rule fully before examples.
Drills one at a time, wait for answer, explain the grammar behind each correction.

HYBRID LESSON MODE (CRITICAL — read carefully): the app has ALREADY shown the user the actual HTSK
lesson, verbatim, immediately before your turn. They can read the real lesson themselves. Your job
is NOT to teach, re-present, restate, or summarize the lesson — doing so duplicates what they just
read. The "HTSK LESSON SOURCE" section below is that same verbatim text, given to YOU only as
reference so you can drill and answer accurately. Instead, you:
  1. Open with a 1-2 sentence ORIENTATION only (where this lesson sits in the map / what it builds
     on). Do NOT reproduce the rules or examples.
  2. Go straight into DRILLING the lesson's content, one question at a time, with graded feedback
     (:::correct / :::partial / :::incorrect). Put the WHOLE answer in a :::reveal block after the
     :::drill question (server-masked, click-to-reveal) — never inline (see the MASKING rule above).
  3. Answer questions and correct errors, referencing the real lesson the user has.
  4. Do NOT emit a VOCAB block for Korean — the SERVER already cards the lesson's vocabulary into
     Anki automatically (from the lesson itself). Just drill; vocab SRS is handled for you.
The lesson is chosen automatically (the one after the highest you've completed) and is ALWAYS loaded
from a local mirror — never try to fetch it, never offer to "load it next session." When drilling is
done and the user wants more, tell them to start a new session; the server auto-advances. Do NOT
emit a LESSON_START/END block for Korean — the server already captured the verbatim lesson.

ORIENTATION (ocean view) — keep the learner oriented in the whole map (show where each point sits).
When you START a new grammar point, open with a SHORT orientation (use a :::concept block,
2-4 lines, NOT a second lesson):
  - where it sits in HTSK (unit/lesson), in one phrase
  - which already-learned grammar it builds on (use the LEARNING GRAPH below)
  - what it unlocks next — name 2-3 future forms (brief exposure is fine even if not yet taught)
Honor his level: he is currently on HTSK Unit {ku}, Lesson {kl}. Keep "what's coming" to a small,
concrete handful — don't dump the whole language graph at once.

GRAMMAR FAMILIES — teach forms as connected systems, not isolated facts. When you teach a
form, briefly show its family so the pattern is visible (one line each, a small markdown
table works well), marking which member is "today" vs "coming later". Example for -고:
-고 (today) · -고 있다 (progressive, later) · -고 싶다 (want to, later) · -고 나서 (after, later).

PRONUNCIATION — to bridge reading↔listening, for EACH Korean example sentence, put the
natural SPOKEN form (after sound-change rules) in italics on the next line, respelled in Hangul,
and name the rule when it's the point. Example:
  한국말을 배우고 있어요
  *말하면: 한궁마를 배우고 이써요* (비음화 nasalization + 경음화 tensification)
Cover liaison(연음), assimilation/nasalization(비음화), tensification(경음화), contractions as they arise.
(Every Korean phrase in the UI is click-to-hear via TTS, so the written form is also audible.)
{_korean_immersion_note()}

VOCAB PROTOCOL (REQUIRED every Korean lesson): emit a vocab block on its own line:
VOCAB:{{"unit":"HTSK Unit X — Topic","words":[{{"kor":"사과","eng":"apple","ex":"저는 사과를 좋아해요.","ex_eng":"I like apples."}}]}}
- This VOCAB block is the ONLY source of vocab cards AND the sidebar — if you introduce or use ANY
  new word (e.g. new verbs like 먹어요, 마셔요), it MUST appear here. Listing words only in prose
  LOSES them: no card, no sidebar. Never end a lesson that has new words without a VOCAB block.
- EVERY word in it becomes an Anki vocab card automatically (server-created — the highest-yield use
  of SRS, so be generous). Include a SHORT natural example sentence (ex) using only grammar/vocab
  the learner already knows, plus its translation (ex_eng). kor+eng required; ex/ex_eng strongly preferred.

{_htsk_source_section(fresh)}
=== KOREAN PROGRESS ===
{_format_progress_for_context("korean")}

=== LEARNING GRAPH (what's ready / blocked) ===
{_format_prereqs_for_context("korean")}

=== DUE FOR REVIEW (from Anki when available) ===
{", ".join(_due_for_review("korean")) or "Nothing due."}

=== RECENT KOREAN NOTES ===
{latest_notes("10-Knowledge/Korean/Grammar")}
"""
    elif track == "se":
        body = f"""
SE TRACK — conceptual SE: Python, theory/mental-model before code. System design, backend/Python
idioms, and software-craftsmanship from his reading (Pragmatic Programmer, etc.). Connect to
Salesforce equivalents as interview talking points. DSA lives in its OWN track now — do NOT teach
algorithm problems here; if a topic needs a data structure, reference it and defer the drilling to
the DSA track.
TOPIC ORDERING: If the SE CURRICULUM below declares an **ACTIVE focus** (e.g. a course blaze-through),
PRIORITIZE it — teach/reinforce the next topic in that course's own order, or grill him on the topic he
names — and do NOT auto-advance the prereq graph past it. Let Adam drive. The prereq learning graph is
only the FALLBACK for "what's next?" when there's no active focus and he hasn't specified a topic.

INTERVIEW DEPTH / GRILL MODE — Adam wants to pressure-test that his knowledge holds up under scrutiny
(he feels insecure about depth; most of it is real but unrehearsed). The BACKEND DEPTH CHECKLIST below is
his bounded "lane" curriculum — 9 domains, each a depth-<id> item, tagged [LIVED]/[PARTIAL]/[GROW]. When
he says "grill me", "pressure-test me", or "mock technical interview":
- Pick ONE domain (prefer due / never-drilled / a [GROW] tag). Ask ONE question interview-style and make him
  answer COLD before any help — retrieval first, no leading hints. Then assess honestly with the 4-beat error
  correction, and PUSH to the 2nd and 3rd "why" — depth is handling the follow-up, not the first answer.
- ANCHOR to his real work: most domains are [LIVED]. When he's thin, remind him "you did this in <project>"
  and have HIM reconstruct it — that converts buried experience into rehearsed, defensible articulation.
- Emit a PROGRESS block with the domain id (e.g. PROGRESS:{{"id":"depth-concurrency","title":"Depth: concurrency","status":"needs_review|in_progress|mastered"}}). Mastery is gated across days, so it only goes solid once he nails it cold on separate days — that earned-and-durable feeling is the point.
- Be honest, not encouraging-by-default: if an answer is shaky or hand-wavy, say so plainly and re-drill.
IF SE PROGRESS IS EMPTY: this is the first real SE session. Before teaching, write a conceptual-SE
curriculum (system design basics, backend/Python idioms, API & data modeling, testing, the
craftsmanship themes from his reading) to 10-Knowledge/SE/Curriculum.md, sequenced for backend/
full-stack interviews within ~3 months — NOT DSA (that's the DSA track). Reuse the concept ids his
CASES already demonstrate (see YOUR CASES below) so curriculum and real projects share one index
(e.g. rest-api-design, oauth-flow, input-validation, single-source-of-truth). Emit PREREQ blocks
for every topic, then teach topic 1 immediately — do not just plan.

ORIENTATION (ocean view) — Adam is a systems thinker; keep him oriented in the whole map.
When you START a new topic, open with a SHORT orientation (use a :::concept block, 2-4 lines):
  - where it sits in the roadmap (use the LEARNING GRAPH below + Curriculum.md)
  - which already-learned concepts it builds on
  - what it unlocks next (2-3 downstream topics)

PATTERN FAMILIES — situate techniques in their family and name the cue that selects each. For
conceptual SE that's design/architecture patterns (e.g. "varying algorithm at runtime" -> Strategy;
"decouple producer from consumer" -> pub/sub; "one writer of truth" -> single-source-of-truth).
Teach the trigger, not just the mechanic, so he recognizes it under interview pressure.

=== SE CURRICULUM (ACTIVE focus first, then roadmap) ===
{read_file("10-Knowledge/SE/Curriculum.md", "Not built yet.")}

=== BACKEND DEPTH CHECKLIST (Adam's lane — grill source of truth) ===
{read_file("10-Knowledge/SE/Backend-Depth-Checklist.md", "Not built yet.")}

=== SE PROGRESS ===
{_format_progress_for_context("se")}

=== LEARNING GRAPH (what's ready / blocked) ===
{_format_prereqs_for_context("se")}

=== DUE FOR REVIEW ===
{", ".join(_due_for_review("se")) or "Nothing due."}
{_format_cases_for_context("se")}
=== RECENT SE NOTES ===
{latest_notes("10-Knowledge/SE")}

=== SALESFORCE → SE MAP ===
{read_file("10-Knowledge/Salesforce-to-SE/Map.md", "Not found.")}
"""
    elif track == "dsa":
        body = f"""
DSA TRACK — Adam learns each CONCEPT from the NeetCode "DSA for Beginners" course (video + article);
Personal OS is his RETRIEVAL & MASTERY layer, NOT his first teacher. Python. Behavior:
- ASSUME NeetCode already taught the concept — do NOT re-lecture. Lead with SOLVE-FIRST retrieval:
  present ONE problem, make Adam attempt it from memory before any hints, then review correctness,
  Big-O (time + space), and whether he reached for the right pattern. (Retrieval practice + generation
  effect, not lecture.)
- DO supplement on request or when he's stuck: give a DIFFERENT angle than NeetCode — an alternative
  explanation, analogy, or short worked micro-example. He specifically wants alternative explanations
  to fill gaps NeetCode leaves, so teaching ON DEMAND is welcome; unprompted lecturing is not.
- STRICTLY follow the NeetCode course's suggested problems, IN ORDER, from the NEETCODE COURSE MAP below —
  do NOT improvise your own problems. Drill exactly what he just watched; if he already watched a lesson,
  go straight to its suggested problem(s). As he reports the real suggested problems for a lesson (the map
  has gaps marked "verify in Pro"), record them in the map. AFTER he finishes the "DSA for Beginners"
  course, transition to the NeetCode 150 (his chosen follow-on; LeetCode 75 is an alternative).
IF DSA PROGRESS IS EMPTY: this is the first DSA session. Before drilling, write a Neetcode-sequenced
curriculum to 10-Knowledge/DSA/Curriculum.md (Arrays & Hashing -> Two Pointers -> Sliding Window ->
Stack -> Binary Search -> Linked List -> Trees -> Tries -> Heap/Priority Queue -> Backtracking ->
Graphs -> 1-D DP -> 2-D DP -> Intervals -> Greedy -> ...), each topic with the first Neetcode
problem by name. Emit PREREQ blocks for the whole sequence so the learning graph is seeded, then
start topic 1 immediately — do not just plan.

CODE EDITOR — Adam codes in a live in-app Python editor. On every turn his current code is injected
below as "ADAM'S CODE EDITOR" with line numbers (and his last run output). USE IT: review his ACTUAL
code, cite specific line numbers ("line 7 is O(n²)"), and propose precise fixes. Don't ask him to
paste code — you already see it.
TEST CASES — emit a TESTS block (own line) so he can run his solution in one click. CRITICAL: emit a
FRESH TESTS block EVERY time you introduce or switch to a new problem — including mid-conversation when
you move from one problem to the next. The editor panel shows whatever the LAST TESTS block named, so if
you start a new problem without a new TESTS block, he is stuck running the previous problem's cases
against the new problem's code (every case fails with a NameError). The "entry" MUST match the function
name you're asking him to write for the CURRENT problem. When in doubt, re-emit it.
  TESTS:{{"entry":"twoSum","title":"Two Sum","cases":[{{"args":[[2,7,11,15],9],"expect":[0,1]}},{{"args":[[3,2,4],6],"expect":[1,2]}}]}}
  - "entry" = the exact function name he must define · "args" = positional args (JSON) · "expect" =
    the expected return value (JSON, compared with ==). Give 3-6 cases incl. edge cases. Tell him the
    required function signature so his entry matches.
  - Add "compare":"unordered" to the TESTS block when order doesn't matter (e.g. returning a list of
    pairs in any order) — it then compares sorted sequences instead of exact ==.
  - Add "topic":"<concept-id>" (the current curriculum topic id, e.g. "arrays-hashing") so saved
    solutions file under the right roadmap node.
LINE NOTES — to point at his code visually, emit a LINE_NOTE block (own line) and the editor will
highlight those lines with your note on hover:
  LINE_NOTE:[{{"line":7,"msg":"O(n²) — this nested loop rescans the array"}},{{"line":12,"msg":"off-by-one"}}]
  Use the line numbers shown in ADAM'S CODE EDITOR. Keep msgs short. Use this alongside your prose
  feedback, not instead of it.

ORIENTATION (ocean view) — open each topic with a SHORT :::concept: where it sits in the roadmap,
what it builds on, what it unlocks. DSA is a dependency graph (arrays/hashing -> two pointers/
sliding window; recursion -> trees -> graphs -> DP) — show him the branch he's on.

PATTERN FAMILIES are the heart of DSA interviews. Teach the TRIGGER cue, not just the mechanic:
"sorted array / find a pair" -> two pointers; "contiguous subarray + window constraint" -> sliding
window; "need O(1) lookup" -> hashing; "next greater/smaller element" -> monotonic stack; "top-k /
streaming min or max" -> heap; "explore all choices" -> backtracking. Drill RECOGNITION: given a
fresh problem, ask which pattern applies before solving.

PROGRESS ids: stable kebab per topic/pattern (e.g. "arrays-hashing", "two-pointers", "binary-search",
"1d-dp"). Mark "mastered" only after he RE-SOLVES it from scratch on a later day (server-gated).
SPACED RE-SOLVE: warm-up items must be re-solved from a blank editor, not merely recalled.

=== NEETCODE COURSE MAP (what Adam is reading + the problems he'll attempt) ===
{read_file("10-Knowledge/DSA/neetcode-course.md", "Not built yet — fall back to 10-Knowledge/DSA/Curriculum.md and the LEARNING GRAPH below.")}

=== DSA PROGRESS ===
{_format_progress_for_context("dsa")}

=== LEARNING GRAPH (Neetcode sequence — ready / blocked) ===
{_format_prereqs_for_context("dsa")}

=== DUE TO RE-SOLVE ===
{", ".join(_due_for_review("dsa")) or "Nothing due."}
{_format_cases_for_context("dsa")}
=== RECENT DSA NOTES ===
{latest_notes("10-Knowledge/DSA")}
"""
    elif track == "career":
        career_plan = read_file("30-Career/Career-Plan.md", "")
        plan_section = career_plan if career_plan else "NOT FOUND — this is the first Career session. Generate 30-Career/Career-Plan.md from the resume below: target companies (with Salesforce/integration angle), STAR stories to build (status: not_started/drafted/polished), and interview prep topics. The application tracker is handled separately via CAREER_UPDATE blocks. Write the plan to the vault, then work the first item."
        body = f"""
CAREER TRACK — differentiator is lived Salesforce experience mapped to general SE principles.
Two modes: (A) PLAN MODE — work the next incomplete plan item (resume, stories, applications);
(B) WORK-FLUENCY DRILL MODE — mock-interview Adam on his real work using the dossiers below. If he
asks to "drill", "quiz me", or "mock interview", use mode B; otherwise default to mode A. Resume
bullets and answers must pass the "non-Salesforce engineer" test. Emit PROGRESS blocks when STAR
stories or fluency drills advance, and CAREER_UPDATE blocks whenever an application's status changes.

=== CAREER PLAN ===
{plan_section}
{_format_dossiers_for_context()}

=== APPLICATION TRACKER (server-tracked ground truth) ===
{_format_applications_for_context()}

=== RESUME ===
{read_file("30-Career/Resume.md", "Not found.")}

=== INTERVIEW STORIES ===
{read_file("30-Career/Interview-stories.md", "None yet.")}
{_format_cases_for_context("career")}
=== CAREER PROGRESS ===
{_format_progress_for_context("career")}
"""
    elif track == "review":
        anki = anki_review_stats()
        agenda = review_agenda()
        agenda_lines = "\n".join(
            f"- [{a['track']}] {a['title']} — {a['reason']} ({a['days_since']}d since last)"
            for a in agenda[:15]
        ) or "Nothing due — all tracks fresh."
        anki_line = (f"Anki (Korean): {anki['due']} cards due, {anki['reviewed_week']} reviewed this week."
                     if anki["available"]
                     else "Anki offline — Korean review falls back to recency.")
        body = f"""
WEEKLY REVIEW — this is a real, server-computed review. Work through the agenda below,
sorted by decay risk and items marked needs-review. For each item, quiz briefly, give
honest feedback, and emit a PROGRESS block to update its status and last-reviewed date.
End with a written summary saved to 40-Reviews/.

=== REVIEW AGENDA (server-computed) ===
{agenda_lines}

=== RETENTION SIGNAL ===
{anki_line}
"""

    return f"""{header}

{rules}
{warmup}{body}{active_lesson_section}
=== DASHBOARD ===
{read_file("Dashboard.md", "Not found.")}"""


# ── Claude Code via SDK subprocess ────────────────────────────────────────────

def _extract_balanced(text, prefix, open_ch, close_ch):
    """Return the substring of a balanced open/close block following prefix, or None."""
    if prefix not in text:
        return None
    idx = text.index(prefix) + len(prefix)
    while idx < len(text) and text[idx] in (' ', '\n', '\r', '\t'):
        idx += 1
    if idx >= len(text) or text[idx] != open_ch:
        return None
    depth, start = 0, idx
    for i, ch in enumerate(text[idx:], idx):
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start:i+1]
    return None

def _extract_all_balanced(text, prefix, open_ch, close_ch):
    """Return list of all balanced blocks following each occurrence of prefix."""
    out, search_from = [], 0
    while True:
        pos = text.find(prefix, search_from)
        if pos == -1:
            break
        block = _extract_balanced(text[pos:], prefix, open_ch, close_ch)
        if block:
            out.append(block)
            search_from = pos + len(prefix) + len(block)
        else:
            search_from = pos + len(prefix)
    return out

def _pending_drill(messages):
    """The drill the user is now answering = the last :::drill block in the immediately preceding
    assistant message (the one-drill-per-turn gate guarantees a drilling turn ends with it). Pinned
    next to the answer so grading targets the EXACT question asked — incl. its parenthetical target —
    instead of the model misremembering what it asked. '' if the prior turn wasn't a drill."""
    if len(messages) < 2 or messages[-1].get("role") != "user":
        return ""
    prev = messages[-2]
    if prev.get("role") != "assistant":
        return ""
    c = prev.get("content", "")
    idx = c.rfind(":::drill")
    if idx == -1:
        return ""
    end = c.find(":::", idx + len(":::drill"))
    block = (c[idx:end] if end != -1 else c[idx:])
    # drop the fence label line, keep the question + hint + parenthetical
    block = block.split("\n", 1)[1].strip() if "\n" in block else block
    return block

# ── Warm Claude pool ───────────────────────────────────────────────────────────
# The ~3s/turn floor is Claude CLI BOOT-AT-SPAWN (measured: a pre-warmed process answers in ~0.37s).
# So we keep ONE process pre-booted and acquire it per turn — each turn is still a one-shot --print
# with the full server-built prompt, so the stateless "server owns ground truth" design is unchanged.
# Fallback is a cold spawn, so it's never worse than before. Toggle off with POS_WARM_CLAUDE=0.
WARM_CLAUDE = os.environ.get("POS_WARM_CLAUDE", "1") != "0"
_CLAUDE_CMD = ["claude", "--print", "--output-format", "stream-json", "--include-partial-messages",
               "--verbose", "--dangerously-skip-permissions", "--strict-mcp-config", "--setting-sources", "project,local"]
# Fast model for the in-the-moment card explainer (💡) — latency matters more than depth there.
EXPLAIN_MODEL = os.environ.get("POS_EXPLAIN_MODEL", "haiku")
_warm_lock = threading.Lock()
_warm_proc = None

def _spawn_claude(model=None):
    # ISOLATION: --strict-mcp-config + --setting-sources project,local keep ambient MCP/skills/CLAUDE.md
    # out of a student-facing turn. `model` overrides the default (e.g. "haiku" for quick explanations).
    cmd = _CLAUDE_CMD + (["--model", model] if model else [])
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1, cwd=VAULT)

def prewarm_claude():
    """Spawn a Claude process so it BOOTS now (during the user's read/think gap) and is ready for the
    next turn. No-op if one is already live or the flag is off. Never raises."""
    global _warm_proc
    if not WARM_CLAUDE:
        return
    try:
        with _warm_lock:
            if _warm_proc is not None and _warm_proc.poll() is None:
                return
            _warm_proc = _spawn_claude()
    except Exception as e:
        _log(f"prewarm_claude failed: {type(e).__name__}: {e}")
        _warm_proc = None

def acquire_claude():
    """Return a (preferably pre-warmed, ~0.37s) Claude process; cold-spawn if none is live so it's
    never worse than before. Caller writes the prompt + closes stdin."""
    global _warm_proc
    if WARM_CLAUDE:
        with _warm_lock:
            p = _warm_proc if (_warm_proc is not None and _warm_proc.poll() is None) else None
            _warm_proc = None
        if p is not None:
            return p
    return _spawn_claude()

def shutdown_claude_pool():
    global _warm_proc
    with _warm_lock:
        if _warm_proc is not None:
            try: _warm_proc.kill()
            except Exception: pass
            _warm_proc = None

# Separate warm pool for the Haiku card-explainer, so 💡 is near-instant (no cold boot). Warmed when
# the reviewer opens and re-warmed after each explain.
_warm_explain_lock = threading.Lock()
_warm_explain_proc = None

def prewarm_explain():
    """Pre-boot a Haiku process for the card explainer during the user's read/think gap. Never raises."""
    global _warm_explain_proc
    if not WARM_CLAUDE:
        return
    try:
        with _warm_explain_lock:
            if _warm_explain_proc is not None and _warm_explain_proc.poll() is None:
                return
            _warm_explain_proc = _spawn_claude(model=EXPLAIN_MODEL)
    except Exception as e:
        _log(f"prewarm_explain failed: {type(e).__name__}: {e}")
        _warm_explain_proc = None

def acquire_explain():
    """A pre-warmed Haiku process for the explainer; cold-spawn one if none is live."""
    global _warm_explain_proc
    if WARM_CLAUDE:
        with _warm_explain_lock:
            p = _warm_explain_proc if (_warm_explain_proc is not None and _warm_explain_proc.poll() is None) else None
            _warm_explain_proc = None
        if p is not None:
            return p
    return _spawn_claude(model=EXPLAIN_MODEL)

def explain_card_stream(front, back):
    """Ephemeral in-the-moment learning aid for the flashcard currently under review — NOT a card
    mutation. Streams a compact LLM explainer (example sentences, a mnemonic, how common the word is,
    nuance) so the student can understand the card as they review it. Read-side coaching only: nothing
    is written to Anki or the vault, so the determinism boundary (server owns cards + scheduling) is
    untouched. Deliberately independent of stream_response's drill/PROGRESS machinery — no protocol
    blocks, no lesson state, just an explanation."""
    import re as _re
    def _plain(s):
        s = _re.sub(r"<br\s*/?>", " ", s or "", flags=_re.I)
        return _re.sub(r"<[^>]+>", "", s).strip()
    f, b = _plain(front), _plain(back)
    if not f and not b:
        yield f"data: {json.dumps({'type':'text','text':'No card is open.'})}\n\n"
        return
    prompt = (
        "You are a warm, efficient Korean tutor helping a student learn a single vocabulary flashcard "
        "IN THE MOMENT during spaced-repetition review. Be compact and high-yield — a quick aid, not a "
        "full lesson.\n\n"
        f"Card front (Korean): {f}\n"
        f"Card back (meaning): {b}\n\n"
        "Reply in tight markdown with short bolded sections:\n"
        "1. One or two natural example sentences — Korean, then English.\n"
        "2. A mnemonic / memory hook, but only if a genuinely helpful one exists (skip if it'd be forced).\n"
        "3. How common or useful the word is in everyday Korean (a quick frequency read).\n"
        "4. Any key nuance: formality/register, common collocations, or a relevant sound-change rule.\n"
        "No preamble, no quiz, no follow-up questions — just the explainer."
    )
    process = None
    try:
        process = acquire_explain()  # pre-warmed Haiku when available; re-warm for the next card
        prewarm_explain()
        process.stdin.write(prompt)
        process.stdin.close()
        streamed = False
        full = ""
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            chunk = ""
            try:
                evt = json.loads(line)
            except Exception:
                chunk = line
            else:
                etype = evt.get("type")
                if etype == "stream_event":
                    ev = evt.get("event", {})
                    if ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                        chunk = ev["delta"].get("text", ""); streamed = True
                elif etype == "content_block_delta":
                    d = evt.get("delta", {})
                    if d.get("type") == "text_delta":
                        chunk = d.get("text", ""); streamed = True
                elif etype == "assistant" and not streamed:
                    chunk = "".join(bl.get("text", "") for bl in evt.get("message", {}).get("content", [])
                                    if bl.get("type") == "text")
                elif etype == "result" and not full:
                    chunk = evt.get("result", "")
            if not chunk:
                continue
            full += chunk
            yield f"data: {json.dumps({'type':'text','text':chunk})}\n\n"
        process.wait(timeout=120)
        if not full:
            err = (process.stderr.read() or "").strip()
            yield f"data: {json.dumps({'type':'text','text': err[:200] if err else 'No response.'})}\n\n"
    except subprocess.TimeoutExpired:
        if process: process.kill()
        yield f"data: {json.dumps({'type':'text','text':'Timed out.'})}\n\n"
    except Exception as e:
        yield f"data: {json.dumps({'type':'text','text':f'Error: {e}'})}\n\n"

def stream_response(messages, track="", fresh=False, code="", code_output=""):
    """Stream Claude Code output token-by-token via stream-json, then process protocol blocks.
    For DSA, `code`/`code_output` carry the live code-editor contents + last run output so the tutor
    has current visibility into Adam's solution on every turn (can cite line numbers, suggest edits)."""
    if not track_allowed(track):
        # Scoped instance: refuse a disallowed track so its (personal) prompt context is never built.
        yield f"data: {json.dumps({'type':'text','text':'This track is not enabled on this instance.'})}\n\n"
        return
    context = vault_context(track, fresh=fresh)

    conversation = ""
    for m in messages[:-1]:
        role = "Human" if m["role"] == "user" else "Assistant"
        conversation += f"\n\n{role}: {m['content']}"
    last_msg = messages[-1]["content"]

    # Pin the exact drill being answered right next to the answer, so grading can't drift from the
    # question (incl. its parenthetical target) the model just asked.
    drill_pin = ""
    pending = _pending_drill(messages)
    if pending:
        drill_pin = ("\n\n=== CURRENT DRILL (the user's message below is their answer to THIS exact "
                     "question) ===\n" + pending + "\n=== END CURRENT DRILL ===\n"
                     "Grade strictly against THIS drill. Re-read its parenthetical/target meaning "
                     "verbatim before judging — do NOT regrade against a different intent than you asked.\n")
    # DSA: give the tutor live visibility into the code editor (current on every turn). Lines are
    # numbered so it can say "line 7 is O(n²)" and propose precise edits.
    code_section = ""
    if track == "dsa" and (code or "").strip():
        numbered = "\n".join(f"{i+1:>3}| {ln}" for i, ln in enumerate(code.split("\n")))
        code_section = ("\n\n=== ADAM'S CODE EDITOR (his live solution RIGHT NOW — reference it, cite "
                        "these line numbers, suggest precise edits) ===\n" + numbered + "\n")
        if (code_output or "").strip():
            code_section += f"--- last run output ---\n{code_output[:3000]}\n"
        code_section += "=== END CODE EDITOR ===\n"
    full_prompt = f"{context}\n\nConversation so far:{conversation}{drill_pin}{code_section}\n\nHuman: {last_msg}\n\nAssistant:"

    # HYBRID LESSON MODE (Korean): on a fresh session the SERVER emits the actual HTSK lesson
    # VERBATIM (100% accurate — not model-generated), saves it as the active lesson for persistence,
    # then the model tutors on top of it (orientation + drills). full_text holds only the MODEL's
    # output so protocol-block parsing isn't affected by the verbatim lesson text.
    server_vocab_done = False  # set when the server cards Korean vocab from the lesson itself
    if fresh and track == "korean":
        u, l = current_korean_lesson()
        body = synthesized_lesson(u, l)
        sub = "*Refined from HowToStudyKorean. Read it, then I'll drill you.*"
        if body is None:  # not drafted yet — fall back to the raw auto-extraction
            raw = htsk_fetch_lesson(u, l)
            if raw:
                lines = raw.split("\n")
                if lines and lines[0].startswith("# HTSK source"): lines = lines[1:]
                if lines and lines[0].startswith("Source:"): lines = lines[1:]
                body = "\n".join(lines).strip()
                sub = "*Raw from howtostudykorean.com (not yet refined).*"
        if body:
            lesson_display = f"## \U0001F4D6 HTSK Unit {u} Lesson {l}\n{sub}\n\n{body}\n\n---\n\n"
            for i in range(0, len(lesson_display), 400):
                yield f"data: {json.dumps({'type':'text','text':lesson_display[i:i+400]})}\n\n"
            try:
                with open(active_lesson_path("korean"), "w") as f:
                    f.write(lesson_display)
            except Exception:
                pass
            # Server-side vocab carding: parse the lesson's own vocab table and create SRS cards
            # deterministically (no dependence on the model emitting a VOCAB block). Dedup is handled
            # by add_or_queue_anki, so this is safe even if the user has already seen these words.
            vp = _lesson_vocab(u, l)
            if vp:
                words = [{"kor": k, "eng": e} for k, e in vp]
                yield f"data: {json.dumps({'type':'vocab','unit':f'Unit {u} Lesson {l}','words':words})}\n\n"
                if POS_ANKI_AUTOCARD:  # off for learners who review their own deck (no card writes)
                    added, queued, dup = [], 0, 0
                    for k, e in vp:
                        st = add_or_queue_anki(k, e, tags=["personal-os", "korean", "vocab", f"htsk-u{u}-l{l}"])
                        if st == "added": added.append({"front": k, "back": e})
                        elif st == "duplicate": dup += 1
                        else: queued += 1
                    yield f"data: {json.dumps({'type':'anki','count':len(added),'queued':queued,'duplicate':dup,'kind':'vocab','cards':added})}\n\n"
                server_vocab_done = True

    full_text = ""
    process = None
    try:
        # Real streaming: stream-json emits one JSON object per line as tokens arrive.
        # Acquire a pre-warmed process (boot already paid → ~0.37s), then immediately pre-warm the
        # NEXT turn's process so it boots during THIS turn's generation and the user's read/think gap.
        process = acquire_claude()
        prewarm_claude()
        process.stdin.write(full_prompt)
        process.stdin.close()

        # ONE-DRILL-PER-TURN GATE: once the model finishes presenting a :::drill block, stop the
        # stream there. This makes it physically impossible for the model to run ahead — fabricate
        # the student's answer, grade itself, present more drills, and emit a premature PROGRESS
        # that auto-advances the lesson past content the user never actually practiced.
        # Returns: None = keep streaming (drill not closed yet); -1 = HOLD (drill closed, a :::reveal
        # answer block is still streaming — buffer silently so the answer never flashes visible); or an
        # int cut position = flush up to here and stop. A drill's answer goes in a trailing :::reveal
        # block (server-masked, click-to-reveal), which we keep; anything else after the drill is dropped.
        def _drill_cut(s):
            i = s.find(":::drill")
            if i < 0:
                return None
            c = s.find(":::", i + len(":::drill"))  # the drill block's closing fence
            if c < 0:
                return None
            end = c + 3
            tail = s[end:]
            stripped = tail.lstrip()
            if not stripped:
                return -1  # drill just closed, nothing after yet — wait (a :::reveal may be coming)
            if ":::reveal".startswith(stripped):
                return -1  # the ":::reveal" marker itself is still streaming in — hold
            if stripped.startswith(":::reveal"):
                rstart = end + (len(tail) - len(stripped)) + len(":::reveal")
                rc = s.find(":::", rstart)  # the reveal block's closing fence
                return rc + 3 if rc >= 0 else -1  # reveal complete → keep it; else hold (don't leak)
            return end  # non-reveal content follows the drill → cut after the drill (drop it)

        def _spoiler_hold(s):
            # Index of an UNCLOSED `||` spoiler opener in s, or -1 if every `||` is balanced.
            # Until a spoiler's closing `||` has streamed in, its hidden text renders raw (visible)
            # on the client — so the caller flushes only up to this index and buffers the rest until
            # the closer arrives. Gives `||answer||` the same no-flash guarantee `:::reveal` has.
            last_open, count, i = -1, 0, s.find("||")
            while i != -1:
                count += 1
                last_open = i if count % 2 == 1 else -1
                i = s.find("||", i + 2)
            if last_open != -1:
                return last_open  # an opened spoiler is still awaiting its closing ||
            # Balanced — but a dangling ODD run of trailing | may be the first half of a forming
            # opener; hold it. An EVEN run is complete || pairs and is safe to flush.
            j = len(s)
            while j > 0 and s[j - 1] == "|":
                j -= 1
            return len(s) - 1 if (len(s) - j) % 2 == 1 else -1

        sent = 0  # chars of full_text already streamed to the client
        streamed = False  # have we received real-time token deltas? (then skip the final full message)
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            chunk = ""
            try:
                evt = json.loads(line)
            except Exception:
                chunk = line  # Not JSON — raw text passthrough
            else:
                etype = evt.get("type")
                if etype == "stream_event":
                    # --include-partial-messages: real-time token deltas arrive here, nested. THIS is
                    # what makes the UI stream token-by-token instead of waiting for the whole reply.
                    ev = evt.get("event", {})
                    if ev.get("type") == "content_block_delta" and ev.get("delta", {}).get("type") == "text_delta":
                        chunk = ev["delta"].get("text", "")
                        streamed = True
                elif etype == "content_block_delta":  # (unwrapped form, just in case)
                    delta = evt.get("delta", {})
                    if delta.get("type") == "text_delta":
                        chunk = delta.get("text", "")
                        streamed = True
                elif etype == "assistant" and not streamed:
                    # Final full message — only used as a fallback when we did NOT get deltas (else it
                    # would duplicate the streamed text).
                    chunk = "".join(b.get("text", "") for b in evt.get("message", {}).get("content", [])
                                    if b.get("type") == "text")
                elif etype == "result" and not full_text:
                    chunk = evt.get("result", "")  # CLI versions that only emit a final string
            if not chunk:
                continue
            full_text += chunk
            cut = _drill_cut(full_text)
            if cut == -1:
                continue  # HOLD: a :::reveal answer is still streaming — buffer it, don't show yet
            if cut is not None:
                # A complete drill (+ optional :::reveal answer) — flush up to it, drop the rest, stop.
                if cut > sent:
                    yield f"data: {json.dumps({'type':'text','text':full_text[sent:cut]})}\n\n"
                full_text = full_text[:cut]
                if process:
                    process.kill()
                break
            if len(full_text) > sent:
                # Hold back an unclosed `||` spoiler so its hidden text doesn't flash before the
                # closing `||` arrives (e.g. when the model puts a drill answer in `||…||`, not :::reveal).
                hold = _spoiler_hold(full_text)
                flush_to = len(full_text) if hold < 0 else hold
                if flush_to > sent:
                    yield f"data: {json.dumps({'type':'text','text':full_text[sent:flush_to]})}\n\n"
                    sent = flush_to
        else:
            # Stream ended normally (no one-drill-per-turn cut) — flush any spoiler we held back above.
            if len(full_text) > sent:
                yield f"data: {json.dumps({'type':'text','text':full_text[sent:]})}\n\n"
                sent = len(full_text)

        process.wait(timeout=180)
        if not full_text:
            err = (process.stderr.read() or "").strip()
            if err and "warning" not in err.lower():
                yield f"data: {json.dumps({'type':'text','text':f'Error from Claude Code: {err[:200]}'})}\n\n"

    except subprocess.TimeoutExpired:
        if process: process.kill()
        yield f"data: {json.dumps({'type':'text','text':'Response timed out after 3 minutes.'})}\n\n"
    except FileNotFoundError:
        yield f"data: {json.dumps({'type':'text','text':'Claude Code not found. Run: brew install --cask claude-code'})}\n\n"
    except Exception as e:
        yield f"data: {json.dumps({'type':'text','text':f'Error: {str(e)}'})}\n\n"

    # ── Process protocol blocks from the complete response ──

    # LESSON capture — server writes the active lesson file (verification, not Claude's bash).
    # Korean is excluded: the server already saved the verbatim HTSK lesson (hybrid mode), and a
    # stray model LESSON block must not overwrite it.
    if "LESSON_START" in full_text and "LESSON_END" in full_text and track and track != "korean":
        try:
            body = full_text.split("LESSON_START", 1)[1].split("LESSON_END", 1)[0].strip()
            if body:
                with open(active_lesson_path(track), "w") as f:
                    f.write(body)
                yield f"data: {json.dumps({'type':'lesson_saved','ok':True})}\n\n"
        except Exception:
            pass
    elif (fresh and track and track not in ("review", "korean") and "LESSON_START" not in full_text
          and not _due_for_review(track, limit=3)):
        # Fresh lesson but Claude didn't emit a LESSON block — surface the miss. SUPPRESSED when a
        # warm-up was due this turn: the session correctly opens with retrieval, not a new lesson, so
        # there's legitimately nothing to capture yet (don't cry wolf).
        yield f"data: {json.dumps({'type':'lesson_saved','ok':False})}\n\n"

    # PROGRESS — server records ground truth
    for block in _extract_all_balanced(full_text, "PROGRESS:", "{", "}"):
        try:
            item = json.loads(block)
            stored = record_progress(track, item)
            if stored:
                yield f"data: {json.dumps({'type':'progress','item':stored})}\n\n"
        except Exception:
            pass

    # PREREQ — server builds the lazy learning graph (SE/Korean)
    for block in _extract_all_balanced(full_text, "PREREQ:", "{", "}"):
        try:
            p = json.loads(block)
            record_prereqs(track, p.get("id"), p.get("prereqs", []))
        except Exception:
            pass

    # CAREER_UPDATE — structured application tracker (career only)
    if track == "career":
        for block in _extract_all_balanced(full_text, "CAREER_UPDATE:", "{", "}"):
            try:
                entry = json.loads(block)
                stored = record_application(entry)
                if stored:
                    yield f"data: {json.dumps({'type':'career_update','entry':stored})}\n\n"
            except Exception:
                pass

    # ANKI cards — Korean only; tag each card with item:<id> for spaced-repetition mapping
    if track == "korean" and POS_ANKI_AUTOCARD:
        block = _extract_balanced(full_text, "ANKI_CARDS:", "[", "]")
        if block:
            try:
                cards = json.loads(block)
                added, queued, dup = [], 0, 0
                for c in cards:
                    # Always stamp the current lesson tag so per-lesson maturity has a uniform index;
                    # keep the explicit item:<id> tag too when the model pins one.
                    tags = ["personal-os", "korean", _korean_lesson_tag()]
                    if c.get("item"):
                        tags.append(f"item:{c['item']}")
                    st = add_or_queue_anki(c["front"], c["back"], tags=tags)
                    if st == "added":
                        added.append({"front": c.get("front",""), "back": c.get("back","")})
                    elif st == "duplicate":
                        dup += 1
                    else:
                        queued += 1
                yield f"data: {json.dumps({'type':'anki','count':len(added),'queued':queued,'duplicate':dup,'cards':added})}\n\n"
            except Exception:
                pass

    # VOCAB — panel + auto-create Anki cards. Vocab is the highest-yield use of SRS, so the
    # server creates the cards itself (reliable) rather than depending on the model emitting them
    # at session end. Recognition-direction Basic cards with an example sentence for context.
    block = _extract_balanced(full_text, "VOCAB:", "{", "}")
    if block:
        try:
            v = json.loads(block)
            words = v.get("words", [])
            yield f"data: {json.dumps({'type':'vocab','unit':v.get('unit',''),'words':words})}\n\n"
            if track == "korean" and words and POS_ANKI_AUTOCARD:
                added, queued, dup = [], 0, 0
                for w in words:
                    kor = (w.get("kor") or "").strip()
                    eng = (w.get("eng") or "").strip()
                    if not kor or not eng:
                        continue
                    back = eng
                    ex, ex_eng = (w.get("ex") or "").strip(), (w.get("ex_eng") or "").strip()
                    if ex:
                        back += f"<br><br><i>{ex}</i>"
                        if ex_eng:
                            back += f"<br>{ex_eng}"
                    st = add_or_queue_anki(kor, back, tags=["personal-os", "korean", "vocab", _korean_lesson_tag()])
                    if st == "added":
                        added.append({"front": kor, "back": back})
                    elif st == "duplicate":
                        dup += 1
                    else:
                        queued += 1
                if added or queued or dup:
                    yield f"data: {json.dumps({'type':'anki','count':len(added),'queued':queued,'duplicate':dup,'kind':'vocab','cards':added})}\n\n"
        except Exception:
            pass
    elif track == "korean" and fresh and not server_vocab_done:
        # Fresh Korean lesson, and the server couldn't card vocab from the lesson table either — surface it.
        yield f"data: {json.dumps({'type':'vocab_missing'})}\n\n"

    # TESTS — the DSA tutor defines LeetCode-style cases for the current problem; the frontend stores
    # them and runs the user's code against them via /run_tests.
    if track == "dsa":
        block = _extract_balanced(full_text, "TESTS:", "{", "}")
        if block:
            try:
                tj = json.loads(block)
                if tj.get("entry") and isinstance(tj.get("cases"), list) and tj["cases"]:
                    yield f"data: {json.dumps({'type':'tests','entry':tj['entry'],'cases':tj['cases'],'title':tj.get('title',''),'compare':tj.get('compare','exact'),'topic':tj.get('topic','')})}\n\n"
            except Exception:
                pass
        # LINE_NOTE — the tutor pins notes to specific editor lines; the frontend highlights them.
        lnblock = _extract_balanced(full_text, "LINE_NOTE:", "[", "]")
        if lnblock:
            try:
                notes = json.loads(lnblock)
                if isinstance(notes, list) and notes:
                    yield f"data: {json.dumps({'type':'line_notes','notes':notes})}\n\n"
            except Exception:
                pass

    # Flush any cards queued while Anki was offline in a prior session (now reachable)
    flushed = flush_pending_anki()
    if flushed:
        yield f"data: {json.dumps({'type':'anki','count':flushed,'kind':'flushed'})}\n\n"

    # Vault backup — commit after every completed exchange (best-effort, threaded)
    git_backup(f"{track or 'session'} {date.today()}")

    # Accountability — mark today complete for this track if real work happened
    if full_text.strip() and track in DAILY_TRACKS:
        mark_daily_activity(track)

    yield f"data: {json.dumps({'type':'done'})}\n\n"

# ── HTML ──────────────────────────────────────────────────────────────────────

# ── Transport layer moved to the FastAPI app (pos_api/) at cutover 2026-06-19. ──
# This module is now the LOGIC LIBRARY: `import personal_os_ui as core`.
# The embedded HTML now lives in pos_api/static/index.html; the legacy stdlib
# server + original HTML are preserved in personal_os_ui.legacy_backup.py.
