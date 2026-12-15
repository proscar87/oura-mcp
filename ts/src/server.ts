/**
 * MCP server: six tools over Oura's 19 collections.
 *
 * SIX, NOT NINETEEN. A server with one tool per collection forces the model
 * to choose among 19 similar names before knowing what any of them contain. Here
 * the collection is a parameter and the catalog is consulted when needed.
 *
 * TWO ANALYSIS TOOLS, AND THE CONDITION THEY EXIST UNDER. An average computed in
 * here reaches the model as a number without its method: across nine years of
 * real data, three out of four changes between consecutive measurements fall
 * within the metric's own normal oscillation. `oura_compare` and `oura_relate`
 * answer that by returning the band the metric moves in on its own with the
 * number, and reading «within noise» by default. The method lives in `method.ts`, twin of
 * Python's `method.py`, where the reasoning is written down.
 */

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { z } from "zod";

import { OuraError, base, inSandbox, fetchAll, token, shiftDays,
         today as localDay, type Auth } from "./client.js";
import { SCOPE_OF, COLLECTIONS, WITH_DATE, shape, shapeName } from "./collections.js";

// READ FROM package.json, never typed here. This constant said 0.3.0 while
// every other declaration said 0.3.2, and it is the one the MCP handshake
// reports — so the bundle told each client a version that had not existed for
// two releases. Exactly the bug the audit fixed in Python ("the server lied
// about its version"), recurring in the half that ships inside the .mcpb,
// because the coherence test pinned the manifest and package.json and not this.
export const VERSION: string = (() => {
  try {
    const here = dirname(fileURLToPath(import.meta.url));
    return JSON.parse(readFileSync(join(here, "..", "package.json"), "utf8")).version;
  } catch {
    // Packed layouts move package.json around; an honest "unknown" beats a
    // confident wrong number in a bug report.
    return "unknown";
  }
})();

/**
 * ALL SIX ARE READ-ONLY, and that isn't a promise: there is no POST, PUT or
 * DELETE anywhere in the package. Declaring it stops the client asking for
 * confirmation on every call, and Claude's connectors directory requires it.
 *
 * `openWorldHint` is true because the data comes from an external service: the
 * same call twice can differ if the ring synced in between.
 */
const READ_ONLY = {
  readOnlyHint: true,
  destructiveHint: false,
  idempotentHint: true,
  openWorldHint: true,
} as const;

/**
 * WHAT A MODEL CANNOT GUESS. Verified by simulating the questions a user
 * actually asks and seeing what they were missing to answer without inventing.
 * These instructions travel in every session, so only what changes an answer
 * goes in.
 */
export const INSTRUCTIONS =
  "Raw data from the Oura ring, via its v2 API.\n\n" +
  // AHEAD OF THE FOUR, not among them. The other four are about whether the
  // data is complete; this one is about WHOSE it is, a different question and a
  // worse mistake. Sample data is on by default in the desktop bundle, and the
  // instructions named `empty`, `truncated` and `large_response` while never
  // mentioning `synthetic` — so the most consequential key in the default
  // configuration was the one a model was never told to look for.
  "BEFORE ANYTHING ELSE: if a response carries `synthetic`, the numbers in it " +
  "are Oura's sample data and NOT this person's. Say so plainly and never " +
  "report them as their own. Sample data is on by default so the server works " +
  "before anyone has an account.\n\n" +
  "FOUR THINGS THAT CHANGE THE ANSWER:\n\n" +
  "1. `n: 0` does NOT mean the person didn't sleep, didn't move or didn't " +
  "recover. It means Oura has no records in that range, and the most common " +
  "cause is that the ring hasn't synced yet — the current day is almost always " +
  "missing. When that happens the response carries `empty` with what is known. " +
  "Read it before concluding anything, and say there is no data, not that it " +
  "didn't happen.\n\n" +
  "2. If `truncated` appears, data is MISSING: `continue_from` is the last day " +
  "reached. It may be incomplete. Set `start` to `continue_from` and " +
  "replace that day's records with the new results. If " +
  "`pagination_cycle` " +
  "appears, Oura repeated itself and what you have may be incomplete. Neither " +
  "one gets ignored.\n\n" +
  "3. The range is inclusive on both ends, and `day` is the shorthand for a " +
  "single one. To join a workout with the heart rate during it: request " +
  "`workout`, take `start_datetime` and `end_datetime` from the one you care " +
  "about, and use them verbatim as `start` and `end` of `heartrate`.\n\n" +
  "4. Some collections are enormous: 30 days of `daily_activity` is 250,000 " +
  "characters, and 92% of it is a single field. If the response carries " +
  "`large_response`, ask again with `fields` limited to what you need.\n\n" +
  "It computes exactly two things, and only when asked: `oura_compare` " +
  "tests whether two periods differ by more than the metric's own noise, " +
  "and `oura_relate` whether two metrics' day-to-day changes move " +
  "together beyond chance. Each returns its band or interval with the " +
  "verdict. Report them together, read `within_noise` as «not evidence " +
  "of a change or a relation», never as «none», and never report a " +
  "correlation as a cause. Everything else is raw data; no other " +
  "average, delta or trend comes from here: asked whether a metric is " +
  "trending, run `oura_compare` on the two halves of the window.";

