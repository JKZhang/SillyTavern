#!/usr/bin/env bash
# One-command regression against a throwaway SillyTavern server. Never reads a user's data root.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${SEMANTICA_STORY_PYTHON:?Set SEMANTICA_STORY_PYTHON to the absolute path of a Python with the pinned Semantica installed}"
export SEMANTICA_STORY_PYTHON
PY=${ST_BROWSER_PYTHON:-python3}
work=$(mktemp -d)
server=''
cleanup() {
    if [[ -n "$server" ]]; then
        kill "$server" 2>/dev/null || true
        wait "$server" 2>/dev/null || true
    fi
    rm -rf "$work"
}
trap cleanup EXIT
node_modules/.bin/eslint public/scripts/bookmarks.js public/scripts/extensions/semantica-story-memory/{index,composer,extract}.js
node --experimental-vm-modules --test tests/semantica-story-memory/extract.test.mjs
"$PY" tests/semantica-story-memory/test_backup.py -v
port=$("$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
sed -e 's/enableServerPlugins: false/enableServerPlugins: true/' \
    -e 's/enableServerPluginsAutoUpdate: true/enableServerPluginsAutoUpdate: false/' \
    default/config.yaml > "$work/config.yaml"
node server.js --configPath "$work/config.yaml" --dataRoot "$work/data" --port "$port" \
    --browserLaunchEnabled false > "$work/server.log" 2>&1 &
server=$!
export ST_TEST_ORIGIN="http://127.0.0.1:$port"
"$PY" - "$ST_TEST_ORIGIN" <<'PYTHON'
import sys, time, urllib.request
for _ in range(90):
    try:
        with urllib.request.urlopen(sys.argv[1] + "/csrf-token", timeout=1):
            break
    except OSError:
        time.sleep(1)
else:
    raise SystemExit("Temporary SillyTavern failed to start")
PYTHON
if ! node --experimental-vm-modules --test tests/semantica-story-memory/story-memory.test.mjs; then
    tail -60 "$work/server.log"
    exit 1
fi
kill "$server"
wait "$server" || true
server=''
"$PY" tests/semantica-story-memory/browser_comparison.py
