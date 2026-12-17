#!/data/data/com.termux/files/usr/bin/bash
# Entry point used by OpenCode's /update command on Termux.
#
# By default this installs the pinned, hash-verified runtime built by CI, which
# is the supported path on memory-constrained devices. Pass --patch (or set
# OPENCODE_TERMUX_USE_PATCHER=1) to rebuild the JavaScript bundle on device
# from pinned upstream source instead, reusing the installed Bionic natives.
set -Eeuo pipefail

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
RUNTIME="$PREFIX/lib/opencode-termux"
MANAGER="$PREFIX/bin/opencode-termux"
REPO_DIR=""
if [[ -f "$RUNTIME/.opencode-termux-repo-dir" ]]; then
  IFS= read -r REPO_DIR < "$RUNTIME/.opencode-termux-repo-dir" || true
fi
if [[ ! -f "$REPO_DIR/install.sh" && -f "$PREFIX/opt/opencode-termux/install.sh" ]]; then
  REPO_DIR="$PREFIX/opt/opencode-termux"
fi

use_patcher="${OPENCODE_TERMUX_USE_PATCHER:-0}"
if [[ "${1:-}" == "--patch" ]]; then
  use_patcher=1
  shift
fi

if [[ "$use_patcher" == 1 ]]; then
  if [[ -x "$MANAGER" ]]; then
    "$MANAGER" patch "$@" && exit 0
  elif [[ -n "$REPO_DIR" && -f "$REPO_DIR/patcher/patch.sh" ]]; then
    bash "$REPO_DIR/patcher/patch.sh" "$@" && exit 0
  fi
  echo "On-device patching is unavailable or failed; falling back to the verified installer." >&2
fi

[[ -n "$REPO_DIR" && -f "$REPO_DIR/install.sh" ]] || {
  echo "Error: the managed repository checkout was not found." >&2
  exit 1
}

# The installer reads the pinned release metadata from the checkout, so the
# checkout must be advanced before installing. Without this, /update would
# reinstall the older pinned runtime even though a newer release exists.
if [[ ! -d "$REPO_DIR/.git" ]]; then
  echo "Error: the managed checkout at $REPO_DIR is not a Git work tree." >&2
  exit 1
fi
command -v git >/dev/null 2>&1 || { echo "Error: git is required to update the managed checkout." >&2; exit 1; }
git -C "$REPO_DIR" config core.filemode false
LOG="$(mktemp)"
if git -C "$REPO_DIR" pull --ff-only >"$LOG" 2>&1; then
  rm -f "$LOG"
else
  status=$?
  cat "$LOG" >&2
  rm -f "$LOG"
  echo "Error: could not fast-forward the managed checkout at $REPO_DIR. Resolve local changes and retry." >&2
  exit "$status"
fi
exec bash "$REPO_DIR/install.sh" "$@"
