#!/data/data/com.termux/files/usr/bin/bash
# Rebuild the OpenCode JavaScript bundle from pinned upstream source on device.
#
# This entry point only checks dependencies; the work is done by patch.py next
# to it. It is installed inside the managed runtime, so it keeps working after
# the checkout is gone.
set -Eeuo pipefail

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
SELF_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
RUNTIME="${OPENCODE_RUNTIME:-$PREFIX/lib/opencode-termux}"

install_deps=0
for arg in "$@"; do
  case "$arg" in
    --install-deps) install_deps=1 ;;
  esac
done

if ! command -v bun >/dev/null 2>&1; then
  echo "Error: bun is required. Install it with: pkg install bun" >&2
  exit 1
fi
if ! command -v git >/dev/null 2>&1; then
  echo "Error: git is required. Install it with: pkg install git" >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  if (( install_deps )); then
    echo "Installing python..."
    pkg install -y python
  else
    echo "Error: python3 is required. Install it with: pkg install python" >&2
    echo "Or rerun with --install-deps." >&2
    exit 1
  fi
fi
[[ -f "$RUNTIME/.opencode-termux-version" ]] || {
  echo "Error: the OpenCode Termux runtime is not installed at $RUNTIME." >&2
  exit 1
}

# The OpenCode launcher clears LD_PRELOAD, which also disables Termux's
# shebang rewriting for every child process. Build tools use /usr/bin/env
# shebangs that do not exist on Android, so restore termux-exec here.
termux_exec="$PREFIX/lib/libtermux-exec.so"
if [[ -e "$termux_exec" && ":${LD_PRELOAD:-}:" != *":$termux_exec:"* ]]; then
  export LD_PRELOAD="$termux_exec${LD_PRELOAD:+:$LD_PRELOAD}"
fi

exec python3 "$SELF_DIR/patch.py" --runtime "$RUNTIME" "$@"
