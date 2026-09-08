#!/bin/sh
# Start Personal OS on :7337.
#
# The venv is expected at ./.venv (see README). Keeping it outside the repo also
# repo: a virtualenv hardcodes absolute paths into its bin/ shebangs, so moving
# it breaks every console script. Recreating it here is a five-minute job worth
# doing sometime; it is not worth doing in the middle of another task.
PORT=7337
VENV=./.venv/bin/uvicorn

# Kill whatever holds the port, then WAIT for it to actually let go. Signalling
# a process and binding in the next instruction is a race: uvicorn --reload runs
# a supervisor plus a worker, and the socket stays bound for a moment after the
# signal. Without this loop the restart fails with EADDRINUSE about half the time.
if pids=$(lsof -ti:$PORT 2>/dev/null); then
  echo "stopping $(echo "$pids" | tr '\n' ' ')"
  kill $pids 2>/dev/null
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    lsof -ti:$PORT >/dev/null 2>&1 || break
    sleep 0.5
  done
  # Still there after 5s: it is not going to exit politely.
  if pids=$(lsof -ti:$PORT 2>/dev/null); then
    echo "forcing"
    kill -9 $pids 2>/dev/null
    sleep 1
  fi
fi

echo "starting on http://localhost:$PORT"
exec "$VENV" pos_api.app:app --port $PORT --reload
