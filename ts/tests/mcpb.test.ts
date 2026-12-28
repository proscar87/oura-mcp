/**
 * The `.mcpb`: the manifest against the official schema, the launch command as
 * Claude Desktop builds it, and — when a built bundle is given — the server
 * started FROM the bundle, the way a host starts it.
 *
 * Everything here uses `@anthropic-ai/mcpb`, pinned exactly in package.json:
 * the package whose README says Claude for macOS and Windows uses its code «to
 * implement its own support of MCP Bundles». So the schema is the one the
 * packer enforces and the substitution is the one the host performs, not a
 * reading of the spec (https://github.com/modelcontextprotocol/mcpb/blob/main/MANIFEST.md).
 *
 * The bundle half runs when OURA_MCPB points at a built `.mcpb` (CI's Bundle
 * job sets it after `build-mcpb.sh`). With OURA_MCPB_REQUIRED set and no
 * bundle, it fails instead of skipping: a suite that skips in the one job that
 * exists to run it is the `16 skipped` this repository already paid for once.
 */

import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync, existsSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, sep } from "node:path";
import { fileURLToPath } from "node:url";

import { MANIFEST_SCHEMAS, getMcpConfigForManifest, validateManifest } from "@anthropic-ai/mcpb";
import { unzipSync } from "fflate";
import { afterAll, describe, expect, it } from "vitest";

const TS = join(dirname(fileURLToPath(import.meta.url)), "..");
const manifestPath = join(TS, "manifest.json");
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const manifest: any = JSON.parse(readFileSync(manifestPath, "utf8"));

const PLACEHOLDER = /\$\{[^}]+\}/;

/** The launch config exactly as the host computes it, for a given user config. */
async function launchConfig(userConfig: Record<string, unknown>, extensionPath = "/bundle") {
  const cfg = await getMcpConfigForManifest({
    manifest,
    extensionPath,
    systemDirs: { HOME: "/home/x", DESKTOP: "/home/x/Desktop", DOCUMENTS: "/home/x/Documents" },
    userConfig: userConfig as never,
    pathSeparator: sep,
  });
  if (!cfg) throw new Error("the host would not start this server at all");
  return cfg;
}

describe("manifest.json", () => {
  it("passes the strict MCPB schema the packer enforces, icon included", () => {
    expect(Object.keys(MANIFEST_SCHEMAS)).toContain(manifest.manifest_version);
    expect(validateManifest(manifestPath)).toBe(true);
  });

  it("launches its own entry point", () => {
    expect(manifest.server.mcp_config.args).toContain(`\${__dirname}/${manifest.server.entry_point}`);
  });

  it("uses every option it asks for, and asks for every option it uses", () => {
    const used = new Set(
      [...JSON.stringify(manifest.server.mcp_config).matchAll(/\$\{user_config\.([^}]+)\}/g)]
        .map((m) => m[1]));
    expect(used).toEqual(new Set(Object.keys(manifest.user_config)));
  });

  it("only sets variables the server actually reads", () => {
    const src = readdirSync(join(TS, "src"))
      .map((f) => readFileSync(join(TS, "src", f), "utf8")).join("\n");
    for (const name of Object.keys(manifest.server.mcp_config.env)) {
      expect(src, `${name} is set by the manifest and read by nothing`).toContain(`process.env.${name}`);
    }
  });
});

