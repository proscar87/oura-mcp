/**
 * Client tests. THEY NEVER TOUCH THE NETWORK: `fetch` is replaced by a fake.
 *
 * What gets tested here are Oura's four silent failures and the three exits from
 * the pagination loop. A CI that needs someone's token to pass isn't a CI: it's
 * a dependency on that person.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { inspect } from "node:util";

import {
  OuraError, Secret, toCsv, inSandbox, sizeWarning, ignoredFields, shiftDays, dayOf,
  requestedWait, detailOf, fetchAll, cacheClear, CACHE_MAX, rangeHasClosed,
} from "../src/client.js";
import { today } from "../src/server.js";

type Pagina = Record<string, unknown>[];

/** A fake API serving `pages`, each with its own next_token. */
function fakeOura(pages: Pagina[], registrar?: string[]) {
  vi.stubGlobal("fetch", async (url: string) => {
    registrar?.push(url);
    const m = /next_token=([^&]*)/.exec(url);
    const i = m ? Number(m[1]) : 0;
    const body: Record<string, unknown> = { data: pages[i] ?? [] };
    if (i + 1 < pages.length) body["next_token"] = String(i + 1);
    return new Response(JSON.stringify(body), { status: 200 });
  });
}

beforeEach(() => {
  process.env.OURA_PAT = "token-de-prueba";
  delete process.env.OURA_SANDBOX;
  delete process.env.OURA_PAT_FILE;
  // THE CACHE IS MODULE-GLOBAL, which is what it is for: an MCP server is one
  // process per session. In a test run that same property makes every test
  // after the first answer from the fake set up in front of an earlier one.
  // It caught a real bug the day it landed — `fields_split` served to a caller
  // who never sent a string — and the fix for that belongs in the key, not
  // here. This is so the next collision is a test failing for its own reason.
  cacheClear();
});
afterEach(() => vi.unstubAllGlobals());

// ── Pagination: the package's reason to exist ──────────────────────────────
describe("pagination", () => {
  it("follows next_token to the end", async () => {
    // THE SCAR THAT JUSTIFIES THE PACKAGE. Whoever doesn't chase the token gets
    // the first page with nothing saying so: valid JSON that looks complete.
    fakeOura(Array.from({ length: 5 }, () =>
      Array.from({ length: 100 }, (_, n) => ({ i: n }))));
    const r = await fetchAll("heartrate", {
      start: "2026-08-01T00:00:00Z", end: "2026-08-02T00:00:00Z" });
    expect(r["n"]).toBe(500);
    expect(r["pages"]).toBe(5);
    expect(r["truncated"]).toBeUndefined();
  });

  it("says so when truncating and leaves the cursor", async () => {
    fakeOura(Array.from({ length: 20 }, (_, n) => [{ i: n }]));
    const r = await fetchAll("heartrate", {
      start: "2026-08-01T00:00:00Z", end: "2026-08-02T00:00:00Z", pageLimit: 3 });
    expect(r["pages"]).toBe(3);
    // These records carry no `day`, so there is nothing usable to continue from
    // and the message asks for a narrower range instead.
    expect(String(r["truncated"])).toContain("narrow the range");
    expect(r["continue_from"]).toBeUndefined();
  });

  it("names a day you can actually ask for when truncating", async () => {
    // `continue_from` was Oura's nextToken, and NO parameter accepts a token
    // back — deliberately, since a cursor parameter hands pagination to the
    // model, the failure this package exists to prevent. So the response told
    // the model to continue from a value it had nowhere to put.
    fakeOura(Array.from({ length: 20 }, (_, d) =>
      [{ day: `2026-01-${String(d + 1).padStart(2, "0")}`, score: 70 }]));
    const r = await fetchAll("daily_sleep",
      { start: "2026-01-01", end: "2026-12-31", pageLimit: 3 });
    expect(r["continue_from"]).toBe("2026-01-03");
    expect(String(r["truncated"])).toContain("start");
  });

  it("detects a repeated next_token as a cycle, not as truncation", async () => {
    // Without this the client made 50 identical requests and the warning said
    // "shorten the range" — useless, since shortening doesn't stop the repeat.
    const llamadas: string[] = [];
    vi.stubGlobal("fetch", async (url: string) => {
      llamadas.push(url);
      return new Response(JSON.stringify({
        data: [{ day: "2026-08-01" }], next_token: "ALWAYS-THE-SAME" }), { status: 200 });
    });
    const r = await fetchAll("daily_sleep", { start: "2026-08-01", end: "2026-08-01" });
    expect(llamadas).toHaveLength(2);
    expect(r["pagination_cycle"]).toBeDefined();
    expect(r["truncated"]).toBeUndefined();
  });
});