// The connected server, kept so the tool handlers can reach the client.
let live: McpServer | undefined;

export function enableElicitation(server: McpServer): void {
  live = server;
}

/**
 * The client's URL-elicitation channel, or undefined if it hasn't got one.
 *
 * RESOLVED AT CALL TIME, not at startup. `connect()` returns once the transport
 * is wired, and the client's capabilities aren't known until its `initialize`
 * arrives — so asking at startup always saw nothing and the flow silently never
 * ran. Asked here, at the moment credentials turn out to be missing, the answer
 * is real.
 */
function elicitationChannel() {
  const low = live?.server;
  // Only when the client says it can: asking one that cannot show a URL turns a
  // clear "no credentials" message into a protocol error.
  if (!low?.getClientCapabilities?.()?.elicitation) return undefined;
  return {
    elicit: (p: { mode: "url"; message: string; elicitationId: string; url: string }) =>
      low.elicitInput(p),
    done: async (id: string) => { await low.createElicitationCompletionNotifier(id)(); },
  };
}

/**
 * The ring, embedded, or nothing at all.
 *
 * EMBEDDED RATHER THAN LINKED, deliberately. An `https://…` icon makes every
 * client fetch it from GitHub on every session — a request that tells a third
 * party «somebody is using this right now», from a health server that promises
 * no telemetry. 16 KB down a local pipe, once, is the cheaper end of that trade.
 *
 * On the SERVER only, not on each tool: four copies of the same ring is three
 * copies of nothing.
 *
 * Returns undefined if the file isn't there — the packed bundle and the source
 * tree put it at different depths. An icon is decoration and must never be the
 * reason a server fails to start.
 */
function icons(): { src: string; mimeType: string; sizes: string[] }[] | undefined {
  for (const ruta of ["../icon.png", "../../icon.png"]) {
    try {
      const aqui = dirname(fileURLToPath(import.meta.url));
      const b64 = readFileSync(join(aqui, ruta)).toString("base64");
      return [{ src: `data:image/png;base64,${b64}`,
                mimeType: "image/png", sizes: ["512x512"] }];
    } catch { /* try the next layout */ }
  }
  return undefined;
}

/**
 * `auth` is how the remote Worker hands in each request's grant. Absent, the
 * server is what it always was: one person, this machine's credentials.
 */
export interface ServerOptions {
  auth?: Auth;
  /** The Worker has no package.json to read at runtime; it passes the number. */
  version?: string;
}

