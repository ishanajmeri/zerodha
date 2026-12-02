#!/usr/bin/env bash
# Stops the host dev servers started by `npm run dev`: the API on :8000 and the dashboard on :3000. Only kills
# host processes; Docker's port forwarders (when the compose `api`/`dashboard` containers hold those ports) are
# left alone.
set -uo pipefail

for port in 8000 3000; do
  pids=$(lsof -a -t -nP -iTCP:"$port" -sTCP:LISTEN -c '^com.docke' 2>/dev/null || true)
  if [ -n "$pids" ]; then
    echo "stopping :$port (pid $(echo $pids | tr '\n' ' '))"
    kill $pids 2>/dev/null || true
  fi
done
# uvicorn --reload runs a watcher parent next to the worker that holds the port.
pkill -f "uvicorn app.main:app" 2>/dev/null || true
exit 0