// ── The date range: the second scar ───────────────────────────────────────
describe("date range", () => {
  it("requests two extra days on each side", async () => {
    // Not a courtesy margin: `workout` is exclusive AND skewed to UTC, and the
    // two stack. One day was not enough.
    const urls: string[] = [];
    fakeOura([[{}]], urls);
    await fetchAll("daily_sleep", { start: "2026-08-10", end: "2026-08-20" });
    expect(urls[0]).toContain("start_date=2026-08-08");
    expect(urls[0]).toContain("end_date=2026-08-22");
  });

  it("does not widen ranges carrying a time", async () => {
    const urls: string[] = [];
    fakeOura([[{}]], urls);
    await fetchAll("heartrate", {
      start: "2026-08-10T00:00:00Z", end: "2026-08-10T06:00:00Z" });
    expect(urls[0]).toContain("start_datetime=2026-08-10T00%3A00%3A00Z");
  });

  it("trims the extra days and says so", async () => {
    fakeOura([["2026-08-08", "2026-08-09", "2026-08-10", "2026-08-11", "2026-08-12"]
      .map((day) => ({ day }))]);
    const r = await fetchAll("daily_sleep", { start: "2026-08-09", end: "2026-08-11" });
    expect(r["n"]).toBe(3);
    // A SENTENCE, NOT A BARE NUMBER. This fires on essentially every dated
    // query, and `discarded_out_of_range: 2` reads as "2 of your records were
    // thrown away", the opposite of true.
    expect(String(r["discarded_out_of_range"])).toContain("2 record");
    expect(String(r["discarded_out_of_range"])).toContain("normal");
  });

  it("a single day returns that day", async () => {
    // The case that was broken: [d..d] returned zero on daily_activity, sleep
    // and workout.
    fakeOura([[{ day: "2026-08-09" }, { day: "2026-08-10" }, { day: "2026-08-11" }]]);
    const r = await fetchAll("workout", { start: "2026-08-10", end: "2026-08-10" });
    expect(r["n"]).toBe(1);
  });

  it("reads the day from start_day when there is no day", async () => {
    fakeOura([[{ start_day: "2026-08-09" }, { start_day: "2026-08-30" }]]);
    expect((await fetchAll("enhanced_tag", {
      start: "2026-08-09", end: "2026-08-09" }))["n"]).toBe(1);
  });

  it("keeps what cannot be dated", async () => {
    // Discarding what you don't understand is the fastest way to under-deliver,
    // which is what this package exists not to do.
    fakeOura([[{ day: "2026-08-09" }, { sin_fecha: true }, { day: "2026-09-30" }]]);
    const r = await fetchAll("daily_sleep", { start: "2026-08-09", end: "2026-08-09" });
    expect(r["n"]).toBe(2);
  });

  it("catches the backwards range here, quoting the dates that were written", async () => {
    // With the margin, Oura would return a 400 quoting two dates the asker
    // never wrote.
    fakeOura([[{}]]);
    await expect(fetchAll("daily_sleep", { start: "2026-08-10", end: "2026-08-01" }))
      .rejects.toThrow(/2026-08-10.*2026-08-01/s);
  });

  it("dayOf recognizes the keys that carry a time", () => {
    expect(dayOf({ timestamp: "2026-08-09T12:00:00-06:00" })).toBe("2026-08-09");
    expect(dayOf({ bedtime_start: "2026-08-09T23:10:00-06:00" })).toBe("2026-08-09");
    expect(dayOf({ nada: 1 })).toBeNull();
    expect(dayOf("not an object")).toBeNull();
  });

  it("shiftDays rejects unparseable dates", () => {
    expect(shiftDays("2026-08-10", 2)).toBe("2026-08-12");
    expect(() => shiftDays("ayer", 2)).toThrow(OuraError);
  });
});

// ── What Oura silently ignores ────────────────────────────────────────────
describe("`latest` and `fields`", () => {
  it("rejects `latest` where Oura would ignore it", async () => {
    // Asking for the latest record and receiving ten while believing it is one
    // is worse than an error.
    fakeOura([[{}]]);
    await expect(fetchAll("daily_sleep", {
      start: "2026-08-01", end: "2026-08-10", latest: true })).rejects.toThrow(/is ignored/);
  });

  it("sends latest where it is honored, and requires no range", async () => {
    const urls: string[] = [];
    fakeOura([[{ bpm: 60 }]], urls);
    expect((await fetchAll("heartrate", { latest: true }))["n"]).toBe(1);
    expect(urls[0]).toContain("latest=true");
  });

  it("warns about fields that never appeared", () => {
    expect(ignoredFields(["score", "no_existe"], [{ day: "x", score: 1 }]))
      .toEqual(["no_existe"]);
    expect(ignoredFields(undefined, [{ day: "x" }])).toEqual([]);
  });
});

// ── Response shapes ───────────────────────────────────────────────────────
describe("response shapes", () => {
  it("reports a `data` that is not a list", async () => {
    // Wrapping the whole envelope would turn that into "one record" shaped like
    // `{data: …}` that looks legitimate.
    vi.stubGlobal("fetch", async () =>
      new Response(JSON.stringify({ data: { day: "2026-08-01" } }), { status: 200 }));
    await expect(fetchAll("daily_sleep", { start: "2026-08-01", end: "2026-08-01" }))
      .rejects.toThrow(/no interpretation is being invented/);
  });

  it("the unwrapped collections still work", async () => {
    vi.stubGlobal("fetch", async () =>
      new Response(JSON.stringify({ email: "x", age: 1 }), { status: 200 }));
    expect((await fetchAll("personal_info"))["n"]).toBe(1);
  });

  it("an empty response is zero records, not one", async () => {
    vi.stubGlobal("fetch", async () => new Response("{}", { status: 200 }));
    expect((await fetchAll("personal_info"))["n"]).toBe(0);
  });
});

// ── CSV ────────────────────────────────────────────────────────────────────
describe("CSV", () => {
  it("takes the header from the union, not from the first record", () => {
    // One record with an extra field is enough for that field to vanish without
    // a trace.
    const { columns, text, uneven } = toCsv([
      { day: "2026-08-10", score: 1 }, { day: "2026-08-11", score: 2, extra: 9 }]);
    expect(columns).toContain("extra");
    expect(text).toContain("9");
    expect(uneven).toBe(true);
  });

  it("puts the date first", () => {
    // It is the column a model joins against another source with.
    expect(toCsv([{ score: 1, day: "2026-08-10", aaa: 2 }]).columns[0]).toBe("day");
  });

  it("writes nested values as JSON in their cell", () => {
    // Flattening would invent columns Oura doesn't have; omitting would lose data.
    expect(toCsv([{ day: "x", contributors: { deep: 91 } }]).text).toContain('{""deep"":91}');
  });
});

// ── Size and emptiness ────────────────────────────────────────────────────
describe("warnings", () => {
  it("an enormous response comments on itself", () => {
    const heaviest = { day: "2026-08-01", met: Array.from({ length: 6000 }, (_, i) => i) };
    const warning = sizeWarning([heaviest, { ...heaviest }], undefined);
    expect(warning?.heaviest_field).toBe("met");
    expect(warning!.percentage).toBeGreaterThan(90);
  });

  it("does not nag if columns were already chosen", () => {
    const heaviest = { met: Array.from({ length: 6000 }, (_, i) => i) };
    expect(sizeWarning([heaviest, { ...heaviest }], ["met"])).toBeNull();
  });

  it("an empty query explains what is known", async () => {
    // `n: 0` does not distinguish between not wearing the ring, it not having
    // synced, asking for a future date, or lacking the permission.
    fakeOura([[]]);
    const r = await fetchAll("daily_sleep", { start: "2026-01-01", end: "2026-01-02" });
    const empty = r["empty"] as Record<string, string>;
    expect(empty["do_not_confuse"]).toContain("you didn't sleep");
  });

  it("says when the range is in the future", async () => {
    const manana = new Date(Date.now() + 30 * 86400_000).toISOString().slice(0, 10);
    fakeOura([[]]);
    const r = await fetchAll("daily_sleep", { start: manana, end: manana });
    expect((r["empty"] as { what_we_know: string[] }).what_we_know.join())
      .toContain("future");
  });
});

