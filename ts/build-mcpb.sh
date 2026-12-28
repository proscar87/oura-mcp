#!/usr/bin/env bash
# Builds the .mcpb — the one-click bundle for Claude Desktop.
#
# The bundle carries the compiled server AND its production dependencies, because
# Claude Desktop ships Node but installs nothing. Dev dependencies are excluded
# deliberately: with them the bundle is 78 MB, without them it's 3.
#
#     ./build-mcpb.sh          -> ../oura-mcp.mcpb
#
# REPRODUCIBLE: the same commit builds the same bytes. The dependencies come
# from package-lock.json (`npm ci`, not `npm install`), and the zip is written by
# scripts/pack-mcpb.mjs with sorted entries and the commit's timestamp. CI
# builds it twice and compares the two SHA-256s. Override the timestamp with
# SOURCE_DATE_EPOCH; outside a git checkout it falls back to 1980-01-01.
#
# Needs `npm ci` in this directory first: the packer and its pinned
# @anthropic-ai/mcpb are dev dependencies.
set -euo pipefail

cd "$(dirname "$0")"
OUT="${1:-../oura-mcp.mcpb}"
# Absolute from the start: the verification step cds elsewhere, and a relative
# path resolved from there points at nothing.
mkdir -p "$(dirname "$OUT")"
OUT="$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

echo "==> compiling"
# FROM AN EMPTY dist/. tsc only writes, never deletes: a module renamed or
# removed since the last local build left its old .js behind, and the bundle
# shipped it. CI starts clean so it never saw this; a local build did.
rm -rf dist
npx tsc

echo "==> staging"
mkdir -p "$STAGE/server"
cp -r dist "$STAGE/server/dist"
cp manifest.json icon.png "$STAGE/"

# THE LOCKFILE, not a fresh resolve. This step used to be `npm install` against
# a package.json with only `dependencies`, which resolves `^1.32.2` on the day
# of the build: the bundle shipped whatever the registry served that morning,
# not the versions CI had just tested, and two builds a week apart differed.
# `npm ci` needs package.json and the lock to agree, so the full package.json
# goes in for the install and the slim one replaces it afterwards.
cp package.json package-lock.json "$STAGE/server/"

echo "==> installing production dependencies from package-lock.json"
# NOT --silent: it swallows npm's error text, and this step already failed once
# with a corrupted cache while printing nothing but the exit code. A build that
# fails without saying why is the failure this whole repository is about.
# --ignore-scripts: neither runtime dependency has an install script, and one
# that appeared in a minor would run here, at build time, unreviewed.
if ! (cd "$STAGE/server" && npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
        ${NPM_CACHE:+--cache "$NPM_CACHE"} >"$STAGE/npm.log" 2>&1); then
  echo "npm install failed:" >&2
  cat "$STAGE/npm.log" >&2
  echo >&2
  echo "If it is the cache (EEXIST/EACCES under ~/.npm), retry with:" >&2
  echo "  NPM_CACHE=\$(mktemp -d) $0" >&2
  exit 1
fi

# A package.json with dependencies only: shipping the dev list would invite
# someone to install it. The lock goes too — `mcpb pack` ignores it anyway.
node -e '
  const p = require("./package.json");
  require("fs").writeFileSync(process.argv[1] + "/server/package.json",
    JSON.stringify({ name: p.name, version: p.version, type: "module",
                     dependencies: p.dependencies }, null, 2) + "\n");
' "$STAGE"
rm -f "$STAGE/server/package-lock.json"

echo "==> packing"
# THE PACKER IS PINNED EXACTLY, as a dev dependency (`@anthropic-ai/mcpb`
# 2.1.2 in package.json), not fetched with `npx` at build time. It used to be
# `npx mcpb pack`, which 404'd on every machine that had not installed the tool
# by hand — the package is scoped, the binary is not — and then
# `npx --yes @anthropic-ai/mcpb@2.1.2`, a registry download on every build. A
# minor of the packer is free to change which files go in, so bumping it is one
# reviewable line in package.json, and the lockfile pins what it pulls in.
if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
  SOURCE_DATE_EPOCH="$(git log -1 --format=%ct 2>/dev/null || echo 315532800)"
fi
export SOURCE_DATE_EPOCH
node scripts/pack-mcpb.mjs "$STAGE" "$OUT"