export function createServer(opts: ServerOptions = {}): McpServer {
  const { auth } = opts;
  const srv = new McpServer(
    { name: "oura", version: opts.version ?? VERSION, icons: icons() },
    { instructions: INSTRUCTIONS },
  );

  srv.registerTool("oura_collections", {
    title: "Oura collection catalog",
    description:
      "The 19 Oura collections, what each one carries and which parameters it " +
      "takes. Use it before `oura_query` if you are unsure of the exact name.",
    inputSchema: {},
    annotations: { title: "Oura collection catalog", ...READ_ONLY },
  }, async () => {
    const catalog = Object.fromEntries(
      Object.entries(COLLECTIONS).map(([n, c]) => [n, { shape: shapeName(c.shape), carries: c.carries }]),
    );
    return { content: [{ type: "text", text: JSON.stringify(catalog, null, 2) }] };
  });

  // THE SAME CATALOG AS A RESOURCE. The most likely mistake on this server is
  // inventing a collection name — the error for it exists and lists all
  // nineteen, which is an admission that it was expected. A resource puts the
  // list in front of the model BEFORE the mistake instead of after it, and
  // costs no round trip. Static: no network, no credentials, no health data.
  srv.registerResource("oura-collections", "oura://collections", {
    title: "Oura collection catalog",
    description: "The 19 collections, what each carries and which parameters " +
                 "it takes. Static: no network, no credentials, no health data.",
    mimeType: "application/json",
  }, async (uri) => {
    const catalog = Object.fromEntries(
      Object.entries(COLLECTIONS).map(([n, c]) => [n, { shape: shapeName(c.shape), carries: c.carries }]),
    );
    return { contents: [{ uri: uri.href, mimeType: "application/json",
                          text: JSON.stringify(catalog, null, 2) }] };
  });

  srv.registerTool("oura_query", {
    title: "Query an Oura collection",
    description:
      "Fetches a COMPLETE Oura collection over the requested range, following " +
      "pagination to the end: Oura returns `next_token` and whoever doesn't " +
      "chase it receives the first page with nothing saying so. One local day " +
      "of `heartrate` is 1,231 samples across 2 pages.\n\n" +
      "The range is INCLUSIVE on both ends. Oura does not behave that way — some " +
      "collections exclude the last day and others don't, and `workout` is " +
      "skewed to UTC — but that is corrected here.",
    inputSchema: {
      collection: z.string().describe("Exact name. See `oura_collections` if you are unsure."),
      day: z.string().optional().describe("Shorthand for a single day: equivalent to start=end=day."),
      start: z.string().optional().describe("YYYY-MM-DD, or ISO 8601 with time"),
      end: z.string().optional().describe("YYYY-MM-DD, or ISO 8601 with time"),
      fields: z.union([z.array(z.string()), z.string()]).optional().describe(
        "Only these fields. Oura trims on its side, so less comes " +
        "down: use it on long heartrate ranges. `day` and `id` " +
        "always come back."),
      latest: z.boolean().optional().describe(
        "Only the most recent record. heartrate and ring_battery_level only; " +
        "it needs no range."),
      format: z.enum(["json", "csv"]).optional().describe(
        "`json` (default) or `csv`. CSV for large volumes: " +
        "a month of heartrate is ~37,000 records and in JSON the " +
        "keys repeat 37,000 times."),
    },
    annotations: { title: "Query an Oura collection", ...READ_ONLY },
  }, async (args) => {
    const out = await query(args, auth);
    return { content: [{ type: "text", text: JSON.stringify(out, null, 2) }] };
  });

  srv.registerTool("oura_today", {
    title: "Last night and the days before it",
    description:
      "Last night's sleep and today's readiness, with the days before them. " +
      "ONE CALL INSTEAD OF FOUR: \"how did I sleep?\" needs today's two " +
      "records plus enough history to know whether they are unusual, which " +
      "was four round trips and four chances to stop early. IT COMPUTES " +
      "NOTHING — no average, no delta, no trend. The records come back raw " +
      "and the comparison happens where the method can be cited. `today` is " +
      "very often empty and that is not an error: the ring syncs when it " +
      "feels like it, and `missing` names whatever did not arrive so \"no " +
      "data yet\" is never read as \"nothing happened\".",
    inputSchema: {
      days: z.number().int().optional().describe(
        "How many days of context, ending yesterday. 1-30."),
    },
    annotations: { title: "Last night and the days before it", ...READ_ONLY },
  }, async (args) => {
    const out = await today(args?.days ?? 7, auth);
    return { content: [{ type: "text", text: JSON.stringify(out, null, 2) }] };
  });

  srv.registerTool("oura_compare", {
    title: "Compare two periods against the noise",
    description:
      "Is the difference between two periods larger than this metric's own " +
      "noise? THE ONE CALCULATION THIS SERVER MAKES, and it comes with its " +
      "method. «Your HRV is up 12%» is a number without one: daily metrics " +
      "swing on their own, and a good night tends to follow a good night, so a " +
      "textbook comparison calls noise a change about a third of the time. This " +
      "one measures how much the metric moves on its own from the person's " +
      "preceding 120 days, and answers `within_noise`, `outside_noise`, or " +
      "`cannot_tell` when it has too little to know. «within noise» is not " +
      "«no change»: with those days, a real change smaller than `noise_band` " +
      "is missed more often than seen. Asked whether a metric is trending, " +
      "compare the first half of the window with the second. Simulated on the " +
      "same noise, that catches a steady drift nearly as often as a dedicated " +
      "slope test. Today is left out — it is still accumulating. It says " +
      "whether the level differs, never why.",
    inputSchema: {
      metric: z.string().describe(
        "`collection.field`, e.g. `daily_readiness.score`, `sleep.average_hrv`, " +
        "`daily_activity.steps`, `daily_readiness.contributors.hrv_balance`. " +
        "Daily collections and `sleep` only."),
      a_start: z.string().describe("First period, YYYY-MM-DD"),
      a_end: z.string().describe("First period, YYYY-MM-DD, inclusive"),
      b_start: z.string().describe("Second period, YYYY-MM-DD"),
      b_end: z.string().describe("Second period, YYYY-MM-DD, inclusive"),
    },
    annotations: { title: "Compare two periods against the noise", ...READ_ONLY },
  }, async (args) => {
    const out = await compare(args, auth);
    return { content: [{ type: "text", text: JSON.stringify(out, null, 2) }] };
  });

  srv.registerTool("oura_relate", {
    title: "Do two metrics move together?",
    description:
      "Do the day-to-day changes of two metrics move together, beyond chance? " +
      "The second calculation this server makes, held to the same rule as " +
      "`oura_compare`: the method travels with the number. Two metrics that " +
      "both rise on weekends, or both drift over months, correlate without " +
      "touching each other, so each weekday's usual level is removed and only " +
      "day-to-day changes are compared, with the effective number of pairs " +
      "corrected for autocorrelation. It answers `outside_noise`, " +
      "`within_noise`, or `cannot_tell` — usually for anything under about " +
      "three months. It measures co-movement, not cause and not direction. " +
      "`first_pair` shows which day of x met which day of y, so a wrong `lag` " +
      "is visible.",
    inputSchema: {
      x: z.string().describe(
        "First metric, `collection.field`, e.g. " +
        "`daily_activity.high_activity_time`. Daily collections " +
        "and `sleep` only."),
      y: z.string().describe(
        "Second metric, `collection.field`, e.g. " +
        "`daily_readiness.score`."),
      start: z.string().describe("YYYY-MM-DD. About three months " +
                                 "or more is needed to answer."),
      end: z.string().describe("YYYY-MM-DD, inclusive"),
      lag: z.number().int().optional().describe(
        "Days from x to y, 0-7. Oura files a night's sleep and " +
        "the next morning's readiness under the day you woke up, " +
        "so activity on a day meets the sleep that followed it at " +
        "lag=1. ONE lag per question: trying several is several " +
        "tests."),
    },
    annotations: { title: "Do two metrics move together?", ...READ_ONLY },
  }, async (args) => {
    const out = await relate(args, auth);
    return { content: [{ type: "text", text: JSON.stringify(out, null, 2) }] };
  });

  srv.registerTool("oura_check", {
    title: "Self-check of the Oura connection",
    description:
      "Which credential are you using, which scopes do you have, and does Oura " +
      "respond? Returns neither the token nor any health value: it reports the " +
      "token's LENGTH, never the token, because diagnostic messages are the " +
      "ones most often copied into chats and issues.",
    inputSchema: {},
    annotations: { title: "Self-check of the Oura connection", ...READ_ONLY },
  }, async () => {
    return { content: [{ type: "text", text: JSON.stringify(await check(auth), null, 2) }] };
  });

  return srv;
}