describe("the launch command, as the host builds it", () => {
  // THE BUG THIS FILE WAS WRITTEN FOR. An optional option with no `default`
  // and no value is NOT substituted: the host passes the literal text
  // `${user_config.personal_token}` as OURA_PAT (mcpb issue #250, open,
  // https://github.com/modelcontextprotocol/mcpb/issues/250). Masked while the
  // sample-data box is on; the moment someone turns it off to connect their own
  // account by OAuth, the server finds a non-empty OURA_PAT, sends the
  // placeholder to Oura as a bearer token, gets a 401, and never reaches the
  // OAuth path at all. The fix is `"default": ""` on every optional string.
  for (const [label, userConfig] of [
    ["fresh install, nothing touched", {}],
    ["sample data turned off, nothing else filled in", { sandbox: false }],
  ] as const) {
    it(`leaves no unresolved placeholder: ${label}`, async () => {
      const cfg = await launchConfig(userConfig);
      for (const [k, v] of Object.entries(cfg.env ?? {})) {
        expect(v, `${k} reaches the server as the literal «${v}»`).not.toMatch(PLACEHOLDER);
      }
      for (const a of cfg.args ?? []) expect(a).not.toMatch(PLACEHOLDER);
    });
  }

  it("starts in sample-data mode by default and leaves it when asked", async () => {
    expect((await launchConfig({})).env?.OURA_SANDBOX).toBe("true");
    const off = await launchConfig({ sandbox: false });
    expect(off.env?.OURA_SANDBOX).toBe("false");
    // Empty, so the token chain falls through to OAuth instead of using junk.
    expect(off.env?.OURA_PAT).toBe("");
    expect(off.env?.OURA_CREDENTIALS).toBe("");
  });
});

// ── The built bundle ──────────────────────────────────────────────────────────

const bundle = (process.env.OURA_MCPB ?? "").trim();
const required = !!(process.env.OURA_MCPB_REQUIRED ?? "").trim();

describe("the built .mcpb", () => {
  if (!bundle) {
    it.skipIf(!required)("needs OURA_MCPB pointing at a built bundle", () => {
      throw new Error("OURA_MCPB_REQUIRED is set but OURA_MCPB is empty — build-mcpb.sh first");
    });
    return;
  }

  const dir = mkdtempSync(join(tmpdir(), "oura-mcpb-"));
  afterAll(() => rmSync(dir, { recursive: true, force: true }));
  for (const [path, data] of Object.entries(unzipSync(readFileSync(bundle)))) {
    if (path.endsWith("/")) continue;
    mkdirSync(dirname(join(dir, path)), { recursive: true });
    writeFileSync(join(dir, path), data);
  }

  it("carries the manifest from this checkout, byte for byte", () => {
    expect(readFileSync(join(dir, "manifest.json"), "utf8")).toBe(readFileSync(manifestPath, "utf8"));
    expect(validateManifest(join(dir, "manifest.json"))).toBe(true);
  });

  it("ships exactly the runtime packages the lockfile pins, transitive ones included", () => {
    // EVERY package, not just the two direct dependencies: drift in a
    // transitive one (a hoisting change, an `npm install` instead of `npm ci`)
    // ships code CI never tested just as surely.
    const lock = JSON.parse(readFileSync(join(TS, "package-lock.json"), "utf8"));
    const expected: Record<string, string> = {};
    const optional = new Set<string>();
    for (const [key, p] of Object.entries(lock.packages as Record<string, {
      version?: string; dev?: boolean; optional?: boolean; link?: boolean }>)) {
      if (!key.startsWith("node_modules/") || p.dev || p.link) continue;
      expected[key] = p.version!;
      if (p.optional) optional.add(key);
    }
    const shipped = installedPackages(join(dir, "server"));
    for (const key of optional) if (!(key in shipped)) delete expected[key];
    expect(shipped).toEqual(expected);
    for (const dev of ["vitest", "typescript", "@anthropic-ai/mcpb", "fflate"]) {
      expect(existsSync(join(dir, "server/node_modules", dev)), dev).toBe(false);
    }
  });

  it("ships the compiled sources and nothing left over in dist", () => {
    // A file in dist/ that no longer has a source — a module renamed or
    // deleted since the last local build — went into the bundle as dead code.
    const sources = new Set(readdirSync(join(TS, "src"))
      .filter((f) => f.endsWith(".ts")).map((f) => f.replace(/\.ts$/, "")));
    const strays = readdirSync(join(dir, "server/dist"))
      .filter((f) => !sources.has(f.replace(/(\.d)?\.ts\.map$|\.d\.ts$|\.js\.map$|\.js$/, "")));
    expect(strays).toEqual([]);
  });

  it("starts from the bundle the way the host starts it, and answers in sample mode", async () => {
    const cfg = await launchConfig({}, dir);
    // The host runs `node` from its own runtime; this one is the test's.
    const command = cfg.command === "node" ? process.execPath : cfg.command;
    const home = join(dir, ".home");
    mkdirSync(home);
    const env: Record<string, string> = {};
    for (const [k, v] of Object.entries(process.env)) {
      if (v !== undefined && !k.startsWith("OURA_")) env[k] = v;
    }
    // A HOME of its own: nothing on this machine can leak in as a credential.
    Object.assign(env, { HOME: home, XDG_CONFIG_HOME: join(home, ".config") }, cfg.env);

    const child = spawn(command, cfg.args ?? [], { env, stdio: ["pipe", "pipe", "pipe"] });
    const rpc = client(child);
    try {
      const init = await rpc.call("initialize", {
        protocolVersion: "2026-07-28", capabilities: {}, clientInfo: { name: "mcpb-test", version: "1" },
      });
      expect(init.result?.serverInfo, JSON.stringify(init)).toBeTruthy();
      rpc.notify("notifications/initialized");

      // The directory syncs tools from the manifest; the server must agree.
      const list = await rpc.call("tools/list", {});
      const names = (list.result.tools as { name: string }[]).map((t) => t.name).sort();
      expect(names).toEqual(manifest.tools.map((t: { name: string }) => t.name).sort());

      // A real call: sample data on by default must announce itself.
      const q = await rpc.call("tools/call", {
        name: "oura_query", arguments: { collection: "daily_sleep", day: "2026-01-15" },
      });
      expect(JSON.stringify(q)).toContain("SANDBOX MODE");
    } finally {
      child.kill();
    }
  }, 60_000);
});

