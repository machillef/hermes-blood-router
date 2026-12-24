#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
app="$HOME/.hermes/apps/blood-router"
plugin="$HOME/.hermes/plugins/web-blood-router"
mkdir -p "$app/engine" "$plugin" "$HOME/.hermes/cache/scratch"
export TMPDIR="$HOME/.hermes/cache/scratch"
python3 -c 'import refresh; assert refresh.source_id() == refresh.Path("approved-source").read_text().strip()'
printf '%s  %s\n' f4d067758f9349d96ba23b2f5e7ed0e4d8ec27d97313439eebbefcf288015954 "$app/fcb" | sha256sum -c -
test -x "$app/fcb"
# Deploy only the declared source files. No secrets or runtime state are copied.
for src in engine/main.blood engine/package.blood approved-source refresh.py; do
    install -m 600 "$src" "$app/$src.new"
    mv "$app/$src.new" "$app/$src"
done
for src in sandbox.py metrics.py fetch.py; do
    install -m 600 "web-blood-router/$src" "$plugin/$src.new"
    mv "$plugin/$src.new" "$plugin/$src"
done
python3 "$app/refresh.py"
for src in router.py __init__.py plugin.yaml; do
    install -m 600 "web-blood-router/$src" "$plugin/$src.new"
    mv "$plugin/$src.new" "$plugin/$src"
done
