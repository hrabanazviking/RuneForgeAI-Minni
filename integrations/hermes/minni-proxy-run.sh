#!/bin/sh
# Start the Minni proxy for Vedis's Hermes instance (M-08).
# A PLAIN PROCESS for a serving window only -- no service, no unit.
# Prereqs: the user Ollama serve on :11435 (light tier) running;
# her config.yaml flipped on (minni-flip.sh on).
set -eu
FORGE="${MINNI_FORGE_DIR:-$HOME/minni-forge}"
HOME_VEDIS="$HOME/.hermes_Vedis_Ljosvefja"
PYTHONPATH="$FORGE" exec python3 -m minni.proxy \
  --config "$HOME_VEDIS/minni/minni.toml" \
  --host 127.0.0.1 --port 8644 --instance vedis-ljosvefja