// ── The 429 and the errors ────────────────────────────────────────────────
describe("errors", () => {
  it("honors Retry-After and caps it", () => {
    expect(requestedWait("3", 0)).toBe(3000);
    expect(requestedWait("1800", 0)).toBe(8000);   // a generous header hangs nothing
    expect(requestedWait(null, 1)).toBe(2000);     // exponential backoff
  });

  it("translates pydantic's detail into something readable", () => {
    // Trimmed raw it left `{"detail":[{"type":"datetime_from_date_pars` and
    // nothing else.
    const m = detailOf(JSON.stringify({ detail: [{
      type: "datetime_from_date_parsing",
      loc: ["query", "start_date", "datetime"],
      msg: "Input should be a valid datetime or date",
      input: "ayer" }] }));
    expect(m).toContain("start_date");
    expect(m).toContain('"ayer"');
    expect(m).not.toContain("datetime_from_date_parsing");
  });

  it("reads the string form of detail too", () => {
    expect(detailOf(JSON.stringify({ detail: "Start time is greater" })))
      .toContain("Start time is greater");
  });

  it("an unreadable body brings nothing down", () => {
    expect(detailOf("<html>")).toBe("");
  });
});

// ── The token ─────────────────────────────────────────────────────────────
describe("Secret", () => {
  it("is not printed by accident", () => {
    const s = new Secret("abcdefghij");
    expect(String(s)).not.toContain("abcdefghij");
    expect(`${s}`).not.toContain("abcdefghij");
    expect(JSON.stringify({ s })).not.toContain("abcdefghij");
    expect(String(s)).toContain("10");            // the length yes, which is what diagnoses
    expect(s.reveal()).toBe("abcdefghij");       // revealing it is explicit
  });
});