interface QueryArgs {
  collection: string;
  day?: string;
  start?: string;
  end?: string;
  // A list or a comma-separated string: models send "day,score" far more often
  // than ["day","score"], and the validator error for that is a dump, not an
  // answer. `asFields` normalizes it and the response says it happened.
  fields?: string[] | string;
  latest?: boolean;
  format?: "json" | "csv";
}

export const NOTHING_COMPUTED =
  "raw records only: this call computed no average, no delta and no trend. " +
  "Compare them yourself so the method travels with the number.";

/** The tool names, in the order they are declared. Mirrors TOOLS_EXPUESTAS. */
export const TOOLS_EXPOSED = ["oura_collections", "oura_query", "oura_today",
                              "oura_compare", "oura_relate", "oura_check"] as const;

interface RelateArgs {
  x: string;
  y: string;
  start: string;
  end: string;
  lag?: number;
}

/** The twin of Python's `oura_relate`. The method itself is in `method.ts`. */
export async function relate(a: RelateArgs, auth?: Auth): Promise<Record<string, unknown>> {
  const M = await import("./method.js");
  for (const m of [a.x, a.y]) {
    const problem = M.checkMetric(m);
    if (problem) return { error: problem };
  }
  if (a.x === a.y) {
    return { error: "a metric correlates with itself perfectly; that says nothing" };
  }
  const lag = a.lag ?? 0;
  if (!Number.isInteger(lag) || lag < 0 || lag > M.MAX_LAG) {
    return { error: `\`lag\` must be a whole number of days from 0 to ${M.MAX_LAG}; ` +
                    `got ${lag}` };
  }
  let { start, end } = a;
  let hoy: string;
  try {
    shiftDays(start, 0);
    shiftDays(end, 0);
    hoy = localDay();
  } catch (e) {
    return { error: (e as Error).message };
  }
  if (start > end) return { error: "the range runs backwards: its start is after its end" };

  const excluded: Record<string, unknown> = {};
  const ayer = shiftDays(hoy, -1);
  if (end >= hoy) {
    excluded["today"] = "left out: today is still accumulating, and a " +
                        "partial day is not a day-to-day change";
    end = ayer;
  }
  if (start > end) {
    return { error: "the range has no closed day in it: it starts today or later" };
  }
  const yEnd = shiftDays(end, lag) < ayer ? shiftDays(end, lag) : ayer;

  const got: Record<string, [ReturnType<typeof M.series>, Record<string, unknown>]> = {};
  for (const [key, metric, until] of [["x", a.x, end], ["y", a.y, yEnd]] as const) {
    const i = metric.indexOf(".");
    const collection = metric.slice(0, i), field = metric.slice(i + 1);
    const top = field.split(".", 1)[0]!;
    const fields = collection === "sleep" ? [top, "type", "total_sleep_duration"] : [top];
    let r: Record<string, unknown>;
    try {
      r = await fetchAll(collection, { start, end: until, fields, auth });
    } catch (e) {
      if (e instanceof OuraError) return { error: e.message };
      throw e;
    }
    if ("truncated" in r || "pagination_cycle" in r) {
      return { error: "Oura's answer came back incomplete, and a " +
                      "correlation over part of the days is a correlation " +
                      "about other days. Try a shorter range." };
    }
    const s = M.series((r["data"] as Record<string, unknown>[]) ?? [], collection, field);
    if (s.non_numeric) {
      return { error: `\`${field}\` is not a number in \`${collection}\`; ` +
                      `only numeric fields can be related` };
    }
    got[key] = [s, r];
  }

  const out = M.relateSeries(got["x"]![0].values, got["y"]![0].values, lag);
  out["x"] = a.x;
  out["y"] = a.y;
  for (const key of ["x", "y"]) {
    const [s, r] = got[key]!;
    if (s.missing_values) excluded[`missing_values_${key}`] = s.missing_values;
    if (s.without_main_sleep) excluded[`days_without_main_sleep_${key}`] = s.without_main_sleep;
    for (const k of ["synthetic", "cached", "rate_limited"]) if (k in r) out[k] = r[k];
  }
  if (a.x.startsWith("sleep.") || a.y.startsWith("sleep.")) out["main_sleep_rule"] = M.MAIN_SLEEP_RULE;
  if (Object.keys(excluded).length) out["excluded"] = excluded;
  return out;
}

