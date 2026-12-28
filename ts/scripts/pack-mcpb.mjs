#!/usr/bin/env node
// Packs a staged directory into a .mcpb, byte for byte the same on every run.
//
//     node scripts/pack-mcpb.mjs <staged-dir> <out.mcpb>
//
// WHY NOT `mcpb pack` ALONE. The official packer validates the manifest and
// picks the files, and this script reuses both of those from the same pinned
// package — `validateManifest` and `getAllFilesWithCount`, the functions `pack`
// itself calls. What it does not reuse is the zip step: `pack` stamps every
// entry with `new Date()` and takes files in `readdir` order, so two builds of
// the same commit never produce the same bytes, and nobody can check that the
// bundle attached to a release is the one this source builds. Here the entries
// are sorted, the permissions are normalised to 644/755 (npm's result depends on
// the umask), and the timestamp is SOURCE_DATE_EPOCH — the commit's own time
// when build-mcpb.sh calls it.
//
// The compression is fflate, pure JavaScript and pinned in package-lock.json,
// so the bytes do not depend on which zlib the machine happens to have.
import { createHash } from "node:crypto";
import { writeFileSync } from "node:fs";
import { resolve } from "node:path";

import { getAllFilesWithCount, readMcpbIgnorePatterns, validateManifest } from "@anthropic-ai/mcpb";
import { zipSync } from "fflate";

const [stageArg, outArg] = process.argv.slice(2);
if (!stageArg || !outArg) {
  console.error("usage: pack-mcpb.mjs <staged-dir> <out.mcpb>");
  process.exit(2);
}
const stage = resolve(stageArg);
const out = resolve(outArg);

// The same strict schema `mcpb pack` enforces, plus its icon check.
if (!validateManifest(stage)) {
  console.error("the manifest does not pass the MCPB schema; nothing was packed");
  process.exit(1);
}

/** A local-time Date whose fields are the UTC fields of the epoch given.
 *
 * Zip timestamps are DOS fields with no zone, and fflate fills them from the
 * Date's LOCAL getters — so the same instant packs differently in Mexico City
 * and in UTC. Building the Date from the UTC fields makes the stored fields the
 * same whatever TZ the build runs in.
 */
function fixedMtime() {
  const raw = (process.env.SOURCE_DATE_EPOCH ?? "").trim();
  const secs = raw === "" ? 315532800 /* 1980-01-01, the zip epoch */ : Number(raw);
  if (!Number.isInteger(secs) || secs < 315532800) {
    console.error(`SOURCE_DATE_EPOCH must be whole seconds after 1980-01-01, got «${raw}»`);
    process.exit(2);
  }
  const u = new Date(secs * 1000);
  return new Date(u.getUTCFullYear(), u.getUTCMonth(), u.getUTCDate(),
                  u.getUTCHours(), u.getUTCMinutes(), u.getUTCSeconds());
}

const mtime = fixedMtime();
const { files } = getAllFilesWithCount(stage, stage, {}, readMcpbIgnorePatterns(stage));
const entries = {};
for (const path of Object.keys(files).sort()) {
  const { data, mode } = files[path];
  const perms = mode & 0o111 ? 0o755 : 0o644;
  // os: 3 (Unix) so the external attributes carry the permissions, as `pack`
  // does on Unix — an entry point that loses its mode is a binary that will
  // not start.
  entries[path] = [data, { os: 3, attrs: perms << 16, mtime }];
}
const zip = zipSync(entries, { level: 9, mtime });
writeFileSync(out, zip);

const sha = createHash("sha256").update(zip).digest("hex");
console.log(`${Object.keys(entries).length} files, ${zip.length} bytes`);
console.log(`sha256 ${sha}  ${out}`);