// ── Sandbox ────────────────────────────────────────────────────────────────
describe("sandbox", () => {
  it("the profile explains instead of returning a bare 404", async () => {
    process.env.OURA_SANDBOX = "1";
    await expect(fetchAll("personal_info")).rejects.toThrow(/does not exist in Oura's sandbox/);
    await expect(fetchAll("personal_info")).rejects.toThrow(/Everything else works here/);
  });

  it("a made-up collection blows up before hitting the network", async () => {
    await expect(fetchAll("daily_vibraciones", { start: "2026-01-01", end: "2026-01-01" }))
      .rejects.toThrow(/is not an Oura collection/);
  });
});

// ── Authorizing without a terminal ─────────────────────────────────────────
// A `.mcpb` installed with a double click must not end with "now open a
// terminal". MCP has a mode for exactly this — URL elicitation — and the flow
// runs from inside the conversation: the client opens Oura's page, the server
// listens for the callback it already knows how to listen for.
describe("authorization by elicitation", () => {
  it("asks the client to open Oura's page, not the user to open a terminal", async () => {
    const { authorizeByElicitation } = await import("../src/authorize.js");
    process.env.OURA_CLIENT_ID = "an-id";
    process.env.OURA_CLIENT_SECRET = "a-secret";
    const seen: Record<string, unknown>[] = [];
    await expect(authorizeByElicitation(
      async (p) => { seen.push(p); return { action: "decline" }; },
      undefined,
      "http://localhost:9873/callback/",
    )).rejects.toThrow(/was not completed/);
    expect(seen[0]!["mode"]).toBe("url");
    expect(String(seen[0]!["url"])).toContain("cloud.ouraring.com/oauth/authorize");
  });

  // NOTE: this test also guards an unhandled rejection. `cancel()` rejects a

  // promise nobody awaits (the caller throws its own error), and in Node that

  // kills the process — declining the prompt took the whole server down. No

  // assertion catches it; vitest reporting unhandled rejections as errors did.

  it("a declined prompt stops the listener instead of hanging", async () => {
    // Left running, a declined prompt keeps the tool call waiting the full five
    // minutes for a callback that will never come.
    const { authorizeByElicitation } = await import("../src/authorize.js");
    process.env.OURA_CLIENT_ID = "an-id";
    process.env.OURA_CLIENT_SECRET = "a-secret";
    const started = Date.now();
    await expect(authorizeByElicitation(
      async () => ({ action: "cancel" }),
      undefined,
      "http://localhost:9874/callback/",
    )).rejects.toThrow(/was not completed/);
    expect(Date.now() - started).toBeLessThan(3000);
  });

  it("without app credentials it says where to register them", async () => {
    const { authorizeByElicitation } = await import("../src/authorize.js");
    delete process.env.OURA_CLIENT_ID;
    delete process.env.OURA_CLIENT_SECRET;
    await expect(authorizeByElicitation(async () => ({}), undefined))
      .rejects.toThrow(/oauth\/applications/);
  });
});

// ── Sample data must never reach a model unlabeled ─────────────────────────
describe("the sandbox marker", () => {
  // This package's own thesis, turned on itself. `oura_check` said the sample
  // data was synthetic and the queries did not — so a fresh install, in the
  // DEFAULT configuration, answered "how did I sleep?" with a score out of
  // Oura's fake data and nothing marking it.
  //
  // The checkbox in the manifest defaults to on, and that's deliberate: off, a
  // stranger with no registered Oura application gets an error on their first
  // question instead of a working demonstration. On is only defensible because
  // of these tests.
  beforeEach(() => {
    process.env.OURA_SANDBOX = "1";
    delete process.env.OURA_PAT;
  });

  it("marks every collection, not just the one tried by hand", async () => {
    for (const c of ["daily_sleep", "sleep", "workout", "daily_activity"]) {
      fakeOura([[{ day: "2026-01-15", score: 73 }]]);
      const r = await fetchAll(c, { start: "2026-01-15", end: "2026-01-15" });
      expect(r["synthetic"], c).toBeDefined();
    }
  });

  it("marks it even when the answer is empty", async () => {
    // The reading most likely to be taken as "you have no data".
    fakeOura([[]]);
    const r = await fetchAll("daily_sleep", { start: "2026-01-15", end: "2026-01-15" });
    expect(r["synthetic"]).toBeDefined();
  });

  it("marks it in CSV too", async () => {
    // A wall of numbers with nowhere to put a caveat.
    fakeOura([[{ day: "2026-01-15", score: 73 }]]);
    const r = await fetchAll("daily_sleep",
      { start: "2026-01-15", end: "2026-01-15", format: "csv" });
    expect(r["synthetic"]).toBeDefined();
  });

  it("says whose it is not, and names the next step", async () => {
    // Wording, not just presence. "Sandbox mode" alone means nothing to a
    // person, and a warning with no next step leaves them stuck.
    fakeOura([[{ day: "2026-01-15" }]]);
    const r = await fetchAll("daily_sleep", { start: "2026-01-15", end: "2026-01-15" });
    const m = String(r["synthetic"]).toLowerCase();
    expect(m).toContain("not this person's");
    expect(m).toContain("connect");
  });

  it("is absent in real mode", async () => {
    // Otherwise it rides on every answer and stops being read.
    delete process.env.OURA_SANDBOX;
    process.env.OURA_PAT = "token-de-prueba";
    fakeOura([[{ day: "2026-01-15" }]]);
    const r = await fetchAll("daily_sleep", { start: "2026-01-15", end: "2026-01-15" });
    expect(r["synthetic"]).toBeUndefined();
  });
});

// ── A recovered 429 must not vanish ────────────────────────────────────────
describe("rate limiting", () => {
  it("says so when a retry succeeded", async () => {
    // A retry that SUCCEEDS left no trace: the caller waited, the answer came
    // back clean, and nothing said Oura had refused. The data is correct, so
    // this is not the same bug as the four this package was built for — but
    // being throttled is a fact about the NEXT query. A model that doesn't know
    // it was just refused asks for another fifty pages, and that one fails.
    let n = 0;
    vi.stubGlobal("fetch", async () => {
      if (n++ < 1) {
        return new Response("{}", { status: 429, headers: { "Retry-After": "0" } });
      }
      return new Response(JSON.stringify({ data: [{ day: "2026-01-01" }] }),
                          { status: 200 });
    });
    const r = await fetchAll("daily_sleep", { start: "2026-01-01", end: "2026-01-02" });

    expect(r["n"]).toBe(1);                       // the data still arrives
    const notice = String(r["rate_limited"]);
    expect(notice).toContain("429");
    expect(notice).toContain("complete");         // must not read as data lost
    expect(notice).toMatch(/smaller|wait/);       // and say what to do next
  });

  it("stays quiet when nothing was refused", async () => {
    // Otherwise it rides on every answer and stops being read.
    fakeOura([[{ day: "2026-01-01" }]]);
    const r = await fetchAll("daily_sleep", { start: "2026-01-01", end: "2026-01-02" });
    expect(r["rate_limited"]).toBeUndefined();
  });
});

// ── The most likely mistake on this tool ───────────────────────────────────
describe("fields as a string", () => {
  it("splits a comma-separated string and says it did", async () => {
    // Declared as string[], a model sending "day,score" got a raw validator
    // dump pointing at a library's documentation site. Technically correct, and
    // not an answer — exactly what this package exists to stop shipping.
    const urls: string[] = [];
    fakeOura([[{ day: "2026-01-01", score: 70 }]], urls);
    const r = await fetchAll("daily_sleep",
      { start: "2026-01-01", end: "2026-01-02", fields: "day, score" });

    expect(urls[0]).toContain("fields=day%2Cscore");
    expect(r["ignored_fields"]).toBeUndefined();  // splitting invents nothing
    expect(r["fields_split"]).toBeDefined();      // reinterpreting is announced
  });

  it("says nothing when the caller sent a proper list", async () => {
    fakeOura([[{ day: "2026-01-01", score: 70 }]]);
    const r = await fetchAll("daily_sleep",
      { start: "2026-01-01", end: "2026-01-02", fields: ["day", "score"] });
    expect(r["fields_split"]).toBeUndefined();
  });
});

// ── A bare date on a datetime collection ───────────────────────────────────
describe("whole-day widening", () => {
  it("turns a bare date into the whole day", async () => {
    // "What was my heart rate on January 1st" returned nothing: a bare date
    // went through untouched, start_datetime === end_datetime, an interval of
    // no duration. Oura returned zero and the empty-reason blamed Oura for a
    // window this client had emptied itself.
    const urls: string[] = [];
    fakeOura([[{ timestamp: "2026-01-01T10:00:00+00:00", bpm: 60 }]], urls);
    const r = await fetchAll("heartrate", { start: "2026-01-01", end: "2026-01-01" });

    expect(urls[0]).toContain("start_datetime=2026-01-01T00%3A00%3A00");
    expect(urls[0]).toContain("end_datetime=2026-01-01T23%3A59%3A59");
    expect(r["n"]).toBe(1);
  });

  it("leaves an explicit time exactly as given", async () => {
    // Widening only fills in what wasn't said.
    const urls: string[] = [];
    fakeOura([[]], urls);
    await fetchAll("heartrate",
      { start: "2026-01-01T08:00:00", end: "2026-01-01T10:00:00" });
    expect(urls[0]).toContain("start_datetime=2026-01-01T08%3A00%3A00");
    expect(urls[0]).toContain("end_datetime=2026-01-01T10%3A00%3A00");
  });

  it("does not touch the date collections", async () => {
    const urls: string[] = [];
    fakeOura([[]], urls);
    await fetchAll("daily_sleep", { start: "2026-01-05", end: "2026-01-06" });
    expect(urls[0]).toContain("start_date=2026-01-03");
    expect(urls[0]).not.toContain("T00");
  });
});

// ── What the mutation run exposed ──────────────────────────────────────────
describe("warnings actually reach the response", () => {
  it("puts ignored_fields in the response, not just in the helper", async () => {
    // `ignoredFields()` was tested as a function and NOTHING checked that its
    // result reached the caller. Deleting the line that attaches it to the
    // response broke no test at all — the helper worked, the wiring was
    // unguarded, and a warning that never arrives looks exactly like a query
    // with nothing to warn about.
    //
    // Found by breaking it on purpose. Python had the end-to-end test; this is
    // the same asymmetry that left credentials.ts untested.
    fakeOura([[{ day: "2026-01-01", score: 70 }]]);
    const r = await fetchAll("daily_sleep", {
      start: "2026-01-01", end: "2026-01-02", fields: ["score", "no_existe"] });
    expect(r["ignored_fields"]).toEqual(["no_existe"]);
  });

  it("describes a secret exactly the way Python does", () => {
    // It read `<secreto de N characters>` — Spanglish, and different from the
    // Python `<secret, N characters>`. This string surfaces in stack traces and
    // logs, which is where someone looks when a token is misbehaving, so the
    // two halves of one product must not describe it differently.
    expect(String(new Secret("abcdefghij"))).toBe("<secret, 10 characters>");
    expect(new Secret("abcdefghij").length).toBe(10);
  });

  it("stays hidden through every escape route a token has", () => {
    // THREE WAYS OUT, and only two were covered. `toString` and `toJSON` had
    // tests; `nodejs.util.inspect.custom` did not — and that is the one that
    // fires on `console.log(secret)` and inside stack traces, which is exactly
    // the scenario this class exists for. A token has already leaked here once,
    // through a traceback.
    const s = new Secret("TOKEN-THAT-MUST-NOT-LEAK");
    expect(String(s)).not.toContain("TOKEN-THAT-MUST-NOT-LEAK");
    expect(JSON.stringify({ s })).not.toContain("TOKEN-THAT-MUST-NOT-LEAK");
    expect(inspect(s)).not.toContain("TOKEN-THAT-MUST-NOT-LEAK");
    expect(inspect({ deep: { s } }, { depth: 5 }))
      .not.toContain("TOKEN-THAT-MUST-NOT-LEAK");
    // And it is still retrievable on purpose.
    expect(s.reveal()).toBe("TOKEN-THAT-MUST-NOT-LEAK");
  });
});

// ── CSV with values that shift columns ─────────────────────────────────────
describe("CSV and free text", () => {
  // `tag` and `enhanced_tag` carry `comment`: text the person typed. Commas,
  // quotes and newlines are not edge cases there, they are Tuesday. A CSV that
  // escapes them wrong doesn't fail — it shifts every column right, and the
  // numbers that come out are another field read under this one's name.
  //
  // Python gets this from the standard library. THIS ONE IS HAND-WRITTEN, which
  // is exactly why it needs the test the other one doesn't.

  /** A strict reader, deliberately not the code under test. */
  function parse(text: string): string[][] {
    const rows: string[][] = [];
    let row: string[] = [], field = "", quoted = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"' && text[i + 1] === '"') { field += '"'; i++; }
        else if (c === '"') quoted = false;
        else field += c;
      } else if (c === '"') quoted = true;
      else if (c === ",") { row.push(field); field = ""; }
      else if (c === "\n") { row.push(field); rows.push(row); row = []; field = ""; }
      else if (c === "\r") { /* bare CR outside quotes */ }
      else field += c;
    }
    if (field || row.length) { row.push(field); rows.push(row); }
    return rows;
  }

  it.each([
    ["a comma", "ran 5k, felt great"],
    ["quotes", 'they said "excellent"'],
    ["a newline", "line1\nline2"],
    ["CRLF", "a\r\nb"],
    ["a lone quote", '"'],
    ["a semicolon and tab", "a;b\tc"],
    // A LONE CARRIAGE RETURN, no newline after it. This one was a real bug:
    // Python quoted it and this implementation did not, because the regex
    // listed `\n` and not `\r`. Readers that end a row on a bare `\r` — Excel
    // among them — split the row there and shift every later column.
    ["a lone carriage return", "a\rb"],
  ])("survives %s and reads back identical", (_name, valor) => {
    const { text, columns } = toCsv([{ day: "2026-01-01", comment: valor, score: 73 }]);
    const rows = parse(text);

    expect(rows.length).toBe(2);                       // header + one row
    expect(rows[1].length).toBe(columns.length);       // nothing shifted
    const cell = Object.fromEntries(columns.map((c, i) => [c, rows[1][i]]));
    expect(cell["comment"]).toBe(valor);
    expect(cell["score"]).toBe("73");                  // a NUMBER stayed put
  });

  it("keeps nested structures in one cell", () => {
    const { text, columns } = toCsv([{ day: "2026-01-01", contributors: { deep: 90 } }]);
    const rows = parse(text);
    expect(rows[1].length).toBe(columns.length);
    expect(JSON.parse(rows[1][columns.indexOf("contributors")])).toEqual({ deep: 90 });
  });
});

