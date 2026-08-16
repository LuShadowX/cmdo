#!/usr/bin/env bash
#
# cmdo installer
#   curl -fsSL https://raw.githubusercontent.com/LuShadowX/cmdo/main/install.sh | bash
#
set -euo pipefail

REPO="LuShadowX/cmdo"
BRANCH="main"
RAW="https://raw.githubusercontent.com/${REPO}/${BRANCH}"

bold=$'\033[1m'; green=$'\033[32m'; yellow=$'\033[33m'; red=$'\033[31m'; dim=$'\033[2m'; off=$'\033[0m'
say()  { printf '%s\n' "$*"; }
ok()   { printf '%s✓%s %s\n' "$green" "$off" "$*"; }
warn() { printf '%s!%s %s\n' "$yellow" "$off" "$*"; }
fail() { printf '%s✗%s %s\n' "$red" "$off" "$*" >&2; exit 1; }

command -v python3 >/dev/null 2>&1 || fail "python3 is required but was not found on your PATH."
command -v curl    >/dev/null 2>&1 || fail "curl is required but was not found on your PATH."

# Prefer a system-wide install when we can write there, otherwise stay in $HOME.
if [ -d /usr/local/bin ] && [ -w /usr/local/bin ]; then
  BIN_DIR="/usr/local/bin"
  DATA_DIR="/usr/local/share/cmdo"
else
  BIN_DIR="$HOME/.local/bin"
  DATA_DIR="$HOME/.local/share/cmdo"
fi

say "${bold}Installing cmdo${off}"
say "${dim}  binary  ${BIN_DIR}/cmdo${off}"
say "${dim}  data    ${DATA_DIR}/commands.json${off}"

mkdir -p "$BIN_DIR" "$DATA_DIR"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

curl -fsSL "${RAW}/cmdo" -o "${TMP}/cmdo" || fail "could not download cmdo from ${RAW}/cmdo"
curl -fsSL "${RAW}/data/commands.json" -o "${TMP}/commands.json" || fail "could not download the command database"

# Refuse to install a half-downloaded database.
python3 -c "import json,sys; json.load(open(sys.argv[1]))" "${TMP}/commands.json" \
  || fail "the downloaded database is not valid JSON - aborting."

install -m 0755 "${TMP}/cmdo" "${BIN_DIR}/cmdo"
install -m 0644 "${TMP}/commands.json" "${DATA_DIR}/commands.json"

ok "installed $("${BIN_DIR}/cmdo" --version)"

case ":${PATH}:" in
  *":${BIN_DIR}:"*)
    say ""
    say "Try it:  ${bold}cmdo grep${off}   ${dim}·${off}   ${bold}cmdo how \"join two commands\"${off}"
    ;;
  *)
    shell_rc="$HOME/.bashrc"
    [ -n "${ZSH_VERSION:-}" ] && shell_rc="$HOME/.zshrc"
    case "${SHELL:-}" in */zsh) shell_rc="$HOME/.zshrc" ;; esac
    say ""
    warn "${BIN_DIR} is not on your PATH. Add it with:"
    say ""
    say "    echo 'export PATH=\"${BIN_DIR}:\$PATH\"' >> ${shell_rc}"
    say "    source ${shell_rc}"
    ;;
esac
