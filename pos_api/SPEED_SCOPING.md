# Scoping: cutting per-turn latency (the ~3s floor)

## Problem
Every tutor turn spawns a fresh `claude --print …` subprocess. Measured cost (trivial prompt,
the app's exact flags):

| Condition | Time |
|---|---|
| Cold (spawn + feed + respond) — **current behavior** | **~2.9–3.3s**, model-independent (Opus ≈ Haiku ≈ Sonnet) |
| **Pre-warmed** (process booted, then fed input) | **0.37s** (input → first output) |

**Key finding:** the ~3s is almost entirely **process boot at spawn** (Node + Claude Code init +
auth handshake), NOT model thinking and NOT input processing. Once a process is booted, it answers
in ~0.4s + generation. (The `--strict-mcp-config` / `--setting-sources project,local` isolation
flags already trim what boot loads.)

## Goal
Remove the ~3s floor from every turn (Korean/SE/DSA/career) without sacrificing the invariants that
make the app reliable: **server owns ground truth**, the prompt is **rebuilt fresh each turn**,
token streaming, protocol-block parsing, and the tutor **isolation** flags.

## Recommended approach: a warm process pool ("pre-warm the next turn")
Because boot happens at spawn, we can **pre-spawn `claude` processes so they're already booted when
a turn arrives**. Each turn is still a one-shot `--print` with the full server-built prompt — the
prompt/session model does NOT change at all. Only *how we acquire the subprocess* changes.

The elegant version: **after a turn finishes streaming, spawn the next warm process in the
background.** It boots during the user's natural read/think/type gap (always > 3s), so by the time
they send again it's warm → ~0.4s + generation instead of ~3s + generation. Effectively free.

### Sketch
```python
class WarmClaude:
    CMD = ["claude","--print","--output-format","stream-json","--verbose",
           "--dangerously-skip-permissions","--strict-mcp-config","--setting-sources","project,local"]
    def __init__(self): self._proc = None
    def prewarm(self):                 # spawn one, leave stdin OPEN (it boots, then waits for stdin)
        if self._proc and self._proc.poll() is None: return
        self._proc = subprocess.Popen(self.CMD, stdin=PIPE, stdout=PIPE, stderr=PIPE,
                                      text=True, bufsize=1, cwd=VAULT)
    def acquire(self):                 # take the warm one (or cold-spawn if none/dead), refill async
        p = self._proc if (self._proc and self._proc.poll() is None) else None
        self._proc = None
        if p is None:
            p = subprocess.Popen(self.CMD, ...)   # fallback: cold (no worse than today)
        return p
```
- `stream_response` calls `pool.acquire()` instead of `subprocess.Popen(...)`, writes the prompt,
  closes stdin, and streams exactly as it does now (the drill gate, protocol parsing, everything
  unchanged).
- After the stream ends (or right when it starts), call `pool.prewarm()` so the next turn is warm.
- Pool size 1 is enough for a single user; trivially extends to 2.

### Why this is the right call (vs. the alternatives I considered)
- **Persistent session (one long-lived `--input-format stream-json` process)** — would accumulate
  its own conversation history, which fights "rebuild the prompt fresh every turn / server owns
  truth," and forces session-state management. The 0.37s warm number means we **don't need** it.
- **Claude Agent SDK** — same session-state tension; bigger dependency + re-plumb. Not worth it
  given the pool gets ~all the win with ~none of the risk.
- **Faster model** — rejected: the floor is boot, not model; and Adam wants Opus quality.

## Risks & mitigations
| Risk | Mitigation |
|---|---|
| Warm process dies/times out while idle | `acquire()` checks `poll()`; dead → cold-spawn fallback (no worse than today). Optional max-idle age → respawn. |
| Idle process holds resources/auth | One idle Node process; negligible. Pool size 1–2. |
| Race: two turns at once grab the same proc | Single-user, turns are serial; guard with a lock; fallback cold-spawn if empty. |
| Boot-time auth refresh quirks | Same auth path as today; the spike validates a full day of real use. |
| A warm proc booted with stale code after an edit | `prewarm()` re-reads nothing app-side (it's the CLI); our code changes still need the uvicorn restart, unchanged. |

## Validation plan (spike before committing)
1. Build `WarmClaude` behind a flag; wire into a COPY / the running app with an env toggle.
2. Measure real end-to-end turn latency (cold vs warm) on actual Korean/DSA turns — confirm ~3s→sub-second floor.
3. Confirm intact: streaming, the one-drill gate, protocol blocks (PROGRESS/VOCAB/TESTS/LINE_NOTE),
   isolation (no MCP/user-scope leak), DSA code injection.
4. Soak: use it for a day; watch `/tmp` logs + `error.log` for dead-proc fallbacks.

## Effort
**Small–medium.** It's a contained change: a ~40-line pool class + swapping the `Popen` call in
`stream_response` + a `prewarm()` after each turn. No prompt/session redesign. Reversible (flag).

## Recommendation
**Proceed.** The diagnostic flipped this from "risky re-plumb" to "contained, low-risk win": the
warm-pool keeps every invariant and the measurement says it turns ~3s into ~0.4s. Build it behind a
flag, validate per the plan, ship if the soak is clean.