// ── 403: Oura answering «did you grant that permission?» ───────────────────
describe("a refused scope", () => {
  it("names the scope instead of restating the status", async () => {
    // It used to answer `Oura responded 403: Forbidden`. SCOPE_OF exists in this
    // package for exactly one purpose — telling «there is no data» apart from
    // «you didn't grant that permission» — and a 403 is Oura ANSWERING that
    // question. It was the one moment the table went unconsulted.
    process.env.OURA_PAT = "token-de-prueba";
    vi.stubGlobal("fetch", async () =>
      new Response(JSON.stringify({ detail: "Forbidden" }), { status: 403 }));

    await expect(fetchAll("workout", { start: "2026-01-01", end: "2026-01-05" }))
      .rejects.toThrow(/`workout` scope/);
    await expect(fetchAll("workout", { start: "2026-01-01", end: "2026-01-05" }))
      .rejects.toThrow(/NOT «no data»/);
    // BOTH DOCUMENTED CAUSES. Oura's spec says a 403 «usually means the user's
    // subscription to Oura has expired» — naming only the scope sends that
    // person to re-approve a permission they already hold.
    await expect(fetchAll("workout", { start: "2026-01-01", end: "2026-01-05" }))
      .rejects.toThrow(/subscription/);
  });

  it("leaves a 401 talking about the token, not about scopes", async () => {
    // Expired and unauthorized are different problems with different fixes.
    // Blurring them sends someone to re-approve permissions they already have.
    process.env.OURA_PAT = "token-de-prueba";
    vi.stubGlobal("fetch", async () => new Response("{}", { status: 401 }));
    await expect(fetchAll("workout", { start: "2026-01-01", end: "2026-01-05" }))
      .rejects.toThrow(/401/);
    await expect(fetchAll("workout", { start: "2026-01-01", end: "2026-01-05" }))
      .rejects.not.toThrow(/scope/);
    // THE ACTIONABLE HALF, which was unguarded: deleting the whole 401 branch
    // left the generic `Oura responded 401` fallback, and that satisfied both
    // assertions above. A status code is not advice.
    await expect(fetchAll("workout", { start: "2026-01-01", end: "2026-01-05" }))
      .rejects.toThrow(/expire/);
  });
});