interface CompareArgs {
  metric: string;
  a_start: string;
  a_end: string;
  b_start: string;
  b_end: string;
}

/** The twin of Python's `oura_compare`. The method itself is in `method.ts`. */
export async function compare(a: CompareArgs, auth?: Auth): Promise<Record<string, unknown>> {
  const M = await import("./method.js");
  const problem = M.checkMetric(a.metric);
  if (problem) return { error: problem };
  const i = a.metric.indexOf(".");
  const collection = a.metric.slice(0, i), field = a.metric.slice(i + 1);
  let { a_start, a_end, b_start, b_end } = a;
  let hoy: string;
  try {
    for (const d of [a_start, a_end, b_start, b_end]) shiftDays(d, 0);
    hoy = localDay();
  } catch (e) {
    return { error: (e as Error).message };
  }
  if (a_start > a_end || b_start > b_end) {
    return { error: "a period runs backwards: its start is after its end" };
  }
  if (!(a_end < b_start || b_end < a_start)) {
    return { error: "the periods overlap; a day cannot be evidence for both" };
  }

  const excluded: Record<string, unknown> = {};
  const ayer = shiftDays(hoy, -1);
  if (a_end >= hoy || b_end >= hoy) {
    excluded["today"] = "left out: today is still accumulating, and a " +
                        "partial day would pull its period down";
    if (a_end > ayer) a_end = ayer;
    if (b_end > ayer) b_end = ayer;
  }
  if (a_start > a_end || b_start > b_end) {
    return { error: "a period has no closed day in it: it starts today or later" };
  }

  const first = a_start < b_start ? a_start : b_start;
  const hStart = shiftDays(first, -M.HISTORY_DAYS);
  const last = a_end > b_end ? a_end : b_end;
  const top = field.split(".", 1)[0]!;
  const fields = collection === "sleep" ? [top, "type", "total_sleep_duration"] : [top];
  let r: Record<string, unknown>;
  try {
    r = await fetchAll(collection, { start: hStart, end: last, fields, auth });
  } catch (e) {
    if (e instanceof OuraError) return { error: e.message };
    throw e;
  }
  if ("truncated" in r || "pagination_cycle" in r) {
    return { error: "Oura's answer came back incomplete, and a band computed " +
                    "on part of the days would be a band about other days. " +
                    "Try a shorter range." };
  }

  const s = M.series((r["data"] as Record<string, unknown>[]) ?? [], collection, field);
  if (s.non_numeric) {
    return { error: `\`${field}\` is not a number in \`${collection}\`; ` +
                    `only numeric fields can be compared` };
  }
  const vals = s.values;
  const history = vals.filter(([d]) => d < first);
  const pa = vals.filter(([d]) => a_start <= d && d <= a_end);
  const pb = vals.filter(([d]) => b_start <= d && d <= b_end);

  const out = M.compareSeries(pa, pb, history);
  out["metric"] = a.metric;
  Object.assign(out["period_a"] as object, { start: a_start, end: a_end });
  Object.assign(out["period_b"] as object, { start: b_start, end: b_end });
  if (s.missing_values) excluded["missing_values"] = s.missing_values;
  if (s.without_main_sleep) excluded["days_without_main_sleep"] = s.without_main_sleep;
  if (collection === "sleep") out["main_sleep_rule"] = M.MAIN_SLEEP_RULE;
  if (Object.keys(excluded).length) out["excluded"] = excluded;
  for (const k of ["synthetic", "cached", "rate_limited"]) if (k in r) out[k] = r[k];
  return out;
}