# THE OFFICIAL PACKER, as a cross-check. scripts/pack-mcpb.mjs exists only to
# make the bytes reproducible; it must never disagree with `mcpb pack` about
# WHICH files go in, nor about WHAT is in them. Same staged directory; per
# entry, the uncompressed length, the CRC-32 and the name, compared. The
# compressed sizes and dates differ on purpose and are left out.
CHECK="$(mktemp -d)"
trap 'rm -rf "$STAGE" "$CHECK"' EXIT
./node_modules/.bin/mcpb pack "$STAGE" "$CHECK/official.mcpb" >"$CHECK/pack.log" 2>&1 \
  || { echo "mcpb pack rejected the staged bundle:" >&2; cat "$CHECK/pack.log" >&2; exit 1; }
entries() {
  # `unzip -v` rows: Length Method Size Cmpr Date Time CRC-32 Name.
  unzip -v "$1" | awk 'NF >= 8 && $1 ~ /^[0-9]+$/ && length($7) == 8 {
    name = $8; for (i = 9; i <= NF; i++) name = name " " $i
    print $1, $7, name }' | sort -k3
}
entries "$CHECK/official.mcpb" >"$CHECK/official.txt"
entries "$OUT" >"$CHECK/ours.txt"
if [ ! -s "$CHECK/ours.txt" ] || ! diff "$CHECK/official.txt" "$CHECK/ours.txt" >"$CHECK/diff"; then
  echo "the reproducible packer and mcpb pack disagree on the files or their contents" >&2
  echo "(length, CRC-32, name; < mcpb pack, > ours):" >&2
  cat "$CHECK/diff" >&2
  exit 1
fi
echo "same files and contents as mcpb pack ($(wc -l <"$CHECK/ours.txt" | tr -d ' ') files)"

echo
echo "==> verifying the packed bundle actually starts"
VERIFY="$(mktemp -d)"
trap 'rm -rf "$STAGE" "$CHECK" "$VERIFY"' EXIT
(cd "$VERIFY" && unzip -q "$OUT")
# The handshake, not the source: the ugliest way an MCP server fails is by not
# completing it, and no unit test catches that.
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2026-07-28","capabilities":{},"clientInfo":{"name":"build","version":"1"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"oura_query","arguments":{"collection":"daily_sleep","day":"2026-01-15"}}}' \
  '{"jsonrpc":"2.0","id":3,"method":"resources/read","params":{"uri":"oura://collections"}}' \
  | OURA_SANDBOX=1 node --unhandled-rejections=strict \
        "$VERIFY/server/dist/main.js" >"$VERIFY/out.jsonl" 2>"$VERIFY/err" || true
# `|| true` IS THE POINT, under `set -euo pipefail`. Without it a bundle that
# dies at startup takes the script down on this very line, and the three checks
# below — each with its own message and one with `cat "$VERIFY/err"` — never run.
# The build failed silently in exactly the case they were written for, which is
# the failure this file says at the top it exists to prevent. The greps decide
# pass or fail; node's exit code adds nothing they do not already catch.

grep -q '"serverInfo"' "$VERIFY/out.jsonl" \
  || { echo "the bundle did not complete the handshake" >&2; cat "$VERIFY/err" >&2; exit 1; }

# A REAL QUERY, not just the handshake. The bundle ships with sample data on by
# default, and sample data that does not announce itself is this package's own
# thesis committed against its own users. The handshake alone cannot see that —
# it shipped unmarked once precisely because nothing here asked for data.
grep -q 'SANDBOX MODE' "$VERIFY/out.jsonl" \
  || { echo "sandbox data came back UNMARKED — a model would report it as the user's own" >&2
       tail -c 400 "$VERIFY/out.jsonl" >&2; exit 1; }

# --unhandled-rejections=strict, because two separate process crashes were found
# in one week and both were a promise or an event nobody was listening to. Under
# the default mode a floating rejection is a warning on stderr that nobody reads;
# under strict it takes the process down here, in the build, instead of on
# someone's machine mid-authorization.

# The resource is surface too, and it shipped in a bundle before anything here
# asked for it. A capability nobody exercises is one nobody notices breaking.
grep -q 'daily_sleep' "$VERIFY/out.jsonl" \
  || { echo "the collections resource returned nothing" >&2; exit 1; }

echo "handshake ok, sandbox data marked, and the resource answers"
echo "==> ok"