/** `node_modules/...` path -> version, for every package installed under `root`. */
function installedPackages(root: string, rel = ""): Record<string, string> {
  const out: Record<string, string> = {};
  const nm = join(root, rel, "node_modules");
  if (!existsSync(nm)) return out;
  for (const entry of readdirSync(nm)) {
    if (entry.startsWith(".")) continue;
    const names = entry.startsWith("@")
      ? readdirSync(join(nm, entry)).map((n) => `${entry}/${n}`) : [entry];
    for (const name of names) {
      const key = join(rel, "node_modules", name).split(sep).join("/");
      const pkg = join(root, key, "package.json");
      if (!existsSync(pkg)) continue;
      out[key] = JSON.parse(readFileSync(pkg, "utf8")).version;
      Object.assign(out, installedPackages(root, key));
    }
  }
  return out;
}

/** Just enough JSON-RPC over stdio: one request, wait for its id. */
function client(child: ChildProcessWithoutNullStreams) {
  let buf = "";
  let stderr = "";
  let next = 0;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const waiting = new Map<number, (msg: any) => void>();
  child.stderr.on("data", (d) => { stderr += d; });
  child.stdout.on("data", (d) => {
    buf += d;
    let nl: number;
    while ((nl = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, nl);
      buf = buf.slice(nl + 1);
      if (!line.trim()) continue;
      const msg = JSON.parse(line); // anything but JSON-RPC on stdout fails here
      if (msg.id !== undefined) waiting.get(msg.id)?.(msg);
    }
  });
  return {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    call(method: string, params: unknown): Promise<any> {
      const id = ++next;
      return new Promise((resolve, reject) => {
        waiting.set(id, resolve);
        child.once("exit", (code) => reject(new Error(`server exited (${code}) before answering ${method}: ${stderr}`)));
        child.stdin.write(JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n");
      });
    },
    notify(method: string) {
      child.stdin.write(JSON.stringify({ jsonrpc: "2.0", method }) + "\n");
    },
  };
}
