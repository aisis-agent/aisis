#!/usr/bin/env bash
# The intent-grammar tests under the interpreter and hash-pinned dependencies CI uses (Python 3.12, scripts/requirements-ci.txt),
# so a host whose python3 is another version or has no aiohttp gets the same verdict as CI. uv builds the environment on first
# use and reuses its cache afterwards; no state is left in the checkout. Extra arguments replace the default test modules.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$here"
if [ "$#" -eq 0 ]; then
  set -- test_intent_grammar test_intent_route
fi
exec uv run --no-project -p 3.12 --with-requirements "$here/../../../scripts/requirements-ci.txt" python -m unittest "$@"
