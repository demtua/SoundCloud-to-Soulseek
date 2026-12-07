#!/usr/bin/env bash
# SC2SS for Chromebooks (Linux) and other Linux computers.
#
#   bash sc2ss.sh               set up (first time only) and start SC2SS
#   bash sc2ss.sh --update      also get the newest SoundCloud / Soulseek libraries, then start
#   bash sc2ss.sh --selftest    check that everything SC2SS needs works
#   bash sc2ss.sh --setup-only  set up without starting
#   bash sc2ss.sh cli <args>    the command-line version (same options as run.bat)
#   bash sc2ss.sh --uninstall   remove SC2SS from the app launcher and delete its Python setup
#
# After the first run, SC2SS is in the app launcher (Chromebook: in the "Linux apps" folder).
# Needs Python 3.11+ with Tk; on a Chromebook (Debian 12 or newer) this installs it for you.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
SETUP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/sc2ss"
VENV="$SETUP_DIR/venv"
PY="$VENV/bin/python"
STAMP="$VENV/.sc2ss-requirements"
ACTION="${1:-}"

say() { printf '\033[1;32m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mSC2SS:\033[0m %s\n' "$*" >&2; exit 1; }

cd "$APP_DIR"
[ -f sc2ss_launcher.py ] || die "sc2ss_launcher.py not found next to this script."

if [ "$ACTION" = "--uninstall" ]; then
  if [ -x "$PY" ]; then "$PY" -m sc2ss.linux_install uninstall || true; fi
  rm -rf "$SETUP_DIR"
  say "SC2SS removed from the launcher. This folder (settings, downloads) was kept: $APP_DIR"
  exit 0
fi

[ -w "$APP_DIR" ] || die "this folder is read-only. Copy the SC2SS folder into 'Linux files' first."

# ---- 1. Python 3.11+ with Tk ----------------------------------------------------------------
apt_install() {
  command -v apt-get >/dev/null 2>&1 || die "please install these with your package manager: $*"
  local sudo=sudo
  if [ "$(id -u)" = 0 ]; then sudo=; fi
  say "Installing $* (this can take a few minutes)..."
  $sudo apt-get update -qq || die "couldn't reach the Linux package servers (no internet?)"
  $sudo env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >/dev/null ||
    die "couldn't install $*"
}

pick_python() {
  local c
  for c in python3 python3.14 python3.13 python3.12 python3.11; do
    if command -v "$c" >/dev/null 2>&1 &&
       "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
      command -v "$c"
      return 0
    fi
  done
  return 1
}

venv_ok() { [ -x "$PY" ] && "$PY" -c 'import tkinter' >/dev/null 2>&1; }

if ! venv_ok; then
  command -v python3 >/dev/null 2>&1 || apt_install python3
  SYS_PY="$(pick_python)" || die "SC2SS needs Python 3.11 or newer, but this Linux has $(python3 --version 2>&1).
  On a Chromebook: Settings > About ChromeOS > Developers > Linux development environment,
  then upgrade it (or remove Linux and turn it on again to get the newest version)."
  VER="$("$SYS_PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
  if [ "$SYS_PY" = "$(command -v python3)" ]; then TK_PKG=python3-tk; else TK_PKG="python$VER-tk"; fi

  NEED=()
  "$SYS_PY" -c 'import tkinter' >/dev/null 2>&1 || NEED+=("$TK_PKG")
  "$SYS_PY" -c 'import ensurepip' >/dev/null 2>&1 || NEED+=("python$VER-venv")
  FONTS="$(fc-list 2>/dev/null || true)"     # (not piped into grep -q: breaks with pipefail)
  if ! grep -qiE 'noto sans|roboto|arimo|dejavu sans|liberation sans' <<<"$FONTS" &&
     [ ! -e /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf ]; then
    NEED+=(fonts-dejavu-core)
  fi
  if [ ${#NEED[@]} -gt 0 ]; then apt_install "${NEED[@]}"; fi

  say "Setting up Python $VER for SC2SS in $SETUP_DIR ..."
  rm -rf "$VENV"
  mkdir -p "$SETUP_DIR"
  if ! "$SYS_PY" -m venv "$VENV" >/dev/null 2>&1; then
    rm -rf "$VENV"
    apt_install "python$VER-venv"
    "$SYS_PY" -m venv "$VENV" || die "couldn't create the Python environment"
  fi
  venv_ok || die "Python's window toolkit (Tk) is missing. Install it with: sudo apt install $TK_PKG"
fi

# ---- 2. Libraries ----------------------------------------------------------------------------
REQ_HASH="$(md5sum requirements.txt | cut -d' ' -f1)"
if [ "$ACTION" = "--update" ] || [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$REQ_HASH" ]; then
  say "Installing SC2SS's libraries (the first time takes a minute)..."
  "$PY" -m pip install --quiet --disable-pip-version-check --upgrade pip
  "$PY" -m pip install --quiet --disable-pip-version-check -r requirements.txt
  if [ "$ACTION" = "--update" ]; then
    "$PY" -m pip install --quiet --disable-pip-version-check --upgrade yt-dlp aioslsk
  fi
  echo "$REQ_HASH" > "$STAMP"
fi

# ---- 3. App launcher entry (refreshed every time, in case this folder moved) -----------------
"$PY" -m sc2ss.linux_install install "$PY" "$APP_DIR" >/dev/null || say "(couldn't add the launcher icon)"

# ---- 4. Go -----------------------------------------------------------------------------------
case "$ACTION" in
  --selftest) exec "$PY" sc2ss_launcher.py --selftest ;;
  --setup-only) say "Ready. Open SC2SS from the app launcher."; exit 0 ;;
  cli) shift; exec "$PY" -m sc2ss "$@" ;;
esac
say "Starting SC2SS. Next time just open it from the app launcher."
nohup "$PY" sc2ss_launcher.py >/dev/null 2>&1 &
disown