/**
 * Last night's sleep and today's readiness, with the days before them.
 *
 * ONE CALL INSTEAD OF FOUR, and that is the whole of it. IT COMPUTES NOTHING:
 * no average, no delta, no "your HRV is up 12%". The records come back raw and
 * the comparison happens where the method can be cited — across nine years of
 * real data, three out of four changes between consecutive measurements fall
 * inside the metric's own normal swing, so a percentage without that context
 * manufactures a signal rather than reporting one.
 */
export async function today(days = 7, auth?: Auth): Promise<Record<string, unknown>> {
  if (!Number.isInteger(days) || days < 1 || days > 30) {
    // Refused rather than clamped. Clamping answers a question nobody asked
    // and the answer looks identical to one to the question that was asked.
    return {
      error: `\`days\` must be between 1 and 30; got ${days}`,
      next_step: "ask again with a value in that range",
    };
  }
  // THE PACKAGE'S DAY, not this process's: in the Worker the clock is UTC and
  // `OURA_TIMEZONE` is what says which day it is for the person asking.
  let hoy: string;
  try {
    hoy = localDay();
  } catch (e) {
    return { error: (e as Error).message };
  }
  const desde = shiftDays(hoy, -days);

  const out: Record<string, unknown> = {
    today: hoy, days, computed: NOTHING_COMPUTED,
  };
  const missing: string[] = [];
  const LLEVAR = ["empty", "truncated", "pagination_cycle", "synthetic",
                  "cached", "rate_limited", "large_response"];

  for (const [nombre, clave] of [["daily_sleep", "sleep"],
                                 ["daily_readiness", "readiness"]] as const) {
    let r: Record<string, unknown>;
    try {
      r = await fetchAll(nombre, { start: desde, end: hoy, auth });
    } catch (e) {
      // ONE COLLECTION FAILING MUST NOT LOSE THE OTHER. A 403 on readiness is
      // no reason to withhold the sleep that arrived.
      out[clave] = { error: (e as Error).message };
      missing.push(clave);
      continue;
    }
    const registros = (r["data"] as unknown[]) ?? [];
    const bloque: Record<string, unknown> = { n: registros.length, records: registros };
    // Carried through rather than summarised: each of these changes how the
    // answer should be read, and a wrapper that drops them lies by omission.
    for (const k of LLEVAR) if (k in r) bloque[k] = r[k];
    out[clave] = bloque;
    if (registros.length === 0) missing.push(clave);
  }
  if (missing.length) {
    out["missing"] =
      `no records came back for: ${missing.join(", ")}. The most common cause ` +
      `is that the ring has not synced yet, and the current day is the one ` +
      `most often absent. This is NOT «it did not happen».`;
  }
  return out;
}

