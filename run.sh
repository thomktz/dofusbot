#!/usr/bin/env bash
# Start the brain backend (ws://127.0.0.1:8765/ws) and the webapp dev server (http://localhost:5173).
#   ./run.sh                  # real backend, target app Dofus, mode observe
#   ./run.sh --mock           # fixtures + mock LLM, no game needed
#   ./run.sh --app TextEdit   # any extra args go to python -m dofus_brain.server
#   BRAIN_PORT=8766 ./run.sh  # if 8765 is taken (the page is then opened with ?ws=...)
# Ctrl+C stops both.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

# A previously interrupted sudo run can orphan tcpdump.  Two tcpdump writers
# aimed at the same live PCAP interleave records, which makes the passive
# decoder miss otherwise-valid dialogue and fight events.  This launcher owns
# every project live capture, so clear stale listeners before making a new
# backend/listener pair.  Do not touch unrelated tcpdump processes.
stale_capture_pids="$({ ps -axo pid=,command= 2>/dev/null || true; } | awk '/tcpdump/ && /dofus-agent.*live\.pcap/ {print $1}')"
if [[ -n "$stale_capture_pids" ]]; then
  echo "stopping stale Dofus packet listener(s): $stale_capture_pids"
  kill $stale_capture_pids 2>/dev/null || true
  sleep 0.2
fi

# Native direct mode intentionally supports a root launch.  This is the
# original capture/launcher arrangement: the backend and the Dofus process
# share the same privilege level, so macOS does not turn a `sudo ./run.sh`
# invocation back into a user-owned Frida process.  It is opt-in at invocation
# time; normal `./run.sh` remains a normal-user launch.
if [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
  echo "run.sh: retaining root launch (native direct Dofus mode; no user demotion)"
fi

if [[ -f .venv/bin/activate ]]; then
  # shellcheck disable=SC1091
  source .venv/bin/activate
else
  echo "no .venv: python3 -m venv .venv && source .venv/bin/activate && pip install -e 'brain[mac,dev]' -e control" >&2
  exit 1
fi
[[ -d webapp/node_modules ]] || (cd webapp && npm install)

# The game and backend inherit this output stream. Keep it out of Terminal's
# potentially unbounded scrollback; retain a bounded diagnostic log instead.
log_dir="$ROOT/brain/data/logs"
echo "App output: $log_dir/launcher.log (rotated, max 50 MiB)"
exec > >(python "$ROOT/control/scripts/bounded_log.py" "$log_dir") 2>&1

# Homebrew node may lose a dylib after a dependency upgrade (e.g. libllhttp.9.3). Then put
# a compatible lib under .tools/libshim/ and run vite with node directly: npm's
# `#!/usr/bin/env node` goes through SIP-protected /usr/bin/env, which drops DYLD_* vars.
WEB_PORT="${WEB_PORT:-5173}"
PORT="${BRAIN_PORT:-8765}"

# `run.sh` is the one owner of the local app.  A previous Ctrl+C, a crashed
# Vite process, or an earlier sudo launch must not leave one half of the app
# holding its port and cause the newly-started backend to be torn down.
stop_listener() {
  local port="$1" pids pid
  pids="$(lsof -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
  [[ -z "$pids" ]] && return 0
  echo "stopping previous listener on port $port: $pids"
  for pid in $pids; do kill "$pid" 2>/dev/null || true; done
  for _ in 1 2 3 4 5; do
    sleep 0.2
    lsof -tiTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1 || return 0
  done
  echo "port $port is still in use; stop that process and run ./run.sh again" >&2
  exit 1
}

stop_listener "$PORT"
stop_listener "$WEB_PORT"

# Keep the dev-server's local asset proxy on the same backend as the WebSocket.
# This matters when BRAIN_PORT is overridden: item icons must not silently point
# at an old server on the default port.
export VITE_API_PORT="$PORT"
VITE=(npm run dev -- --port "$WEB_PORT")
if [[ -d .tools/libshim ]]; then
  export DYLD_FALLBACK_LIBRARY_PATH="$ROOT/.tools/libshim"
  VITE=(node node_modules/vite/bin/vite.js --port "$WEB_PORT")
fi

pids=()
cleanup() {
  trap - INT TERM EXIT
  for p in ${pids[@]+"${pids[@]}"}; do kill "$p" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

# The local model service is a normal-user process, exactly like Dofus.  The
# bundled binary is intentionally not assumed to be on PATH.  Start it only
# when the configured loopback endpoint is absent; Ollama loads qwen3.5:4b on
# demand, so this itself does not consume the model's ~5 GB.  A single
# inference worker prevents a second KV cache from exhausting unified memory.
OLLAMA_BIN="$ROOT/.tools/ollama/ollama"
export OLLAMA_MAX_LOADED_MODELS="${OLLAMA_MAX_LOADED_MODELS:-1}"
export OLLAMA_NUM_PARALLEL="${OLLAMA_NUM_PARALLEL:-1}"
if [[ " $* " != *" --mock "* ]] && [[ -x "$OLLAMA_BIN" ]] && ! curl -fsS --max-time 1 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  "$OLLAMA_BIN" serve &
  pids+=($!)
  echo "started local Ollama service"
fi

WS="ws://127.0.0.1:$PORT/ws"
URL="http://localhost:$WEB_PORT"
[[ "$PORT" == 8765 ]] || URL="$URL/?ws=$WS"

# Native macOS bridge failures can otherwise leave only "Segmentation fault"
# in Terminal.  Keep Python's fault handler on so any future native crash
# includes the Python thread that invoked it.
export PYTHONFAULTHANDLER=1
backend_restart_file="$ROOT/brain/config/.backend-restart-request"
export DOFUS_BACKEND_RESTART_FILE="$backend_restart_file"
rm -f "$backend_restart_file"
python -X faulthandler -m dofus_brain.server --port "$PORT" "$@" &
backend_pid=$!
pids+=("$backend_pid")
(cd webapp && exec "${VITE[@]}") &
vite_pid=$!
pids+=("$vite_pid")

echo "backend  $WS"
echo "webapp   $URL"
# bash 3.2 (macOS) has no `wait -n`: stop both as soon as either exits
while kill -0 "$vite_pid" 2>/dev/null; do
  if ! kill -0 "$backend_pid" 2>/dev/null; then
    if [[ -f "$backend_restart_file" ]]; then
      rm -f "$backend_restart_file"
      wait "$backend_pid" 2>/dev/null || true
      echo "restarting backend after requested reload"
      python -X faulthandler -m dofus_brain.server --port "$PORT" "$@" &
      backend_pid=$!
      pids+=("$backend_pid")
    else
      break
    fi
  fi
  sleep 1
done
