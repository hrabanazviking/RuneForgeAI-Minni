#!/bin/sh
# Flip Vedis's Hermes instance between her direct Gufo provider
# (off: byte-identical to the pre-Minni configuration) and the
# Minni proxy (on). Usage: minni-flip.sh on|off|status
set -eu
CFG="$HOME/.hermes_Vedis_Ljosvefja/config.yaml"
python3 - "$CFG" "${1:-status}" <<'PYEOF'
import re, sys
path, mode = sys.argv[1], sys.argv[2]
GUFO = 'http://100.77.167.10:11445/v1'
PROXY = 'http://127.0.0.1:8644/v1'
text = open(path, encoding='utf-8').read()
pat = re.compile(r'^(\s*base_url:\s*")(' + re.escape(GUFO) + '|' +
                 re.escape(PROXY) + r')(")', re.M)
m = pat.search(text)
if not m:
    sys.exit('flip: no active model base_url line found; no change')
current = m.group(2)
if mode == 'status':
    print('minni flip state:', 'on (proxy)' if current == PROXY
          else 'off (direct Gufo)')
elif mode in ('on', 'off'):
    target = PROXY if mode == 'on' else GUFO
    if current == target:
        print(f'flip: already {mode}')
    else:
        open(path, 'w', encoding='utf-8').write(
            pat.sub(lambda mm: mm.group(1) + target + mm.group(3),
                    text, count=1))
        print(f'flip: base_url now {target}')
else:
    sys.exit('usage: minni-flip.sh on|off|status')
PYEOF
