#!/usr/bin/env bash
# setup.sh - install everything kicad_release.py needs (Linux / macOS).
#   KiCad 9 (kicad-cli), Python packages, Interactive HTML BOM plugin, xvfb for headless renders.
# Usage:  bash Linux/setup.sh            (asks for sudo where needed)
set -euo pipefail

say() { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

OS="$(uname -s)"
say "Platform: $OS"

# ------------------------------------------------------------------ KiCad
if have kicad-cli; then
  say "KiCad found: $(kicad-cli version)"
else
  say "Installing KiCad 9"
  if [ "$OS" = "Darwin" ]; then
    have brew || { echo "Install Homebrew first: https://brew.sh"; exit 1; }
    brew install --cask kicad
  elif have apt-get; then
    sudo apt-get update
    sudo apt-get install -y software-properties-common
    sudo add-apt-repository -y ppa:kicad/kicad-9.0-releases
    sudo apt-get update
    sudo apt-get install -y --install-recommends kicad
  elif have dnf; then
    sudo dnf install -y kicad kicad-packages3d
  elif have pacman; then
    sudo pacman -S --needed --noconfirm kicad kicad-library kicad-library-3d
  else
    echo "Please install KiCad 8 or 9 from https://www.kicad.org/download/ and re-run."; exit 1
  fi
fi

# ------------------------------------------------------------------ helpers
if [ "$OS" = "Linux" ]; then
  if have apt-get; then sudo apt-get install -y xvfb python3-pip python3-venv git || true
  elif have dnf; then sudo dnf install -y xorg-x11-server-Xvfb python3-pip git || true
  elif have pacman; then sudo pacman -S --needed --noconfirm xorg-server-xvfb python-pip git || true
  fi
fi

# ------------------------------------------------------------------ Python packages
# Use the Python that ships the pcbnew module (KiCad's), so the iBOM plugin works too.
PY=python3
if [ "$OS" = "Darwin" ]; then
  KPY=$(ls -d /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/*/bin/python3 2>/dev/null | tail -1 || true)
  [ -n "${KPY:-}" ] && PY="$KPY"
fi
for cand in "$PY" /usr/bin/python3; do
  if "$cand" -c "import pcbnew" >/dev/null 2>&1; then PY="$cand"; break; fi
done
say "Installing Python packages into: $PY"
PKGS="reportlab pypdf pypdfium2 svglib numpy pillow InteractiveHtmlBom"
"$PY" -m pip install --user --upgrade $PKGS 2>/dev/null \
  || "$PY" -m pip install --user --upgrade --break-system-packages $PKGS

say "Done. Make a release with:"
echo "   $PY $(cd "$(dirname "$0")/.." && pwd)/kicad_release.py  /path/to/your/kicad/project"
