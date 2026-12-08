#!/usr/bin/env bash
# Ralf agent: a ralph-wiggum loop around `opencode run`.
#
# - waits until the sandbox reports a READY token budget,
# - runs opencode with the loop prompt (continuing the previous session),
# - kills opencode as soon as the sandbox enters COOLDOWN (upstream 502 = out of
#   tokens), waits for the budget to refill, then continues,
# - stops when progress.md contains the done marker or max iterations is reached.
set -uo pipefail

SANDBOX_URL="${RALF_SANDBOX_URL:-http://sandbox:4000}"
APT_PROXY="${RALF_APT_PROXY:-http://sandbox:3128}"
MODEL="${RALF_MODEL:?RALF_MODEL must be set}"
MODEL_CONTEXT="${RALF_MODEL_CONTEXT:-128000}"
MODEL_OUTPUT="${RALF_MODEL_OUTPUT:-16384}"
README="${RALF_README:-readme.md}"
PROGRESS="${RALF_PROGRESS:-progress.md}"
DONE_MARKER="${RALF_DONE_MARKER:-RALF_STATUS: DONE}"
MAX_ITERATIONS="${RALF_MAX_ITERATIONS:-0}"     # 0 = unlimited
CONTINUE_SESSION="${RALF_CONTINUE_SESSION:-true}"
ERROR_BACKOFF="${RALF_ERROR_BACKOFF:-60}"
MAX_CONSECUTIVE_ERRORS="${RALF_MAX_CONSECUTIVE_ERRORS:-10}"
POLL_INTERVAL="${RALF_POLL_INTERVAL:-5}"
PROMPT_FILE="${RALF_PROMPT_FILE:-/opt/ralf/prompt.md}"
STATE_DIR="$HOME/.local/share/opencode"

log() { echo "[ralf-agent $(date -u +%FT%TZ)] $*"; }