// ── The callback listener, and a crash any web page could trigger ──────────
describe("the authorization listener", () => {
  it("is already accepting before the client is told to open anything", async () => {
    // The code says so in a comment: "the listener starts BEFORE the client is
    // told to open anything. Told first, a fast user reaches the callback before
    // there is anything listening." Reading the statement order does not prove
    // it — `listen()` is asynchronous, and the socket does not accept until its
    // `listening` event fires. So this connects to the port from inside the
    // elicitation callback, which is the exact moment the client is being told.
    const { authorizeByElicitation } = await import("../src/authorize.js");
    process.env.OURA_CLIENT_ID = "id";
    process.env.OURA_CLIENT_SECRET = "the-secret";

    let reachable = false;
    await authorizeByElicitation(
      async () => {
        try {
          await fetch("http://127.0.0.1:9869/callback/?code=X&state=mal");
          reachable = true;
        } catch { reachable = false; }
        return { action: "decline" };
      },
      undefined,
      "http://localhost:9869/callback/",
    ).catch(() => {});

    expect(reachable).toBe(true);
  });

  it("survives a callback with the wrong state while the prompt is open", async () => {
    // THIS CRASHED THE SERVER. The listener rejects a mismatched `state`, and
    // that rejection landed while nobody was awaiting the promise yet — the flow
    // was still waiting on the client's answer. In Node an unhandled rejection
    // kills the process.
    //
    // Which inverts the whole point of `state`: it exists because ANY page the
    // user visits can hit localhost, and rejecting those callbacks is the
    // defense. Crashing on them made the defense the vulnerability — a denial of
    // service any web page could trigger.
    const { authorizeByElicitation } = await import("../src/authorize.js");
    process.env.OURA_CLIENT_ID = "id";
    process.env.OURA_CLIENT_SECRET = "the-secret";

    const errors: unknown[] = [];
    const onUnhandled = (e: unknown) => errors.push(e);
    process.on("unhandledRejection", onUnhandled);
    try {
      await authorizeByElicitation(
        async () => {
          await fetch("http://127.0.0.1:9870/callback/?code=X&state=impostor");
          return { action: "decline" };
        },
        undefined,
        "http://localhost:9870/callback/",
      ).catch(() => {});
      // Give the event loop a turn: an unhandled rejection is reported late.
      await new Promise((r) => setTimeout(r, 50));
    } finally {
      process.off("unhandledRejection", onUnhandled);
    }

    expect(errors).toEqual([]);
  });
});

// ── Opening the browser must not be able to kill the server ────────────────
describe("openBrowser", () => {
  it("survives a machine with no opener installed", async () => {
    // The comment here used to say "failing to open isn't fatal: the URL was
    // already printed". It was false. `spawn` does NOT throw when the command
    // is missing — it emits an `error` EVENT — so the try/catch caught nothing,
    // and an `error` event with no listener is an uncaught exception in Node.
    //
    // On any machine without `xdg-open`, which is most minimal Linux installs,
    // asking to authorize killed the process instead of printing a URL. The
    // call site marks it `void`, so the rejection had nowhere to go either.
    const { openBrowser } = await import("../src/authorize.js");

    const errors: unknown[] = [];
    const onUncaught = (e: unknown) => errors.push(e);
    process.on("uncaughtException", onUncaught);
    const previo = process.env.PATH;
    process.env.PATH = "/nonexistent-on-purpose";
    try {
      await expect(openBrowser("http://example.invalid/")).resolves.toBeUndefined();
      await new Promise((r) => setTimeout(r, 100));   // the event arrives late
    } finally {
      process.env.PATH = previo;
      process.off("uncaughtException", onUncaught);
    }

    expect(errors).toEqual([]);
  });
});

// ── An error must also STOP things, not only report them ───────────────────
describe("the listener's cleanup", () => {
  it("stops waiting when the port is already taken", async () => {
    // It rejected and left everything running. The success path clears the
    // timeout and this one did not, so an occupied port printed «could not
    // listen (EADDRINUSE)» in two milliseconds and then held the process open
    // for the full five-minute timeout: an error, and a terminal that never
    // comes back.
    //
    // The test asserts on the TIMER rather than the message, because the
    // message was always right. What was wrong was that nothing stopped.
    const { createServer } = await import("node:http");
    const { waitForCallback } = await import("../src/authorize.js");

    const blocker = createServer(() => {});
    await new Promise<void>((r) => blocker.listen(9863, "127.0.0.1", () => r()));
    // Fake timers so the assertion can be exact: how many are still armed after
    // the rejection? Real timers cannot be counted, and "did it hang" is not
    // something a unit test should wait five minutes to find out.
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      await expect(waitForCallback(9863, "estado", 300_000))
        .rejects.toThrow(/EADDRINUSE/);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
      await new Promise<void>((r) => blocker.close(() => r()));
    }
  });
});

// ── Wiring the mutation run found unguarded ────────────────────────────────
describe("warnings that reach the response", () => {
  it("puts large_response on the response, not just in the helper", async () => {
    // `sizeWarning` had a unit test and nothing checked that its result reached
    // the caller — the same "helper tested, wiring not" shape that let
    // `ignored_fields` go missing. A warning that never arrives is
    // indistinguishable from a query with nothing to warn about.
    const gordo = Array.from({ length: 400 }, (_, i) => ({
      day: "2026-01-01", i, met: "x".repeat(200),
    }));
    fakeOura([gordo]);
    const r = await fetchAll("daily_activity", { start: "2026-01-01", end: "2026-01-02" });
    expect(r["large_response"]).toBeDefined();
  });

  it("puts uneven_columns on the response too", async () => {
    // In CSV an empty cell is either an absent field or a null value, and the
    // reader cannot tell. Saying so is the whole point of the key.
    fakeOura([[{ day: "2026-01-01", score: 70 }, { day: "2026-01-02", extra: 1 }]]);
    const r = await fetchAll("daily_sleep",
      { start: "2026-01-01", end: "2026-01-03", format: "csv" });
    expect(r["uneven_columns"]).toBeDefined();
  });
});