export async function query(a: QueryArgs, auth?: Auth): Promise<Record<string, unknown>> {
  if (!(a.collection in COLLECTIONS)) {
    return {
      error: `«${a.collection}» is not an Oura collection`,
      available: Object.keys(COLLECTIONS).sort(),
    };
  }
  let { start, end } = a;
  if (a.day) {
    // "A single day" is the most common query and the one that was broken.
    // Making the common path not require a range is half the fix.
    if (start || end) return { error: "use `day`, or `start` and `end`, but not both" };
    start = end = a.day;
  }
  const f = shape(a.collection);
  if (WITH_DATE.has(f) && !a.latest && !(start && end)) {
    return {
      error: `${a.collection} needs \`start\` and \`end\``,
      format: f === "dateRange" ? "YYYY-MM-DD" : "ISO 8601 with time",
    };
  }
  try {
    return await fetchAll(a.collection, {
      start, end, fields: a.fields, latest: a.latest, format: a.format, auth,
    });
  } catch (e) {
    // NO CREDENTIALS IS NOT AN ERROR THE USER SHOULD HAVE TO FIX BY HAND. If the
    // client can show a URL and this machine has app credentials, the OAuth flow
    // runs from inside the conversation: the client opens Oura's page, the
    // server listens for the callback it already knows how to listen for, and
    // the original request is retried. A `.mcpb` installed with a double click
    // must not end in a terminal.
    // Never in the Worker: this flow starts a listener on localhost, and the
    // remote grant already came through the connector's own OAuth.
    const channel = !auth && e instanceof OuraError && /no credentials/.test(e.message)
      ? elicitationChannel() : undefined;
    if (channel) {
      try {
        const { authorizeByElicitation } = await import("./authorize.js");
        await authorizeByElicitation(channel.elicit, channel.done);
        return await fetchAll(a.collection, {
          start, end, fields: a.fields, latest: a.latest, format: a.format,
        });
      } catch (e2) {
        if (e2 instanceof OuraError) return { error: e2.message };
        throw e2;
      }
    }
    // Returned as data, not thrown: an exception cuts the whole conversation
    // short over what is almost always a malformed date or an expired token.
    if (e instanceof OuraError) return { error: e.message };
    throw e;
  }
}

