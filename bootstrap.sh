#!/data/data/com.termux/files/usr/bin/bash
# First-install bootstrap for a fresh Termux.
#
# This is the only script that must work before the project is installed: it
# assumes nothing beyond a working Termux base (bash, pkg/apt and a network).
# It installs the tools install.sh needs, then hands over to the pinned
# installer. Later updates use the patcher embedded in the installed runtime.
set -Eeuo pipefail

PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
REPO_OWNER="${OPENCODE_TERMUX_REPO_OWNER:-RC805700}"
REPO_NAME="${OPENCODE_TERMUX_REPO_NAME:-opencode-termux}"
INSTALL_URL="${OPENCODE_TERMUX_INSTALL_URL:-https://raw.githubusercontent.com/$REPO_OWNER/$REPO_NAME/master/install.sh}"

if [[ ! -d "$PREFIX" ]]; then
  echo "Error: Termux prefix not found at $PREFIX. This bootstrap only supports Termux on Android." >&2
  exit 1
fi
case "$(uname -m)" in
  aarch64|x86_64) ;;
  *)
    echo "Error: unsupported architecture '$(uname -m)'. Supported: aarch64 and x86_64." >&2
    exit 1
    ;;
esac
if ! command -v pkg >/dev/null 2>&1 && ! command -v apt >/dev/null 2>&1; then
  echo "Error: neither pkg nor apt is available; this does not look like Termux." >&2
  exit 1
fi

PKG="pkg"
command -v pkg >/dev/null 2>&1 || PKG="apt"

# Termux base is minimal: declare every command install.sh and the patcher use
# instead of relying on transitive package dependencies.
missing=()
for cmd in curl git tar sha256sum awk find grep sed; do
  command -v "$cmd" >/dev/null 2>&1 || missing+=("$cmd")
done
if ((${#missing[@]})); then
  echo "Installing bootstrap dependencies: ${missing[*]}"
  packages=(curl git tar coreutils gawk findutils grep sed)
  if ! "$PKG" install -y "${packages[@]}"; then
    # A fresh Termux may have no package index yet.
    "$PKG" update -y
    "$PKG" install -y "${packages[@]}"
  fi
fi
for cmd in curl git tar sha256sum awk find grep sed; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Error: required command is still missing: $cmd" >&2; exit 1; }
done

SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
  SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
fi
if [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/install.sh" ]]; then
  # Running from a checkout: use its installer directly.
  exec bash "$SCRIPT_DIR/install.sh" "$@"
fi

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
echo "Downloading the OpenCode Termux installer..."
curl --fail --location --silent --show-error --retry 3 --retry-all-errors \
  --proto '=https' --proto-redir '=https' "$INSTALL_URL" -o "$tmp"
bash "$tmp" "$@"
