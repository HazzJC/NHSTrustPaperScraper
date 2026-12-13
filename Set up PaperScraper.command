#!/bin/bash
# Double-click this once on a new Mac. It installs everything PaperScraper needs, inside this folder
# and your own user account. It does not need an administrator password and is safe to run again.
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
stop() { echo; echo "SET-UP DID NOT FINISH: $1"; echo "Nothing is broken. Fix the point above and double-click this file again."; echo; read -r -p "Press Return to close this window. "; exit 1; }

echo "Setting up PaperScraper in: $(pwd)"
echo
[ "$(uname)" = "Darwin" ] || stop "PaperScraper is built for a Mac."

echo "Step 1 of 4: the tool that manages Python (uv)"
if ! command -v uv >/dev/null 2>&1; then
  echo "  Not installed yet. Downloading it from astral.sh (the publisher) ..."
  curl -LsSf https://astral.sh/uv/install.sh | sh || stop "uv could not be downloaded. Check the internet connection."
  export PATH="$HOME/.local/bin:$PATH"
fi
command -v uv >/dev/null 2>&1 || stop "uv was installed but cannot be found. Close this window, open the file again."
echo "  Ready: $(uv --version)"

echo "Step 2 of 4: Python and the libraries PaperScraper uses (a few minutes the first time)"
uv sync || stop "The libraries could not be installed. Check the internet connection."

echo "Step 3 of 4: the built-in browser used for the few NHS sites that need one"
uv run playwright install chromium || echo "  Could not install it. PaperScraper still works; a few sites will be skipped until this succeeds."

echo "Step 4 of 4: checking the organisation list and the database"
uv run papers registry sync || stop "The organisation list could not be loaded."
uv run papers status >/dev/null 2>&1

echo
echo "ALL DONE. To use PaperScraper, double-click 'Start PaperScraper.command'."
echo
read -r -p "Press Return to close this window. "