function authMode(): string {
  if (process.env.OURA_PAT_FILE) return "personal token (OURA_PAT_FILE)";
  if (process.env.OURA_PAT) return "personal token (OURA_PAT)";
  return "OAuth2";
}

/** Scopes and expiry, WITHOUT a single token.
 *
 * The scopes answer the question people ask most when something comes back
 * empty: "is there no data, or did I not grant permission?"
 */
async function oauthState(): Promise<Record<string, unknown>> {
  if (process.env.OURA_PAT_FILE || process.env.OURA_PAT) return {};
  try {
    const { SCOPES, load } = await import("./credentials.js");
    const cred = await load();
    if (!cred) return {};
    return {
      granted_scopes: [...cred.scopes],
      ungranted_scopes: SCOPES.filter((a) => !cred.scopes.includes(a)),
      access_expires_in_seconds: Math.round((cred.expiresAt - Date.now()) / 1000),
      refreshes_itself: cred.refreshToken !== null,
    };
  } catch (e) {
    return { credentials: `unreadable: ${(e as Error).message}` };
  }
}

/** The same answer as `oauthState`, from the grant instead of a local file. */
async function grantState(auth: Auth): Promise<Record<string, unknown>> {
  if (!auth.scopes) return {};
  const { SCOPES } = await import("./credentials.js");
  return {
    granted_scopes: [...auth.scopes],
    ungranted_scopes: SCOPES.filter((a) => !auth.scopes!.includes(a)),
  };
}

export async function check(auth?: Auth): Promise<Record<string, unknown>> {
  if (inSandbox()) {
    // In sandbox there is no token to check and it mustn't look like there is:
    // whoever reads this response has to know the data they will see is made up.
    const out: Record<string, unknown> = {
      mode: "sandbox",
      data: "synthetic, from Oura, not yours",
      base: base(),
    };
    try {
      // The pulse CANNOT be `personal_info`: it is the only one of the 19 the
      // sandbox does not serve, and asking for it would report an API as down
      // when it is up.
      const r = await fetchAll("daily_sleep", { start: "2026-01-01", end: "2026-01-03" });
      out["oura_responds"] = true;
      const data = r["data"] as Record<string, unknown>[];
      out["sample_fields"] = data.length ? Object.keys(data[0]!).sort() : [];
    } catch (e) {
      out["oura_responds"] = false;
      out["error"] = (e as Error).message;
    }
    out["unavailable_in_sandbox"] = ["personal_info"];
    out["next_step"] = "drop OURA_SANDBOX and set your own credential to see your data";
    return out;
  }

  let t;
  try {
    t = auth ? await auth.token() : await token();
  } catch (e) {
    return { token_present: false, next_step: (e as Error).message };
  }
  const out: Record<string, unknown> = {
    token_present: true,
    token_length: t.length,
    mode: auth ? "remote: OAuth2 through this connector" : authMode(),
    ...(auth ? await grantState(auth) : await oauthState()),
  };
  try {
    const r = await fetchAll("personal_info", { auth });
    out["oura_responds"] = true;
    // The field NAMES, not their values: confirms the API answers without
    // dumping anyone's profile into a log.
    const data = r["data"] as Record<string, unknown>[];
    out["profile_fields"] = data.length ? Object.keys(data[0]!).sort() : [];
  } catch (e) {
    out["oura_responds"] = false;
    out["error"] = (e as Error).message;
  }
  return out;
}

export { SCOPE_OF };
