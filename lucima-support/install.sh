#!/usr/bin/env bash
# Run as ubuntu. Fail closed if the data volume isn't mounted.
set -euo pipefail
cd "$(dirname "$0")"
repo=$(pwd -P)
disk=/home/ubuntu/datadisk
base=$disk/lucima-support
mountpoint -q "$disk"
test "$(findmnt -no SOURCE -T "$disk")" != "$(findmnt -no SOURCE -T /)"
test "$(id -un)" = ubuntu
install -d -m 0700 "$base" "$base/cache" "$base/tmp"
install -d -m 1777 "$base/work"
export npm_config_cache="$base/cache" TMPDIR="$base/tmp" XDG_CACHE_HOME="$base/cache"
stage=$(mktemp -d "$base/release.XXXXXXXX")
cp package.json package-lock.json runner.mjs journal.mjs versions.mjs "$stage/"
args=()
if [[ -n "${LUCIMA_REUSE_CATALOG:-}" ]]; then
    args+=(--reuse "$LUCIMA_REUSE_CATALOG")
fi
python3 -B snapshot.py --bot "$repo/.." --lucima "$disk/Lucima/source" --output "$stage/snapshot.json" "${args[@]}"
if [[ -d "$base/app/node_modules" ]] && cmp -s package-lock.json "$base/app/package-lock.json" &&
    cmp -s package.json "$base/app/package.json"; then
    # Reuse immutable package files on the same volume. Never run npm in a linked tree.
    cp -al "$base/app/node_modules" "$stage/node_modules"
fi
chmod 0755 "$stage"
(
    cd "$stage"
    umask 022
    if [[ ! -d node_modules ]]; then
        npm ci --ignore-scripts --no-audit --no-fund --fetch-retries=1 --fetch-timeout=35000
    fi
    node versions.mjs "$stage"
    node --check runner.mjs
    node --check journal.mjs
    node -e 'import("@anthropic-ai/claude-agent-sdk").then(m=>{if(!m.query) process.exit(1)})'
)
ln -s "$stage" "$stage.link"
mv -Tf "$stage.link" "$base/app"
sudo -n install -m 0644 lucima-support.socket lucima-support@.service /etc/systemd/system/
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now lucima-support.socket
sudo -n systemctl is-active lucima-support.socket