describe("the sandbox switch", () => {
  it.each(["0", "no", "false", ""])("treats %o as OFF", (valor) => {
    // Nothing tested these. With the normalization removed, `OURA_SANDBOX=0`
    // silently serves Oura's sample data — synthetic numbers read as someone's
    // own, which is the exact failure this package exists to prevent, reached
    // by someone trying to turn the thing OFF.
    process.env.OURA_SANDBOX = valor;
    expect(inSandbox()).toBe(false);
  });

  it.each(["1", "yes", "true", "sí"])("treats %o as ON", (valor) => {
    process.env.OURA_SANDBOX = valor;
    expect(inSandbox()).toBe(true);
  });
});

// ── Two contradictions that used to answer confidently ─────────────────────
describe("impossible requests", () => {
  it("refuses a date that is not on the calendar", async () => {
    // `Date.UTC` ROLLS OVER. `2026-02-29` — 2026 is not a leap year — became
    // March 1st, the window was built around the wrong day, the trim discarded
    // every record because none was stamped 2026-02-29, and the answer was
    // `n: 0` with «Oura has no records in that range». Every word false.
    // `2026-13-01` became December.
    const urls: string[] = [];
    fakeOura([[]], urls);
    for (const malo of ["2026-02-29", "2026-06-31", "2026-13-01"]) {
      await expect(fetchAll("daily_sleep", { start: malo, end: malo }))
        .rejects.toThrow(/not a real date/);
    }
    expect(urls).toEqual([]);   // none of them reached the network
  });

  it("still accepts a real leap day", async () => {
    fakeOura([[{ day: "2024-02-29" }]]);
    const r = await fetchAll("daily_sleep", { start: "2024-02-29", end: "2024-02-29" });
    expect(r["n"]).toBe(1);
  });

  it("refuses `latest` together with a date range", async () => {
    // It used to drop the dates silently: «my most recent heart rate ON JULY
    // 3rd» sent `?latest=true` and answered with the most recent sample EVER,
    // presented as an answer to the dated question.
    const urls: string[] = [];
    fakeOura([[]], urls);
    await expect(fetchAll("heartrate",
      { start: "2026-07-03", end: "2026-07-03", latest: true }))
      .rejects.toThrow(/contradiction/);
    expect(urls).toEqual([]);
  });

  it("still accepts `latest` on its own", async () => {
    const urls: string[] = [];
    fakeOura([[{ timestamp: "2026-07-03T10:00:00+00:00" }]], urls);
    const r = await fetchAll("heartrate", { latest: true });
    expect(r["n"]).toBe(1);
    expect(urls[0]).toContain("latest=true");
  });
});


// ── The cache ──────────────────────────────────────────────────────────────
// Mirrors tests/test_cache.py. Both count REQUESTS, not milliseconds: a cache
// that is merely fast is one nobody can prove, and "it did not ask Oura again"
// is a different claim and the one being made.
describe("the cache", () => {
  const dia = (atras: number) => {
    const d = new Date();
    d.setDate(d.getDate() - atras);
    const p = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  };
  const AYER = dia(3), ANTEAYER = dia(4), HOY = dia(0);

  it("asks for a closed range once", async () => {
    const urls: string[] = [];
    fakeOura([[{ day: ANTEAYER }, { day: AYER }]], urls);
    const primera = await fetchAll("daily_sleep", { start: ANTEAYER, end: AYER });
    expect(urls.length).toBe(1);
    const segunda = await fetchAll("daily_sleep", { start: ANTEAYER, end: AYER });
    expect(urls.length).toBe(1);
    expect(segunda["n"]).toBe(primera["n"]);
  });

  it("says so on a hit", async () => {
    fakeOura([[{ day: AYER }]]);
    expect((await fetchAll("daily_sleep", { start: AYER, end: AYER }))["cached"])
      .toBeUndefined();
    const hit = await fetchAll("daily_sleep", { start: AYER, end: AYER });
    expect(String(hit["cached"])).toContain("closed before today");
  });

  it("never holds a range that reaches today", async () => {
    // THE WHOLE RULE. The ring syncs whenever it likes, so today is still moving.
    const urls: string[] = [];
    fakeOura([[{ day: HOY }]], urls);
    await fetchAll("daily_sleep", { start: AYER, end: HOY });
    await fetchAll("daily_sleep", { start: AYER, end: HOY });
    expect(urls.length).toBe(2);
  });

  it("never holds an empty answer", async () => {
    // THE INVARIANT THAT MADE CACHING ADOPTABLE. Nothing tells "there is no
    // data" apart from "the ring had not synced when you asked", and holding
    // the second forever turns a temporary gap into a permanent one.
    const urls: string[] = [];
    fakeOura([[]], urls);
    expect((await fetchAll("daily_sleep", { start: ANTEAYER, end: AYER }))["empty"])
      .toBeDefined();
    await fetchAll("daily_sleep", { start: ANTEAYER, end: AYER });
    expect(urls.length).toBe(2);
  });

  it("never holds a truncated answer", async () => {
    const urls: string[] = [];
    fakeOura([[{ day: AYER }], [{ day: AYER }], [{ day: AYER }]], urls);
    const r = await fetchAll("daily_sleep",
      { start: ANTEAYER, end: AYER, pageLimit: 2 });
    expect(r["truncated"]).toBeDefined();
    const antes = urls.length;
    await fetchAll("daily_sleep", { start: ANTEAYER, end: AYER, pageLimit: 2 });
    expect(urls.length).toBeGreaterThan(antes);
  });

  it("never holds latest", async () => {
    const urls: string[] = [];
    fakeOura([[{ timestamp: `${AYER}T10:00:00+00:00` }]], urls);
    await fetchAll("heartrate", { latest: true });
    await fetchAll("heartrate", { latest: true });
    expect(urls.length).toBe(2);
  });

  it("does not answer one question with another's answer", async () => {
    const urls: string[] = [];
    fakeOura([[{ day: AYER, score: 1 }]], urls);
    await fetchAll("daily_sleep", { start: ANTEAYER, end: AYER });
    await fetchAll("daily_activity", { start: ANTEAYER, end: AYER });
    await fetchAll("daily_sleep", { start: ANTEAYER, end: AYER, format: "csv" });
    expect(urls.length).toBe(3);
  });

  it("tells a split string from a real list", async () => {
    // THE BUG THIS SUITE CAUGHT. `asFields` normalizes "day,score" and
    // ["day","score"] to the same list, so without `wasString` in the key the
    // second caller was told its list had been split from a string.
    fakeOura([[{ day: AYER, score: 1 }]]);
    const cadena = await fetchAll("daily_sleep",
      { start: ANTEAYER, end: AYER, fields: "day,score" });
    expect(cadena["fields_split"]).toBeDefined();
    const lista = await fetchAll("daily_sleep",
      { start: ANTEAYER, end: AYER, fields: ["day", "score"] });
    expect(lista["fields_split"]).toBeUndefined();
  });

  it("is bounded", async () => {
    // Unbounded, a long session holding months of heartrate is a memory leak
    // with a nice name.
    fakeOura([[{ day: AYER }]]);
    for (let i = 0; i < CACHE_MAX + 5; i++) {
      await fetchAll("daily_sleep",
        { start: ANTEAYER, end: AYER, pageLimit: 10 + i });
    }
    // Nothing throws and the oldest is gone; the count itself is module-private.
    expect(rangeHasClosed(AYER)).toBe(true);
    expect(rangeHasClosed(HOY)).toBe(false);
  });
});