# --- one-time setup ---------------------------------------------------------
setup() {
  # Company CA certificates (/certificates/*.crt): Temurin's script, run as root, adds them
  # to the JVM truststore and the system bundle that Python/Node/curl are pointed at.
  if [[ -n "${USE_SYSTEM_CA_CERTS:-}" ]] && compgen -G "/certificates/*.crt" >/dev/null; then
    log "installing CA certificates: $(cd /certificates && echo *.crt)"
    sudo env USE_SYSTEM_CA_CERTS=1 JAVA_HOME="$JAVA_HOME" PATH="$PATH" /__cacert_entrypoint.sh true
  fi

  printf 'Acquire::http::Proxy "%s";\nAcquire::https::Proxy "%s";\n' "$APT_PROXY" "$APT_PROXY" \
    | sudo tee /etc/apt/apt.conf.d/01ralf-proxy >/dev/null
  if [[ -n "${APT_MIRROR_URL:-}" ]]; then
    sudo sed -i -E "s#https?://(archive|security|ports)\.ubuntu\.com/ubuntu(-ports)?/?#${APT_MIRROR_URL%/}/#g" \
      /etc/apt/sources.list.d/*.sources /etc/apt/sources.list 2>/dev/null || true
  fi

  mkdir -p "$HOME/.config/opencode"
  jq -n \
    --arg base "$SANDBOX_URL/v1" --arg model "$MODEL" \
    --argjson ctx "$MODEL_CONTEXT" --argjson out "$MODEL_OUTPUT" '{
      "$schema": "https://opencode.ai/config.json",
      autoupdate: false,
      share: "disabled",
      model: ("ralf/" + $model),
      small_model: ("ralf/" + $model),
      provider: { ralf: {
        npm: "@ai-sdk/openai-compatible",
        name: "Ralf sandbox",
        options: { baseURL: $base, apiKey: "sandbox-injects-real-key" },
        models: { ($model): { name: $model, limit: { context: $ctx, output: $out } } }
      } },
      compaction: { auto: true, prune: true },
      permission: { edit: "allow", bash: "allow", webfetch: "deny" }
    }' > "$HOME/.config/opencode/opencode.json"

  git config --global user.name  "${GIT_AUTHOR_NAME:-ralf}"
  git config --global user.email "${GIT_AUTHOR_EMAIL:-ralf@localhost}"
  git config --global --add safe.directory /workspace

  cd /workspace || exit 1
  [[ -f "$README" ]] || log "WARNING: $README not found in /workspace"
  if [[ -f "$README" ]] && ! grep -q "$PROGRESS" "$README"; then
    log "WARNING: $README does not link $PROGRESS; the agent may not find its notes after compaction"
  fi
  [[ -f "$PROGRESS" ]] || printf '# Progress\n\n_Nothing yet._\n' > "$PROGRESS"

  PROMPT="$(sed -e "s|{{README}}|$README|g" -e "s|{{PROGRESS}}|$PROGRESS|g" \
                -e "s|{{DONE_MARKER}}|$DONE_MARKER|g" "$PROMPT_FILE")"
}

sandbox_state() {
  curl -fs --max-time 5 "$SANDBOX_URL/ralf/status" | jq -r '.state' 2>/dev/null || echo "unreachable"
}

wait_until_ready() {
  local announced=""
  while true; do
    local status state
    status="$(curl -fs --max-time 620 "$SANDBOX_URL/ralf/wait?timeout=600" 2>/dev/null)"
    state="$(jq -r '.state' <<<"$status" 2>/dev/null)"
    [[ "$state" == "ready" ]] && return 0
    if [[ -z "$announced" ]]; then
      log "sandbox state '${state:-unreachable}', waiting (~$(jq -r '.seconds_until_ready // "?"' <<<"$status" 2>/dev/null)s)"
      announced=1
    fi
    [[ -z "$state" ]] && sleep "$POLL_INTERVAL"
  done
}

is_done() { [[ -f "$PROGRESS" ]] && grep -qxF "$DONE_MARKER" "$PROGRESS"; }

# Runs opencode in its own process group; returns 0 ok, 1 error, 2 cooldown-interrupted.
run_once() {
  local args=(run --model "ralf/$MODEL")
  if [[ "$CONTINUE_SESSION" == "true" && -f "$STATE_DIR/.ralf-has-session" ]]; then
    args+=(--continue)
  fi
  setsid opencode "${args[@]}" "$PROMPT" &
  local pid=$! interrupted=0
  OC_PID=$pid
  touch "$STATE_DIR/.ralf-has-session"

  while kill -0 "$pid" 2>/dev/null; do
    sleep "$POLL_INTERVAL"
    if [[ "$(sandbox_state)" == "cooldown" ]]; then
      log "sandbox entered COOLDOWN (out of tokens) -> stopping opencode"
      interrupted=1
      kill -INT -- "-$pid" 2>/dev/null
      for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
      kill -KILL -- "-$pid" 2>/dev/null
      break
    fi
  done
  wait "$pid"; local rc=$?
  ((interrupted)) && return 2
  ((rc == 0)) && return 0
  return 1
}

# --- main loop --------------------------------------------------------------
setup
OC_PID=""
trap 'log "terminating"; [[ -n "$OC_PID" ]] && kill -TERM -- "-$OC_PID" 2>/dev/null; exit 143' TERM INT

iteration=0 errors=0
while true; do
  if is_done; then log "done marker found in $PROGRESS - stopping"; exit 0; fi
  if ((MAX_ITERATIONS > 0 && iteration >= MAX_ITERATIONS)); then
    log "reached RALF_MAX_ITERATIONS=$MAX_ITERATIONS - stopping"; exit 0
  fi
  wait_until_ready
  iteration=$((iteration + 1))
  log "iteration $iteration"
  run_once; rc=$?
  case $rc in
    0) errors=0 ;;
    2) errors=0; iteration=$((iteration - 1)) ;;   # interruption does not count
    *) errors=$((errors + 1))
       if [[ "$(sandbox_state)" == "cooldown" ]]; then
         log "opencode exited during COOLDOWN"; errors=0; continue
       fi
       log "opencode failed ($errors/$MAX_CONSECUTIVE_ERRORS), backing off ${ERROR_BACKOFF}s"
       ((errors >= MAX_CONSECUTIVE_ERRORS)) && { log "too many consecutive errors - stopping"; exit 1; }
       sleep "$ERROR_BACKOFF" ;;
  esac
done