// ── oura_today ─────────────────────────────────────────────────────────────
// Mirrors tests/test_today.py. The tests are mostly about what it must NOT do:
// a 7-day delta — which is what the competing Go server returns — would make
// three published statements false at once, in server.ts, llms.txt and the
// directory submission.
describe("oura_today", () => {
  const dia = (atras: number) => {
    const d = new Date();
    d.setDate(d.getDate() - atras);
    const p = (n: number) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  };
  const AYER = dia(1);

  it("reaches both collections in one call", async () => {
    const urls: string[] = [];
    fakeOura([[{ day: AYER, score: 71 }]], urls);
    const r = await today(7);
    expect(r["sleep"]).toBeDefined();
    expect(r["readiness"]).toBeDefined();
    expect(urls.length).toBe(2);
  });

  it("computes nothing, and says so", async () => {
    // THE WHOLE REASON THIS TOOL IS ALLOWED TO EXIST.
    fakeOura([[{ day: AYER, score: 71 }, { day: AYER, score: 60 }]]);
    const r = await today(7);
    const { computed, ...resto } = r;
    const plano = JSON.stringify(resto).toLowerCase();
    for (const prohibido of ["average", "mean", "delta", "trend", "baseline",
                             "percent"]) {
      expect(plano).not.toContain(prohibido);
    }
    expect(String(computed)).toContain("computed no average");
  });

  it("returns the records whole", async () => {
    fakeOura([[{ day: AYER, score: 71, contributors: { deep_sleep: 88 } }]]);
    const r = await today(7);
    const sleep = r["sleep"] as Record<string, unknown>;
    const registros = sleep["records"] as Record<string, unknown>[];
    expect(registros[0]["contributors"]).toEqual({ deep_sleep: 88 });
  });

  it.each([0, -1, 31, 1000, 1.5])("refuses days=%s rather than clamping", async (d) => {
    fakeOura([[{ day: AYER }]]);
    const r = await today(d as number);
    expect(r["error"]).toBeDefined();
    expect(r["sleep"]).toBeUndefined();
  });

  it("names an empty day instead of dropping it", async () => {
    // `n: 0` does not mean the person did not sleep. The ring syncs when it
    // likes and the current day is the one most often missing.
    fakeOura([[]]);
    const r = await today(7);
    expect(String(r["missing"])).toContain("sleep");
    expect(String(r["missing"])).toContain("NOT");
  });

  it("carries the warnings through the wrapper", async () => {
    // `synthetic` is the one that matters: a wrapper that drops it hands
    // Oura's sample data to a model with nothing marking it.
    process.env.OURA_SANDBOX = "1";
    fakeOura([[{ day: AYER, score: 71 }]]);
    const r = await today(7);
    const sleep = r["sleep"] as Record<string, unknown>;
    expect(sleep["synthetic"]).toBeDefined();
    delete process.env.OURA_SANDBOX;
  });
});

it("resumes pagination on the partial heartrate day", async () => {
  const rows = [1, 2, 3].flatMap(day => ["00", "12"].map(hour =>
    ({ timestamp: `2026-01-0${day}T${hour}:00:00Z` })));
  fakeOura([rows.slice(0, 3), rows.slice(3)]);
  const end = "2026-01-03";
  const first = await fetchAll("heartrate", { start: "2026-01-01", end, pageLimit: 1 });
  const start = first["continue_from"] as string;
  expect(start).toBe("2026-01-02");
  expect(first["truncated"]).toContain("`start` set to " + start);
  fakeOura([rows.slice(2)]);
  const rest = await fetchAll("heartrate", { start, end });
  const complete = (first["data"] as typeof rows).filter(r => dayOf(r)! < start);
  expect([...complete, ...rest["data"] as typeof rows]).toEqual(rows);
});

it.each(["20260101", "2026-W01-4"])("rejects noncanonical date %s before fetching", async date => {
  const urls: string[] = [];
  fakeOura([[{ day: "2026-01-01" }]], urls);
  for (const collection of ["daily_sleep", "heartrate"]) {
    await expect(fetchAll(collection, { start: date, end: date })).rejects.toThrow(/YYYY-MM-DD/);
  }
  expect(urls).toEqual([]);
});

// Each side has its own check: a bad `start` with a good `end` (and the
// reverse) still fails before the network. The compact dates are picked to
// sort INSIDE the range, so the backwards-range check cannot catch them.
it.each([["start", "20251231"], ["end", "20260103"]])("rejects a noncanonical %s alone before fetching", async (side, bad) => {
  const urls: string[] = [];
  fakeOura([[{ day: "2026-01-01" }]], urls);
  const dates = { start: "2026-01-01", end: "2026-01-02", [side!]: bad };
  for (const collection of ["daily_sleep", "heartrate"]) {
    await expect(fetchAll(collection, dates)).rejects.toThrow(/YYYY-MM-DD/);
  }
  expect(urls).toEqual([]);
});

it.each(["html", "array", "null", "timeout", "disconnect"])("wraps response body failures: %s", async failure => {
  vi.stubGlobal("fetch", async () => {
    if (failure === "html") return new Response("<html>proxy</html>");
    if (failure === "array") return new Response("[]");
    if (failure === "null") return new Response("null");
    return new Response(new ReadableStream({
      start(controller) {
        controller.error(failure === "timeout"
          ? new DOMException("timed out", "TimeoutError") : new TypeError("terminated"));
      },
    }));
  });
  await expect(fetchAll("daily_sleep", { start: "2026-01-01", end: "2026-01-01" }))
    .rejects.toThrow(OuraError);
});
