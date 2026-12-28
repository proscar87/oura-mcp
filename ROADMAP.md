# Roadmap

Written on **9 August 2026**, after reviewing the 431 Oura repositories on
GitHub and checking against the real API what is still alive and what isn't.

Three goals, in this order: **make it installable without knowing anything**,
**get it listed in Claude**, **cover what needs covering**.

The order of the *milestones*, however, is different — first you fix what
silently returns wrong data, because packaging a bug for one-click install only
distributes it faster.

---

## Already done

| | |
|---|---|
| GitHub | public, MIT, CI green; releases carry the `.mcpb` |
| PyPI | `mcp-oura` 0.1.0 through **0.4.1** |
| npm | `@proscar87/oura-mcp` **0.4.1** |
| Container | `ghcr.io/proscar87/oura-mcp` |
| MCP registry | `io.github.proscar87/oura-mcp` v0.4.1, `active`, latest |

---

## The three findings that reordered the map

### 1. The date range was broken — **measured, and already fixed**

Asking for a single day returned **zero records** in three collections. No
error, no `truncated`, and `pages: 1` asserting the page came back complete.
That is exactly the failure mode this repository exists not to commit, on the
most common path of all: "how did I sleep last night?"

Measured against the real API on 2026-08-09, collection by collection, it is
**two distinct failures that stack**:

**a) `end_date` is inconsistent across collections.** Not "exclusive" flatly, as
`crcatala`'s note says — it depends which one:

| Exclusive (they lose the last day) | Inclusive |
|---|---|
| `daily_activity`, `sleep`, `workout` | `daily_sleep`, `daily_readiness`, `daily_stress`, `daily_spo2`, `daily_resilience`, `daily_cardiovascular_age`, `sleep_time` |

**b) `workout` filters by UTC date but reports `day` in local time.** At
`-06:00`, asking for `[16 Jul .. 18 Jul]` returned records from the **15th and
16th** — before the requested start. An evening workout lands on the next UTC
day.

*(A note on method: the sandbox is useless for measuring this. It's a
**generator**, not a filter: it returns `n-1` records for any window and 0 for a
one-hour window containing a sample. Measured there, everything looks exclusive.
The first version of this roadmap said exactly that, and it was wrong.)*

**The fix, already in the code:** request two extra days on each side and trim by
`day` on the client. Two, not one, because `workout` is exclusive *and* skewed,
and the two stack; the largest UTC offset in the world is ±14 h and the
exclusivity costs another day. A per-collection table wouldn't do — five
collections had no data to measure them with, and a table Oura changes fails
silently again. Widening and trimming is correct in all four cases and stays
correct when it changes.

Verified across the 13 collections that have data, at 1, 7 and 30 days: **all
correct**. The two discarded days are reported in `discarded_out_of_range`
rather than swallowed.

We didn't find it alone: `daveremy` shipped `fix(client): Oura treats end_date as
exclusive — single-day queries returned empty` the same week. The UTC skew isn't
documented anywhere.

### 2. Oura deprecated Personal Access Tokens in December 2025

New ones can't be created; existing ones still work. Verified from both sides:
the token in use **responds today**, and the creation page now redirects to the
new identity provider (`moi.ouraring.com`) — the migration `crcatala` documents.
Three projects updated that week had already moved to OAuth2.

> **This server installed foolproof for exactly one person.** Anyone else reached
> the README, read "it's a token and that's it", opened Oura's page, and found
> nowhere to create one.

That was the front door, bricked up for everyone except whoever already had a
key.

### 3. Oura publishes an OpenAPI spec, and it carries two parameters we weren't using

The `openapi.json` `spxrogers` maintains in their repo — "Oura API
Documentation", v2.0, 452 KB, with a drift check in CI — says every collection
accepts:

```
fields   Comma-separated list of fields to include in the response,
         in addition to the always returned fields.
latest   If True, returns most recent sample.   (heartrate, ring_battery_level)
```

That turns two features that had to be built into two parameters that have to be
passed. Three more confirmations come from the same spec:

- **Our table of 19 collections is complete.** 35 routes under
  `/v2/usercollection`; none missing.
- **The sandbox is official**: 34 mirror routes under `/v2/sandbox`.
- **Webhooks exist** (`/v2/webhook/subscription`), plus 32 `/{document_id}`
  routes.

---

## v0.2 — What's broken, and the sandbox · **COMPLETE**

None of this added tools. All of it corrects or cheapens. Eight points closed,
124 tests, none touching the network.

What wasn't in the plan and surfaced by measuring: `end_date` wasn't "exclusive"
but inconsistent per collection; `workout` is skewed to UTC; `latest` and
`fields` are silently ignored by Oura where they don't apply; and the sandbox is
a generator, not a filter, so it can't be used to measure API semantics. Four
failures of the same family — you ask for one thing, you get another, nothing
warns you — which is the same family as not paginating. The repository's thesis
applied in more places than it claimed.

### 1. Inclusive `end_date`, and a test per collection — **done**

Two extra days on each side, and a trim by `day` on the client. Two and not one
because the two failures stack: exclusivity costs a day and the UTC skew another.
Correct whether the endpoint is inclusive or exclusive, and whether the skew runs
forward or backward — which is what keeps it correct when Oura changes it.

Verified collection by collection against the **real** API, not the sandbox:
fixing it in `daily_sleep` didn't fix it in `workout`, and the sandbox lies about
this.

Plus a convenience parameter borrowed from `spxrogers`: **`day`**, for a single
date. The trap stops existing if the common path — "how did I sleep last night?"
— doesn't force you to write a range.

### 2. Sandbox mode — **done**

Verified: `https://api.ouraring.com/v2/sandbox/usercollection/…` **accepts any
string as `Authorization`** and returns synthetic data.

An `OURA_SANDBOX=1` that changes the base and nothing else. It's worth three
things at once:

- **Foolproof installation**: install it, try it, watch it work, and *then* fight
  with authentication. The order used to be backwards, and that's where people
  were lost.
- **The Claude directory asks for it**: review requires test-account instructions
  "detailed enough for a reviewer to access your server end to end". A sandbox
  mode is that answer in one line.
- **CI against the real API** without depending on anyone's token.

What the sandbox does **not** give: `heartrate` returns 2 samples and no
`next_token`. Good for demonstrating, not for testing pagination. That's still
tested with the fake API in `tests/`.

### 3. `fields` and `latest`, passed through to Oura — **done**

- `fields: ["bpm"]` → **trims on Oura's side**: saves bandwidth as well as
  context.
- `latest: true` → answers "my most recent heart rate", which previously could
  only be answered by pulling the entire window.

**And both turned out to carry their own silent failure**, measured 2026-08-09:

| What you ask for | What Oura does |
|---|---|
| `fields=made_up` | Returns the **complete** record. The projection never happens |
| `fields=score,made_up` | Applies the good one, drops the bad one, says nothing |
| `latest=true` on `daily_sleep` | **Ignores it and returns the entire collection** |

Neither errors. Same family as not paginating: you ask for one thing, you get
another, nothing warns you. So `latest` is **rejected here** for the 17
collections that don't honor it — before going near the network — and fields that
appeared in no response are reported in `ignored_fields`.

One finding that helped: **`fields` always returns `day` and `id`**, so the date
trim in point 1 doesn't break when someone projects columns.

Also, one thing the API doesn't provide and is now built: **`format: "csv"`**,
the same table without repeating the keys 37,000 times. Savings vary by
collection: 55% on `heartrate`, 10% on `daily_sleep`. The header comes from the
union of all keys, not the first record — taking it from the first loses an
entire field silently — and if records don't share keys the response says so,
because an empty cell can mean "absent field" or "null value".

*(The same measurement produced the number the README was missing: one local day
of `heartrate` is **1,231 samples across 2 pages**. A client that doesn't
paginate receives 1,000 of 1,231 — 81% — with no warning at all.)*

### 4. A 429 wasn't retried — **done**

It gave up on the first one. On a query that chains up to 50 requests, that
throws away everything already fetched. It now retries twice, honoring
`Retry-After` in both its forms (seconds and HTTP date), with exponential backoff
when it's absent and an 8 s cap so a generous header can't hang the conversation.
**Only the 429**: a 401 doesn't improve by waiting.

And a measurement worth writing down: **Oura sends no rate-limit headers** on
successful responses — no `X-RateLimit-Remaining` or equivalent. A client can't
know how close it is to the ceiling; it only finds out once it's been refused.
Reacting well is all that's left.

### 5. `truncated` warned but didn't let you continue — **done**

It said "shorten the range". Correct, but the model could do nothing but retry
blind. `benngermin` returns `{records, truncated, nextToken}` so the caller can
resume. Now the cursor comes back too: `truncated` plus `continue_from`, and
`fetch` accepts it. **This isn't analysis** — it's transport, and the natural
extension of the loop that is the product.

### 6. Tool annotations — **done**

All three declare `title`, `readOnlyHint`, `destructiveHint` and
`idempotentHint`. And `openWorldHint` true, which almost nobody sets: the data
comes from an external service and the same call twice can differ if the ring
synced in between. Saying otherwise would invite memoization.

There's also a test that **reads the source** looking for `POST`, `PUT`, `DELETE`
and `PATCH`. The read-only annotation is true today; that test is what finds out
the day it stops being.

### 7. The token, out of every `repr` — **done**

The credential is no longer a plain string: it's a type whose printed form says
`<secret, 32 characters>`. Getting the value requires an explicit call — visible
in the code and greppable.

Not theoretical paranoia: a malformed `~/.pypirc` already made a parser dump a
full token into a transcript. The lesson wasn't "be more careful", it was that
care doesn't hold up by hand.

### 8. Collection drift, in CI — **done, but not as written**

The plan said "compare `collections.py` against Oura's `openapi.json`". **You
can't: Oura doesn't publish its spec at any stable URL.** Five plausible paths,
five 404s. The only public copy is vendored in `spxrogers`' repository, and
hanging our CI off a third party's repo trades one dependency for a worse one.

What is possible, and already runs: `tools/check_drift.py` asks after the 19
collections **against the sandbox**, which needs no credentials. Weekly and on
demand, never on push — a test that goes out to the internet can't decide whether
a PR lands.

With its limits said out loud, which is half the value:

| Catches | Doesn't catch |
|---|---|
| A renamed, moved or retired collection | A **new** collection |

The sandbox can't be enumerated, so discovering additions is still human work.
Saying that in the script itself is worth more than a check that appears to cover
something it doesn't.

---

## v0.3 — OAuth2, the front door · **COMPLETE**

Without this the server is useless to anyone new. Personal tokens stay supported
and quiet: whoever already has one shouldn't have to migrate, and `OURA_PAT` /
`OURA_PAT_FILE` still win when set.

Endpoints: authorization at `cloud.ouraring.com/oauth/authorize`, token at
`api.ouraring.com/oauth/token`, revocation at `/oauth/revoke`. Eight scopes:
`email`, `personal`, `daily`, `heartrate`, `workout`, `tag`, `session`, `spo2`.

Three things others learned the hard way:

- **The refresh token is single-use.** It has to be rotated and **persisted
  before** being consumed, or a race leaves the session dead (`crcatala`).
- **The redirect URI needs the trailing slash.** The portal rejects `…/callback`
  with `invalid_redirect_uri` and accepts `…/callback/`.
- **`--manual` for machines with no browser**: print the URL, the user opens it
  wherever, and pastes the failed callback URL back.

And a fourth, from `davidmosiah`: the scopes the consent screen returns aren't the
ones you asked for — the user can grant fewer. The **granted** ones are stored,
not the requested ones, and `oura_check` reports both lists. That's the answer to
the question people ask most when something comes back empty: "is there no data,
or did I not grant permission?"

**What shipped, and one decision that wasn't in the plan.** The flow lives in
`oura-mcp --authorize`, in the terminal, **never inside the MCP server**: one
that speaks over stdin/stdout can't open a browser or ask anyone anything, and
pretending otherwise is how you hang an MCP client forever. With `--manual` for
headless machines, and `--forget` to revoke locally.

**The `state` is verified, and it wasn't optional.** The callback arrives at an
HTTP server on localhost that serves whatever it's sent. Without comparing the
`state`, any page open in the user's browser can hand them an authorization code
from **another account** and leave them connected to data that isn't theirs, with
nothing looking wrong. It's generated with a CSPRNG and compared in constant time.

**And the "missing token" message changed**, which was what supported finding #2
of this roadmap. It used to point at the personal-tokens page — which since
December 2025 issues none — and whoever landed there got stuck without knowing
why. It now offers three paths, from least to most paperwork, and the first
requires signing up for nothing:

```
  1. OURA_SANDBOX=1 — sample data, no signup of any kind
  2. oura-mcp --authorize — OAuth2, once, in the browser
  3. OURA_PAT / OURA_PAT_FILE — only if you already had one
```

**Where the tokens live — with a correction.** The plan said "system keychain
falling back to a `0600` file". On going to do it: `keyring` **is not a
dependency of this package and mustn't be**. It's installed here, but it comes
from `twine`, not `mcp`; a user wouldn't have it. And an empty dependency list is
exactly what makes packaging this as a binary viable.

What shipped: **a `0600` file, written atomically, in a `0700` directory** — and
the keychain **only if it happens to be installed**. Whoever has it wins; whoever
doesn't loses nothing.

**The rotation is the dangerous part, and it's done.** Oura's refresh token is
single-use: the moment the request goes out, the one we held is dead. Between the
response and the save there's a window where the old one has died and the new one
doesn't exist on disk; crashing there loses the session. The refresh saves
**before returning**, atomically — you can't do better, because Oura offers no
two-phase exchange, but you can make the window as short as possible and ensure a
half-written file never exists.

And one that wasn't foreseen: **two processes refreshing at once** is a real case
— two MCP tools called in parallel — and the one that loses the race gets a 400
even though the session is alive. Before declaring it lost, it re-reads what's on
disk.

---

## v0.4 — Installing without a terminal

The ladder, from cheapest rung to most expensive.

### 1. `uvx` documented — **done, with a correction**

Every competitor is TypeScript and installs with `npx -y`. The Python equivalent
is `uvx --from mcp-oura oura-mcp`, and it's in the README.

**But not as the default path, and that was the first draft's mistake.** `uvx`
requires having `uv` installed. It isn't installed on this machine, which is how
it was discovered: a README that opens with "nothing to install" and gives a
command that answers `command not found` is exactly the opposite of the goal.
`pip install mcp-oura` is the no-prerequisites path; `uvx` is the upgrade for
whoever already has `uv`.

Along the way, another one that was missing: **Claude Desktop doesn't inherit the
terminal's `PATH`**, so its JSON needs the full path from `which oura-mcp`. A
bare name there fails silently, and it's one of the most common mistakes when
configuring an MCP server.

### 2. Claude Code plugin — **done and validated**

`.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`, both passing
`claude plugin validate --strict` against the CLI's real validator, not against a
schema someone assumed.

```bash
claude plugin marketplace add proscar87/oura-mcp
claude plugin install oura@oura-mcp
```

No `env` block, deliberately: I didn't verify that this schema interpolates
variables, and a plugin silently falling back to the sandbox would show synthetic
data as if it were yours. The server's own "no credentials" message already
offers the three paths.

### 3. MCPB — the one-click `.mcpb` · **done; host-level checks added 23 December 2026**

An `.mcpb` is a zip with the server and a `manifest.json`; it installs with a
double click in Claude Desktop, no terminal and no JSON. `user_config` with
`"sensitive": true` generates the field's UI on its own and stores the value in
the secure store. It is, literally, the definition of foolproof.

**The problem is Python.** Anthropic's documentation is explicit: Node.js "ships
with Claude Desktop on macOS and Windows, so users need no separate runtime".
Python doesn't.

**It was measured rather than assumed.** Binary built with PyInstaller on
2026-08-09, macOS arm64:

| Variant | Size | First start | Subsequent |
|---|---|---|---|
| `--onefile` | 22 MB | 7.6 s | **6.5–7.6 s, every single run** |
| `--onedir` | 45 MB | 7.8 s | **0.41 s** |
| `python -m oura_mcp` | — | 0.40 s | 0.40 s |

Two things change the decision:

1. **`--onefile` is disqualified.** It unpacks 22 MB into a temp directory every
   time it starts. An MCP server that takes seven seconds to answer the handshake
   looks hung, in every session.
2. **`--onedir` does work** — 0.41 s after the first run, same as Python. The
   initial 7.8 s is Gatekeeper verifying a binary that is **ad-hoc signed only**
   (`flags=0x2(adhoc)`, verified with `codesign`).

And there's the cost the table doesn't show: distributing that seriously requires
**an Apple Developer ID and notarization**, plus macOS and Windows runners in CI,
and ~45 MB per platform. All so Claude Desktop can start a Python interpreter
that only runs our 1,281 lines.

| | What it implies | Verdict |
|---|---|---|
| `type: "python"` | Depends on the user's Python | Doesn't meet the goal |
| `type: "binary"` (`--onedir`) | 45 MB × 3 platforms, Apple notarization, CI on macOS and Windows | Viable, but the price is high |
| Port to TypeScript | Rewrite 1,281 lines of source and 936 of tests | Node is already bundled: no binary, no signing, no per-platform CI |

**The measurement inverted the recommendation.** It used to say "binary, because
it preserves the work already done". With the numbers in hand, the binary costs
notarization plus three builds plus 135 MB of artifacts — all for the milestone
whose entire point is that installing be trivial. If the `.mcpb` is genuinely
wanted: **TypeScript**.

**The port exists and has verified parity.** Five queries in both
implementations return the same `n` and the same page counts, and in the case
that justifies the project — one local day of `heartrate`, 1,231 samples across 2
pages — both return exactly the same records in the same order.

A lesson about differential testing came out of it: the first comparison used
SHA fingerprints and reported a difference. The data didn't differ — Python's
`json.dumps` puts a space after every comma and `JSON.stringify` doesn't, so
identical content hashed differently. A test that compares serializations
compares serializers.

---

## v0.5 — Listed in Claude

There are two doors and they are not interchangeable.

### Door A — Desktop extension (MCPB) · **the viable one**

A separate form, at `clau.de/desktop-extention-submission`. **No Team or
Enterprise organization required.**

- [x] A working `.mcpb` (v0.4) — attached to every release since 10 August
- [x] Annotations on all three tools (v0.2)
- [x] **Privacy policy** — a "Privacy Policy" section in the README, already
      written: collection, use, storage, third parties, retention and contact.
      The `privacy_policies` array is in `ts/manifest.json` too.
      *"Missing or incomplete privacy policies result in immediate rejection."*
- [x] 512×512 PNG icon (`ts/icon.png`, in the bundle)
- [x] Installation and usage documentation (README, in four languages)
- [x] Examples exercising each tool — README «Examples», run on the sandbox, 8 October
- [x] Manifest checked against the strict MCPB schema and launched the way the
      host launches it; reproducible bundle, checked in CI — 23 December 2026
      (see the last section). Found an empty-config bug on the way.
- [ ] Install the built `.mcpb` in a real Claude Desktop with sample data off —
      the one check nothing here can run

### Door B — Remote connector · **closed for now**

The submission portal lives in Claude.ai's admin settings and **requires a Team
or Enterprise organization**; it doesn't appear on individual plans. It also
requires a hosted HTTPS server (streamable HTTP or SSE), OAuth 2.0, and declaring
that it handles personal health data — which it does.

That's the route to Claude on web and mobile, and hosting third-party health data
is a serious commitment, not a weekend. It goes here as a conscious option, not a
to-do.

---

## The competition, as of 9 August 2026

431 repositories searching for "oura ring". Most of it is noise — two SEO
`.github` repos, a tamagotchi, Adobe test repos — but underneath the noise
something happened that has to be said plainly.

### One by one, and what to take from each

**[spxrogers/oura-toolkit](https://github.com/spxrogers/oura-toolkit)** · Rust ·
the best-engineered of the lot, and the closest in judgment.

CLI + five generated SDKs + MCP + plugin, all from an `openapi.json` with
`spec-drift.yml` in CI. Publishes to crates.io **and** npm **via OIDC with
Trusted Publishing and provenance** — the same "no secret to rotate" stance,
applied to two more registries. Their commits read like a shopping list:

- `Rate-limit handling: honor 429 + Retry-After, one bounded retry, typed error`
- `Headless auth: --no-browser login, OURA_ACCESS_TOKEN, OURA_API_BASE_URL`
- `MCP + CLI: single-day date convenience parameter`
- `Auth: redact TokenResponse Debug`

**Take:** all four. They're distributed across v0.2 and v0.3.

---

**[davidmosiah/oura-mcp](https://github.com/davidmosiah/oura-mcp)** · TS ·
0.4.11 · the most complete MCP surface of the lot.

Resources (`oura://capabilities`, `oura://latest/readiness`), prompts,
`OURA_CACHE=sqlite`, three privacy modes, `oura_demo` with synthetic data tagged
`is_demo: true`, `smithery.yaml`, `glama.json`, `llms.txt`. Part of a **registry
of nine health connectors** with a single installer.

Their fixes are a useful confession: `stop all_pages truncating data` (they had
our bug), `latest/readiness is the newest record by construction`, `doctor
accepts full Oura consent scopes`. And they document the trap nobody else spotted:
**Oura serves oldest-first and accepts no sort parameter**, so `limit: 1` returns
the **oldest** record.

**Take:** the three discovery files, the resources, the demo mode. **Don't take:**
the `"recommendation": "green light for moderate-to-high intensity"` — a template
over a score, presented as advice. That's the number without its method.

---

**[benngermin/oura-mcp](https://github.com/benngermin/oura-mcp)** · TS · 12 tools
· stdio + multi-tenant HTTP.

The only one that genuinely competes on what we thought was ours: **it paginates
properly and returns a resumable cursor** (`{records, truncated, nextToken}` with
`maxRecords`). It advertises itself as "first-party" but it belongs to its
author's own LifeOS, not to Oura — 3 commits, 0 stars.

**Take:** the resumable cursor.

---

**[crcatala/oura-cli](https://github.com/crcatala/oura-cli)** · TS · a CLI, not
an MCP server · the best documentation of the API's quirks.

OS keychain with a 0600 fallback, `--sandbox`, `oura doctor`, automatic JSON when
piped, disciplined exit codes (0/1/2/130), opt-in read-only live tests triggered
by a `/run-live-tests` comment. Its "Notes & quirks" section is three paragraphs
worth weeks.

**Take:** the three quirks, and the pattern of live tests that never block a PR.

---

**[daveremy/oura-mcp](https://github.com/daveremy/oura-mcp)** · TS · 4★ · the
most-installed of the MCP servers.

`claude plugin marketplace add`, `npx -y`, and an `/oura` skill that "orchestrates
the MCP tools into conversational responses instead of raw JSON" — which is
exactly the separation this roadmap proposes. Their commit from that week is our
confirmed bug.

**Take:** the plugin structure, and the skill as an interpretation layer separate
from the server.

---

**[echocharlie/oura-mcp-server](https://github.com/echocharlie/oura-mcp-server)**
· Python · FastMCP · read-only.

Eight tools, **all returning compact CSV with the units in the column names**,
and designed to *compose with a Strava connector*: everything keyed by ISO date
so the model can join training load against recovery in a single reasoning step.
Still uses a PAT — more confirmation that old tokens still work.

**Take:** CSV with units, and above all **composition by date**.

---

**The rest, one line each:**

| | |
|---|---|
| [Th0rgal/open_oura](https://github.com/Th0rgal/open_oura) · Rust · **475★** | Reverse-engineered BLE: never touches the cloud. The ecosystem's center of gravity. **No license** — nothing can be reused |
| [louispires/…Home-Assistant](https://github.com/louispires/Oura-Home-Assistant-Integration) · 58★ | OAuth2. The migration is general, not an MCP fad |
| [entorb/analyze-oura](https://github.com/entorb/analyze-oura) · 10★ · since 2022 | The oldest and still alive. Streamlit + pandas: analysis, and honest about being that |
| [kesslerio/oura-analytics-openclaw-skill](https://github.com/kesslerio/oura-analytics-openclaw-skill) · 6★ | The "skill" form factor, not a server. There's demand for that layer |
| [legnoh/oura-exporter](https://github.com/legnoh/oura-exporter) · 6★ · since 2023 | Prometheus. Another consumer of the same raw data |
| [narwhaldc/TA-oura](https://github.com/narwhaldc/TA-oura) | Normalizes Oura into a canonical wearables model. The common-schema idea, in Splunk form |
| [Schimmilab/oura-mcp-server](https://github.com/Schimmilab/oura-mcp-server) | "intelligent analysis and recovery insights". 0★ since Dec 2025 |
| `oura-ring/.github`, `oura-portable-charger/.github` | Pure SEO. Noise |

### What this means

**Pagination is no longer a differentiator.** AGENTS.md used to say "of the seven
Oura MCP servers, the most complete one doesn't paginate". That was true and is
no longer: `benngermin` paginates with a resumable cursor, a rung above what we
did until that night. That line had to be corrected before someone verified it.

What does remain ours, and is worth defending:

- **Three tools, not twelve or nineteen.** Everyone else sits at 8–12.
- **It doesn't analyze, deliberately, and argues why.** It's the only editorial
  position in the set.
- **Zero dependencies** beyond the MCP SDK.
- **It shouts when it under-delivers.** Nobody else has a `truncated` with that
  intent — and after v0.2, with a cursor to continue from.

The natural home for analysis is a **Claude Code skill** — like `daveremy`'s —
that carries the method and cites it, while the server keeps handing over the
data. That way "more features" and "doesn't analyze" stop conflicting: they
separate into two artifacts, each honest about what it does.

---

## What the WHOOP ecosystem answers for us

Checked on 10 August 2026. WHOOP's MCP landscape is far more crowded than
Oura's — at least ten servers — and being second means the questions we're still
arguing about have already been answered out loud by someone else.

### The one that mattered: nobody ships credentials

The open question was whether to embed OAuth app credentials so a user never has
to register an application. **Every WHOOP server examined requires the user to
register their own app.** `nissand/whoop-mcp-server-claude` (18 tools, full
OAuth) and `jonnyhaynes/whoop-mcp-server` (10 tools) both say so plainly in
their setup steps.

So the one-time client ID and secret isn't our defect — it's what this category
looks like when the vendor requires registered applications. It stops being an
open decision. What's left is making that single step short and impossible to
get wrong, which the manifest already does by spelling out the trailing slash
that otherwise bounces the registration.

### The anti-pattern, confirmed in the wild

`jonnyhaynes/whoop-mcp-server` exposes `nextToken` **as a tool parameter**. That
hands pagination to the model: it has to notice the token came back, decide to
call again, and keep going until it stops. A model that forgets gets a partial
answer that looks complete — the exact failure this package exists to prevent,
shipped as an interface.

We paginate to exhaustion inside the server and report `pages`. Same API
constraint, opposite place to put the burden. This is the clearest outside
confirmation of the thesis so far, because it isn't an argument — it's a
competitor's parameter list.

### 47 tools, and still no analysis

`thebriangao/totem` is the most ambitious in the category: 47 tools, read *and*
write, against WHOOP's private iOS API. Worth reading for two reasons.

It performs **no server-side analysis** — no trends, no averages, no
correlations — despite having every opportunity. It reshapes nested responses
into flat objects and stops there. Arrived at independently, that's the same
line we drew, and it holds even at fifteen times our tool count. The principle
isn't a consequence of being small.

And it's honest about what it costs: *"this works through WHOOP's private iOS
API rather than the public OAuth API. That isn't what WHOOP's terms allow."* It
warns that WHOOP may suspend API access or terminate the membership. That's the
trade we are not making — Oura's public API gives us everything we ship, and a
server that can get someone's account closed isn't foolproof to install no
matter how good the install is.

### What the stars actually reward

The highest-starred WHOOP repository isn't an MCP server at all. `OpenStrap/edge`
(427 stars) pairs a WHOOP 4.0 over Bluetooth and makes it useful **without a
subscription**. `satayutata/geniemax-core` (126 stars) is a health-analytics
engine whose description ends "no subscription."

Oura doesn't paywall its API, so there's no subscription to escape and no
equivalent lever here. Worth knowing what the attention in this category is
really for, and not mistaking it for interest in MCP servers.

## What is NOT on the roadmap

Held over from AGENTS.md, and with more reason now that every competitor does the
opposite:

- Analysis tools, correlations, anomaly detection, period comparison.
  *(Superseded on 23 September 2026 for period comparison only: see
  «Analysis, with its method» at the end.)*
- One tool per collection.
- **Webhooks.** They exist in the spec, but they require a public endpoint and
  break the local model. A server running on your machine can't receive a POST
  from Oura without ceasing to be local.
- A PyPI token in `secrets` — both publications go through OIDC.
- Tests that go out to the internet in the mandatory CI. The sandbox and the
  drift check are *optional* work, never a requirement for a PR to pass.

### Conditionally: caching

Oura's historical data doesn't change; re-requesting the same month of
`heartrate` throws 37,000 records of network away. `davidmosiah` uses
`OURA_CACHE=sqlite`, optional. It only lands here if it betrays neither of two
things: zero dependencies (sqlite is standard library, so that's fine) and **that
it never serves stale data silently**. A cache that quietly answers with
yesterday's is the same sin as not paginating. If it's built, the response
carries `from_cache` and the date it was fetched.

---

## A strategic note, outside the code

`davidmosiah` didn't publish one connector: they published **nine** — Oura,
WHOOP, Garmin, Strava, Fitbit, Withings, Apple Health, Polar, nutrition — under a
registry with its own quality standard, plus an installer that configures them
all in one command.

It's worth looking at because **half of that constellation already exists here**:
`oura-mcp`, a Withings MCP, `cotejo` for blood biomarkers, and `panel-salud` as
the place where it all meets. The difference is that theirs share installation,
documentation and a declared stance; these are four loose repositories solving the
same problem with the same judgment.

And there's something none of the nine has: **a position on method**. Theirs
promise "insights" and template-generated advice from a score, without saying how
much that score swings on its own. A registry of connectors that hand over raw
data and send the analysis where the method can be cited would be a direct answer,
and one of the few defensible ones.

The technical bridge was already pointed out by `echocharlie`: **compose by
date**. Having `oura-mcp` and the Withings MCP speak `YYYY-MM-DD` with the same
key scheme is what lets a model cross them without either one analyzing anything.

---

## What the end-to-end audit found

The 124 tests exercise functions. None started **the process**. And the ugliest
way an MCP server fails isn't returning wrong data: it's failing the *handshake*,
or writing something to stdout that isn't JSON-RPC. Both look identical from the
client — a server that "doesn't show up" — and no function test catches either.

`tools/smoke_stdio.py` starts it for real and speaks stdio to it. On the first
run it found that **the server was announcing itself as `oura 0.1.0`** with
`pyproject.toml` at 0.2.0: the number was hand-written in two places. It now comes
from `importlib.metadata`, and a test ties together the six version declarations
in the repo.

Along with it, `tests/test_coherence.py` pins what the documentation can't
contradict: the `mcp-name:` line the registry demands, the privacy policy the
directory demands, and the claims that expired once — "four tools", "the most
complete one doesn't paginate" — so they can't come back.

And one that caught itself: the first version of that test used `tomllib`, which
is Python 3.11, while `pyproject.toml` declares 3.10 as the minimum. It would have
broken CI on precisely the oldest version we claim to support. The whole tree is
now checked against 3.10 grammar.

---

## Three bugs that only surfaced on rereading the secret-handling code

The credentials and authorization modules were written straight through and
hadn't been reread. All three are the same class: cases a real user produces
without trying.

**1. A favicon killed the entire authorization flow.** The callback listener
served *one* request. A real browser doesn't send one: it asks for
`/favicon.ico` on its own. That one took the turn, the server closed, and the
good callback got *connection refused*. From outside it looked like "no callback
arrived in 300s", with no clue why. Reproduced and fixed: it now serves until
something reaches `/callback`.

**2. An OAuth code containing `=` was rejected.** Codes are base64url and carry
`-`, `_` and `=` padding perfectly normally. The heuristic looked for `=` or `/`
to decide whether the input was a URL, so `abc=` came back as "that carries no
`code`" — to someone who pasted exactly what they were asked for. It's now decided
by shape (`http://` or `?`), not by characters.

**3. `OURA_CREDENTIALS=cred.json` crashed.** A bare relative path left the
directory as an empty string and blew up with `FileNotFoundError: ''`. It would
also have made credentials depend on the directory the server was started from,
which in an MCP client is not the one you think. It's now normalized to absolute.

And a fourth, minor but ugly: saving to the keychain left the old file on disk
carrying a dead refresh token that a later load would never read. A secret nobody
uses is still a secret somebody can read. It gets deleted.

---

## And a fourth exit from the loop, which nearly got away

The pagination loop had two exits: an empty `next_token`, or the page cap. It was
missing the classic one: **if Oura repeats the same `next_token`, that's a
cycle.**

Without detecting it, the client made **50 identical requests**, returned 50
copies of the same record, and the warning said "shorten the range" — useless
advice, because shortening doesn't stop the API from repeating itself. It also
burned 49 requests against a rate limit Oura announces in no header. It now stops
on the second one and calls it by its name: `pagination_cycle`, not `truncated`.

It would have been ironic to carry that in the very file that is the project's
reason to exist.

Along the way, two response shapes that were being treated too generously. The
code wrapped the whole body as a record whenever `data` wasn't a list — correct
for `personal_info`, which isn't wrapped, but it turned an unexpected
`{"data": {...}}` into "one record" shaped like `{"data": …}` that looks
legitimate. It's now told apart by the **absence** of the key: if `data` arrives
and isn't a list, the shape changed and it says so rather than inventing an
interpretation.

---

## What nobody was measuring: response size

All night was spent on the data's correctness and never on its volume. Measured
against the real API, this is what a model actually receives:

| Query | JSON | CSV | Savings |
|---|---|---|---|
| Catalog (`oura_collections`) | 1,764 | — | — |
| `daily_sleep`, 30 days | 7,296 | 6,608 | 10% |
| `sleep` detailed, 30 days | 120,571 | 100,852 | 17% |
| **`daily_activity`, 30 days** | **251,814** | 195,643 | 23% |
| `heartrate`, 1 day | 139,720 | 63,841 | 55% |

Two corrections come out of this.

**The README's "56% less" was the best case, not the typical one.** CSV savings
range from 10% to 55% depending on how much nesting a collection carries. Quoting
only the best number is the kind of thing this repository holds against others.
Fixed: the range is given.

**And 30 days of `daily_activity` is a quarter of a million characters** — some
60,000 tokens — with nothing warning about it. 92% of each record is a single
field, `met`, a per-minute MET series. Asking for three columns with `fields`
brings those same 30 days down to 5,016 characters: **99% less**.

The response now carries `large_response` past 50,000 characters, naming the
field that dominates and its share. **It trims nothing on its own** — that would
be under-delivering, exactly what this package exists not to do — but it stops
spending the asker's context in silence.

---

## The five real questions, simulated

The code was heavily reviewed and the answers were correct. What was missing was
asking whether **a model can answer with them without guessing**. The five a user
actually asks were simulated over stdio.

Four came out fine. The fifth revealed the largest remaining hole, and it's this
repository's thesis turned against us:

> "how did I sleep last night?" → `{"collection": "daily_sleep", "n": 0, "pages": 1}`

That doesn't distinguish between **four things that lead to opposite
conclusions**: you weren't wearing the ring, the ring hasn't synced, you asked
for a future date, or your token lacks that scope. A model receiving `n: 0` will
answer "you didn't sleep" with complete confidence — and `n: 0` is the most
common answer to the most common question.

Handing over an empty result without explaining it is precisely "under-delivering
without warning", committed by us on the primary interaction.

The response now carries `empty`, which **doesn't guess** which of the four it is:
it lists what can be checked without going to the network — whether the range is
in the future, whether it reaches today and therefore may not have synced, whether
the credentials lack the scope that collection needs — and states that "no data"
isn't "it didn't happen".

The scope part required a new table, `SCOPE_OF`: which OAuth permission each
collection needs. Without it, an `n: 0` caused by a missing permission is
indistinguishable from one caused by missing data.

**And the two-step join works.** "How was my heart rate during yesterday's
workout?" requires requesting `workout`, taking `start_datetime`/`end_datetime`
and using them on `heartrate`. The formats line up with no conversion — verified —
but nothing told the model so. It's now in the server instructions, along with the
other three things it can't guess.

---

## The default that answered a question nobody asked

Oscar read the sample-data checkbox in the `.mcpb` and asked the right question:
is that left on by default — what about someone who doesn't read?

The checkbox turned out to be the smaller half. `oura_check` announced that
sandbox data was synthetic; **the queries did not.** So a fresh install, in the
default configuration, answered "how did I sleep?" with a score of 73 out of
Oura's made-up data, and nothing in the response said whose data it was. A model
has no way to know, and would report it as the person's own.

That is this repository's thesis — an answer that looks right when it isn't —
committed by us, against our own users, on the default path.

**The fix is in band, not in the documentation.** Every sandbox response now
carries a `synthetic` key naming what it is and what to do next. Documentation
is where warnings go to be skipped; a key in the payload is where a model must
read it.

**The default stays on**, and now it's defensible. Turned off, a stranger with
no registered Oura application gets an error on their first question instead of
a working demonstration. Turned on and marked, the first question demonstrates
the tools *and* names the next step. What changed is that "on" is now tied by
test to the marker existing — `test_the_sample_data_checkbox_warns_in_its_title`
fails if the default flips without someone revisiting this.

### Two more found while fixing it

**Declining the authorization prompt killed the server.** `cancel()` rejects a
promise nobody awaits — the caller throws its own error instead — and Node treats
an unhandled rejection as fatal. No assertion caught it; vitest reporting
unhandled rejections as errors did. Saying "no thanks" should not take the
process down.

**Twelve dead commands in the documentation.** The CLI flags were translated with
everything else — `--autorizar` → `--authorize`, `--revisar` → `--check`,
`--olvidar` → `--forget` — and the README, `llms.txt`, `AGENTS.md` and a
`package.json` script went on citing the old ones. The tool-parameter rename got
recorded in the changelog; the flag rename didn't, so nothing was looking. Every
flag quoted in the documentation is now checked against the list the CLI accepts,
and the two CLIs are checked against each other.

### What the build script was hiding

`npm install --silent` swallowed a corrupted-cache error, so the build exited 1
after printing "installing production dependencies" and nothing else. Same family
as everything above. It now prints npm's own output and names the fix.

And the bundle verification was too weak to catch any of this: it completed a
handshake, which the unmarked build did perfectly. It now issues a real
`tools/call` and fails if the sample data comes back unlabeled.

## State at the close

**Done:** v0.2 (eight fixes), v0.3 (full OAuth2), v0.4 (Claude Code plugin,
discovery files, measured binary, TypeScript port). 124 tests, none touching the
network.

**Nine real bugs**, all found by rereading code that had already been called
done, and all of the same family — *it looks like it worked*:

| | |
|---|---|
| Inconsistent `end_date` + UTC skew in `workout` | asking for one day returned zero |
| `latest` and `fields` silently ignored by Oura | you asked for one, you got everything |
| A favicon killed the authorization flow | "no callback arrived" |
| An OAuth code with `=` was rejected | to whoever pasted what they were asked for |
| A relative `OURA_CREDENTIALS` crashed | `FileNotFoundError: ''` |
| A repeated `next_token`: 50 identical requests | and the wrong advice |
| The server lied about its version | 0.1.0 with pyproject at 0.2.0 |
| A typo'd flag started the server | it looked hung |
| `personal_info` in the sandbox returned a bare 404 | it looked like everything was broken |

**What wasn't done, and why:** what remains are decisions — the `.mcpb`'s scope —
not pending work.

---

## The 20-hour audit — round 1

Started 10 August 2026. Brief: find what's missing, what isn't being exploited,
and iterate. Publishing and third-party repos are out of scope by standing rule.

### A rate limit that recovered used to leave no trace

Oura refuses with 429 and this client retries, bounded. When the retry
**succeeds**, nothing said it happened: the caller waited, the answer came back
clean, and the response looked identical to one that was never refused.

That is not the same bug as the four this package was built for — the data is
correct. It's a fact about the **next** query rather than this one. Oura sends no
rate-limit headers on successful responses, so being refused is the only signal a
client ever gets that it's near the ceiling, and throwing that signal away means
a model asks for another fifty pages and that request is the one that fails.

Responses now carry `rate_limited` when a retry recovered: how many refusals,
how long was spent waiting, that the data is complete, and to make the next
range smaller. In both implementations, checked against each other by the parity
test — which is what caught TypeScript missing it.

### The README documented parameters that no longer existed

The parameter table still read `dia`, `inicio`, `fin`, `campos`, `ultimo`,
`formato`, and `llms.txt` asserted "parameter names are in Spanish because the
codebase is." Both false since 0.3.0.

Oscar pasted that table back as evidence something was wrong. It was — and not
only where I said. I attributed it entirely to his stale 0.2.0 install, which was
true of the running process and incomplete as an answer: the documentation was
independently wrong, and would have stayed wrong after he updated.

Neither existing guard could see it. The flag test only inspected `--flags`; the
key test only inspected retired response keys. **Parameters were a third
vocabulary with nobody watching it.** The new test reads the live tool schema, so
a rename that skips the docs now fails in CI instead of in someone's terminal.

Three vocabularies, three lessons, one shape: translating a codebase breaks
references that no compiler checks, and each class of reference needs its own
guard because none of them generalize.

### Round 2: simulating the questions found two more

Ran the three questions a person actually asks — worst night of the month,
did I sleep better on training days, compare January against February — against
the sandbox, and read what a model would receive.

**`fields` as a comma-separated string was rejected with a validator dump.**
Declared `list[str]`, a model sending the very natural `"day,score"` got:

    Input should be a valid list [type=list_type, input_value='day,score']
    For further information visit https://errors.pydantic.dev/2.13/v/list_type

Technically correct, and a link to a library's website is not an answer — it is
precisely the kind of response this package exists to stop shipping, on what is
almost certainly the most common mistake anyone will make with this tool. Both
implementations now accept either form. No Oura field name contains a comma, so
splitting is unambiguous. The response says `fields_split` when it happened,
because silently reinterpreting someone's input is the other half of the same
sin.

**`discarded_out_of_range` was a bare number that read as data loss.** It fires
on essentially every dated query — two extra days are always requested on each
side and always trimmed — so it reports the safety margin working, not a
problem. `discarded_out_of_range: 3` invites "3 of your records were thrown
away", which is the opposite of true, and a warning that fires every single time
stops being read regardless. It is now a sentence that says it is normal.

### Round 3: reading the errors as a model would

Sent the server the mistakes a model actually makes and read every reply. Most
were good — the invented collection name comes back with all nineteen listed,
`latest` where it doesn't apply explains why, a backwards range says so. Two
were not.

**«What was my heart rate on January 1st» returned nothing.** `heartrate` and
`ring_battery_level` take `start_datetime`/`end_datetime`, and a bare
`YYYY-MM-DD` went through untouched:

    start_datetime=2026-01-01&end_datetime=2026-01-01

An interval of no duration. Oura returned zero records, and the empty-reason
said *"the query succeeded; Oura has no records in that range"* — blaming Oura
for a window this client had emptied itself. The most natural question anyone
would ask of a heart-rate collection, answered with a confident lie.

This package's own thesis, committed by this package, with the explanation
pointing away from the cause. A bare date now means the whole day.

One thing deliberately NOT claimed: whether Oura's `end_datetime` is inclusive.
It wasn't measured — the sandbox is a generator, not a filter, and measuring it
against a real account means handling someone's health data to settle a detail
the conservative choice already covers. So the end is `T23:59:59`, and the
comment says it's a hedge rather than a finding. Being wrong that way costs one
second; the other way contaminates a day.

**The catalog returned a key called `que_trae`,** and the two implementations
described themselves differently — Python `date_range`, TypeScript `dateRange`,
both leaking their internal spelling into public output. The same server
answered differently depending on which one you installed.

That is a **fourth vocabulary**: after CLI flags, response keys and tool
parameters, the tool *return* values had nobody watching them either. Each guard
was written for the class of reference that had just broken, and none of them
generalized. The new tests cover both the Spanish leak and the catalog parity.

### The empty capabilities: checked, not a problem

We advertise `prompts` and `resources` and expose none. Verified directly:
`prompts/list`, `resources/list` and `resources/templates/list` all return clean
empty arrays — the capability says "I implement this method", and we do.

But there was something worth taking. `oura://collections` is now a **resource**
carrying the same catalog: static, no network, no credentials, no health values.
The most likely mistake on this server is inventing a collection name — the
error for it exists and lists all nineteen, which is an admission that it was
expected. A resource puts the list in front of the model *before* the mistake
rather than after it, without a round trip.

### Round 4: a lock on the whole surface, instead of one guard per break

Four classes of name had broken one at a time — CLI flags, response keys, tool
parameters, return values — and **every guard was written after the class it
watches had already broken.** None generalized. Guessing which class breaks
fifth is a losing game, so `tests/test_public_surface.py` stops guessing and
pins all of it: tool names, every parameter of every tool, every response key in
both implementations, the CLI flags, the resource URIs.

Rename anything a client can see and it fails until someone writes the new name
down deliberately. That cost is the point — these names are a promise to people
who already installed the thing, so a rename should be a decision rather than a
refactor. Verified by breaking it on purpose: renaming `synthetic` to
`sintetico` failed two tests immediately.

### Four more Spanish messages, in the worst possible place

The sweep found user-facing error strings that survived the translation: `no se
pudo alcanzar Oura` in Python, two more in TypeScript, and a Spanglish
`no hay refresh token; hay que authorize de nuevo`. All of them are read by
someone who is **already stuck**. Comments and internal names can lag; a message
cannot.

**And one deliberate non-translation.** The keychain account name is
`credenciales` and stays that way. It is a storage key, not a message: anyone
who authorized before the translation has their refresh token filed under that
exact string, and renaming it would orphan those credentials silently — `load()`
finds nothing and asks them to authorize again with no explanation, while the old
secret stays in their keychain forever. There is now a test whose job is to stop
a future sweep from "fixing" it.

### Where coverage was thin, and where it didn't matter

78% overall, but the number was not the finding. `credentials.py` sat at 69% and
the untested lines were the keychain path and the token-exchange error handler —
the code that stores and erases someone's OAuth secret. That is where the sweep
above started, and what it turned up.

### A trap worth writing down

While verifying the surface lock bites, the restore afterwards silently didn't
take: `synthetic` and `sintetico` are **the same length**, and the restore landed
in the same second as the mutation, so Python considered the cached bytecode
valid and kept running the mutated module. Four tests failed against a source
file that was, on disk, correct — and `git diff` showed nothing.

Every instinct said "the code is fine, the tests are wrong". The code *was* fine.
What ran wasn't the code.

### Round 5: the instructions never mentioned whose data it was

The server's instructions travel in every session and are the only text a model
reads before deciding anything. They told it to read `empty`, `truncated` and
`large_response` — and **never mentioned `synthetic`**, in the configuration
that ships turned on.

The marker landed in every response two rounds ago. Nothing told a model it
outranked the rest. So it now goes AHEAD of the four rather than among them,
because those four are about whether the data is complete and this one is about
whose it is. A wrong answer about completeness is incomplete. A wrong answer
about ownership is fiction presented as someone's health.

### The lock built to be general already had a blind spot

Round 4 pinned the public surface so no name could change unnoticed. One round
later, `_oauth_state` was found returning `{"credenciales": ...}` — a Spanish key
in a user-facing diagnostic — because the lock only read `out[...]` assignments
and this one was written straight into a returned dict literal.

**A guard is only as general as the shapes it knows how to look at.** The lock
now reads literals too, and the test that closes the hole says in its own
docstring that the hole existed.

### Coverage: 78% → 88%, and what it was hiding

The number was never the point; where it was thin was.

`credentials.py` (69% → 92%). The untested code was the keychain path and the
token-exchange error handler — where someone's OAuth secret is written, read and
erased. The tests that close it check the two things that actually cost
something: that a keychain save **deletes the file**, because `load()` prefers
the keychain and an orphaned file is a consumed refresh token sitting readable on
disk forever; and that a keyring which imports but has no backend falls back to
the file instead of taking the session down.

`__main__.py` (21% → 88%). The branch that mattered is `--forget`: a dispatch bug
would print `{"forgotten": true}` over an untouched refresh token — this
package's own thesis aimed at the one command whose whole job is to be believed.

`server.py` (55% → 64%). `oura_check` is what someone runs when they are already
stuck, and it now has tests proving it leaks neither the token nor a single
health value. The rest of the gap is network paths, and the rule that CI never
touches the network is worth more than the percentage.

### A comment that argued against a feature we shipped

`__main__.py` asserted that OAuth "belongs in the terminal, NEVER inside the
server", because a server speaking over stdin/stdout can't open a browser. That
was true when written and stopped being true in 0.3.0, when URL elicitation made
the server do precisely what the comment called impossible. Comments age like
READMEs, with the difference that nobody rereads them.

### Round 6: the least-tested copy was the one most people will run

Python had 187 tests, TypeScript 48. Most of that gap is legitimate — document
coherence doesn't need testing twice — but one part of it was not:

**`credentials.ts` had no tests at all.** Python had 28 for the same job. That
is the code which writes, reads, rotates and erases someone's OAuth refresh
token, and TypeScript is what goes inside the `.mcpb` — the install path being
pushed hardest. The least-tested copy was the one most people would run, of the
most dangerous code in the package.

Seventeen tests now cover it, and they were checked by **breaking the thing they
claim to protect**:

| broken on purpose | noticed |
|---|---|
| file mode 0600 → 0644 | no — and correctly: an explicit `chmod` after the write makes it redundant. Removing *both* is caught. |
| `save()` before returning, in `refresh()` | yes |
| the "somebody else already refreshed" race | yes |
| temp-file cleanup on failure | **no** |

That last one was a hole in the test, not the code. The first version broke
`asJson()`, which throws **before** anything is written — so there was never any
debris to look for and it passed without exercising the cleanup at all. A test
that looks like it checks something and doesn't, inside the suite of a package
whose entire subject is answers that look right.

Python's equivalent was written correctly — it fails `os.replace`, after the
temp file exists. I ported the intent and not the mechanism.

### A credentials file the documentation named wrongly

Both implementations store at `~/.config/oura-mcp/credenciales.json`, and they
agree, which matters: if they had drifted, `oura-mcp --authorize` from PyPI would
leave the `.mcpb` reporting «no credentials» — two halves of one product refusing
to see each other's work. There's a test for that now.

The name stays in Spanish for the same reason the keychain account does: it's a
storage path, and renaming it orphans anyone who authorized earlier.

What was wrong is that two places **named a file that doesn't exist**. The
`.mcpb` manifest — the text someone reads in Claude Desktop's settings while
configuring this exact path — and `SUBMISSION.md`, which is a factual claim about
where credentials live, written for a directory reviewer. A privacy statement
naming the wrong file is worse than a stale README.

### Three warnings the README never mentioned

`synthetic`, `rate_limited` and `fields_split` were all added by this audit, and
all three reached `llms.txt` while none reached the README. llms.txt is read by
models; the README is read by people deciding whether to install. Documenting a
warning in only one means half the audience meets it for the first time in a
live response.

### Round 7: a green suite and a suite with teeth are different claims

255 passing tests say the tests pass. They do not say the tests would **fail if
the product broke**, and after six rounds of adding tests it was worth finding
out which claim was actually true.

So every core guarantee was broken on purpose — the reasons this package exists —
and the suites were run against the sabotage. `tools/mutate.py` now does it on
demand.

Twelve of twelve held in Python. TypeScript had two that didn't:

**`ignored_fields` never reached the response, and nothing noticed.** The helper
`ignoredFields()` had its own test; the line attaching its result to the response
had none. Deleting that line broke nothing. The function worked, the wiring was
unguarded — and a warning that never arrives looks exactly like a query with
nothing to warn about. Python had the end-to-end test. Same asymmetry that left
`credentials.ts` with no tests at all.

**A `Secret` has three ways out and only two were watched.** `toString` and
`toJSON` were covered. `nodejs.util.inspect.custom` was not — and that is the one
that fires on `console.log` and **inside a stack trace**, which is exactly how a
token leaked in this project once. Both halves now check every route a string can
take out of the object, including a formatted traceback.

Along the way: the TypeScript `Secret` printed `<secreto de N characters>` —
Spanglish, and different from Python's `<secret, N characters>`. That string
shows up in logs and traces, which is where someone looks when a token is
misbehaving, so the two halves of one product were describing it differently. And
its public property was `largo`.

### The non-finding that matters as much

The run also reported a mutant that survives **correctly**: changing the file
mode on `writeFile` in `credentials.ts` goes unnoticed because an explicit
`chmod` after it makes that argument redundant. Removing both is caught.

Defense in depth and a coverage hole look identical from outside the code. **A
surviving mutant is a question, not a verdict** — which is why the tool prints
"read the code before adding a test" rather than a score, and why chasing a
number here would have produced a test asserting something already guaranteed
twice.

### Round 8: a lone carriage return, and a lock with its key on the door

**The `state` was never checked for being unpredictable.** Every existing test
verified that a *mismatched* `state` is rejected, and the constant-time
comparison had teeth. Nothing verified that an attacker couldn't simply know the
right one — which is the only thing `state` exists for. Replacing
`secrets.token_urlsafe(24)` with a constant passed the entire suite. A fixed
state, faithfully and constant-time compared, is a lock with its key printed on
the door. Both halves now check that twenty authorizations produce twenty
different values, each long enough not to be guessed.

**CSV: a real bug, found where it was expected to be.** `tag` and `enhanced_tag`
carry `comment` — text the person typed — so commas, quotes and newlines are not
edge cases there, they're Tuesday. A CSV that escapes them wrong doesn't fail; it
shifts every column right, and the numbers that come out are another field read
under this one's name.

Python was correct: it uses the standard library. **The TypeScript one is
hand-written**, which is exactly why it needed a test the other didn't — and it
had a gap:

    Python:      2026-01-01,"a\rb",73
    TypeScript:  2026-01-01,a\rb,73

A **lone carriage return**, with no newline after it. The escaping regex listed
`"`, `,` and `\n` and not `\r`; Python quotes it because its `csv` module counts
`\r` as part of a line terminator. Readers that end a row on a bare `\r` — Excel
among them — split the row there and shift everything after it. Rare, silent, and
wrong in the way this whole package is about.

Both are now checked against a strict reader written for the test rather than the
one under test, across six kinds of hostile value, asserting that a **number**
stays in its own column — which is the thing that actually harms someone.

And the CSV escaping is in `tools/mutate.py` now, because it earned its place.

### Round 9: the table that answered the question, at the one moment nobody asked it

`SCOPE_OF` exists in this package for exactly one purpose, stated in its own
docstring: telling *«there is no data»* apart from *«you didn't grant that
permission»*. The two look identical from outside — both arrive as nothing — and
they lead to opposite conclusions.

The empty path consulted it. **The 403 path did not**, and a 403 is Oura
*answering that question out loud*. It replied:

    Oura responded 403: Forbidden

The status code, restated. Someone asking for their workouts with a credential
that lacks the `workout` scope got a number and a word, and no way to tell that
from an outage or a bad date.

Now:

> Oura refused `workout` with 403. This collection needs the `workout` scope and
> your credentials don't have it (you granted: daily). Run `oura-mcp --authorize`
> again and approve it.

With a personal token the granted list isn't readable, so it says which scope the
collection needs and stops short of claiming what was granted. Saying nothing
beats guessing at somebody's permissions.

A 401 deliberately still talks about the token and never about scopes: expired
and unauthorized are different problems with different fixes, and blurring them
sends someone to re-approve permissions they already have. Both implementations
now say *«Did the credential expire?»* — they had drifted to different wordings
of the same sentence.

### Checking a check

The TypeScript test for that last point is a **negative** assertion —
`rejects.not.toThrow(/scope/)` — and negative assertions are the easiest kind to
write in a form that can never fail. So it was verified the same way everything
else has been this week: the word `scope` was inserted into the 401 message on
purpose, and the test caught it.

### Round 10: two queries at once could lock you out of your own account

The most dangerous bug found so far, and it was **reproduced before it was
fixed**.

Oura's refresh token is single-use: the moment it is exchanged, the one you held
is dead. MCP tools run concurrently. So two queries arriving after the access
token expired started two exchanges of the **same** token:

    token endpoint calls: 2
    query 1: fulfilled
    query 2: rejected -> Oura rejected the exchange (400): Refresh token already used.

One of two identical, correct queries fails with a message the person cannot act
on, that reads like corruption, about a query that had nothing wrong with it.

**A recovery already existed** — on failure, reload and use whatever another
refresher saved — and its docstring even names this scenario, "two MCP tools
called in parallel". But that recovery is **itself a race**: it only works if the
winner finished writing before the loser finished reading. Knowing about a race
is not the same as closing it.

Both halves now do one refresh at a time — a lock in Python, a shared promise in
TypeScript. Same reproduction afterwards: **one** call to the token endpoint,
both queries answered.

Three things that took care to get right:

**The re-read under the lock has to be narrow.** The first attempt short-circuited
on "what's on disk looks valid", which turned `refresh()` into a no-op for every
ordinary caller — seven tests caught it. The correct test is *different from the
one I am holding*: that means somebody else refreshed, and exchanging mine would
spend a token that is already dead.

**Sharing the failure is deliberate.** If the exchange genuinely cannot succeed,
both callers hear the real reason — `Invalid client_id.` — rather than one of
them hearing "already used", which points at the wrong problem entirely.

**It must not wedge.** A shared promise that is never cleared would poison every
refresh for the life of the process; there is a test that one failure is followed
by a working refresh.

The cross-process case — the CLI and the server at once — still relies on the
recovery, because no lock in one process can see another. That limit is stated in
the code rather than left to be discovered.

### Round 11: advice that cannot be followed

The cold start — what someone meets when the credentials file isn't what we
expect — was probed with five broken states in both implementations: empty,
blank, valid-JSON-wrong-shape, a directory in its place, and unreadable.

Nothing crashed. Every one arrived as a readable error rather than a traceback,
which is what the earlier rounds were for. But two of them gave **advice that
cannot be followed**:

    the credentials file could not be read (PermissionError).
    Delete it and authorize again: …

Deleting needs permission too. Someone whose file is unreadable tries the
suggested fix, fails at that as well, and ends up further from an answer than
when they started. Same for a directory sitting where the file should be: `rm`
without `-r` won't remove it.

Both now say what's actually wrong and what would actually help — check the
ownership and mode for a permission problem, remove the directory for the other.
And TypeScript now names the cause the way Python already did; it was throwing
the same sentence for every failure.

### Every number, re-checked

The numeric claims are this package's argument, and nobody had re-read them in a
week of changes. Everything checkable offline still holds: 19 collections,
1,000 of 1,231 is 81%, 1,231 needs exactly two pages, the bundle is 3.1 MB.

The measurement itself can't be re-run here — it needs a real account, and
handling someone's heart rate to re-check a README is not a trade worth making.
What *can* be checked is that the three numbers still describe each other, and
that is now a test: the headline is quoted in five places, and someone correcting
one of them and not the others would produce a paragraph arguing against itself.

There's also a test that `~37,000` keeps its tilde. It's extrapolation —
1,231 × 30 is 36,930 — and every other number in that paragraph was measured. A
reader has no way to tell them apart if the mark that says so gets tidied away.

### Round 12: the handoff document sent the next reader to directories that don't exist

Three things were checked and found sound, and are recorded here as negative
results because knowing what was looked at is worth as much as knowing what was
found:

- **Malformed stdio.** Invalid JSON, an unknown method, an unknown tool, wrong
  argument types, missing required arguments. Nothing crashed, the server stayed
  alive through all of it, and each got a proper answer — `-32601` for the
  method, `isError` for the tool, a validation message for the types.
- **Undeclared collections.** Sixteen plausible names probed against Oura's
  sandbox. Every one 404s except the one already declared. `check_drift.py`
  covers the other direction.
- **`llms.txt`** carried every response key. It was missing only the new
  resource, which is now listed.

Two real findings:

**The «no credentials» message was written for someone with a terminal.** It
offered `OURA_SANDBOX=1` and `oura-mcp --authorize`. Whoever installed the
`.mcpb` has **no `oura-mcp` command anywhere** — the bundle ships node and a dist
directory, nothing on the PATH — and `OURA_SANDBOX=1` is a checkbox in their
settings, not an environment variable. Both instructions were unfollowable for
exactly the audience the flagship install path creates. Same shape as round 11:
a fix that cannot be applied is not a fix. The message now names both routes, and
quotes the checkbox by its real title so renaming it in the manifest breaks a
test rather than someone's afternoon.

**And `AGENTS.md` — the file whose entire job is to orient whoever arrives
next — was stale in the way that matters.** It sent the reader to
`herramientas/check_drift.py` and `.github/workflows/deriva.yml`: a directory
and a workflow renamed during the translation. **Dead commands in the one
document written to be followed.** It also listed the `.mcpb` as pending work,
claimed 124 tests, and never mentioned `tools/mutate.py`.

It now names paths that exist — verified by a test that walks every repo-relative
path it mentions — records the four decisions this week produced that must not be
reverted, and leads its testing section with the instruction to run the mutation
tool before believing a green suite.

### Round 13: the `state` check crashed the server it was defending

The code claims, in a comment, that the callback listener starts **before** the
client is told to open anything — because a fast user reaching the callback with
nothing listening produces a failure that looks like Oura's rather than ours.

Reading the statement order doesn't prove it. `listen()` is asynchronous and the
socket doesn't accept until its `listening` event fires, so the claim could be
false while the code reads correctly. It was tested by connecting to the port
from inside the elicitation callback — the exact instant the client is being
told — and **the claim held**.

The test crashed the process anyway.

A callback with a mismatched `state`, arriving while the prompt is still open,
rejected a promise **nobody was awaiting yet**: the flow had started the listener
and moved on to waiting for the client's answer. In Node an unhandled rejection
kills the process.

Which inverts the entire purpose of the check. `state` exists because **any page
the user visits can hit `localhost:9876`**, and rejecting those callbacks is the
whole defense. Crashing on them made the defense the vulnerability — a denial of
service any web page could trigger, against the MCP server, at the one moment the
user is mid-authorization.

The fix is one line and it is about **when**, not whether: the rejection is
claimed at creation instead of whenever someone gets around to awaiting it.
Attaching a handler marks the original as handled without consuming it, so the
`await` further down still sees the rejection and still throws.

A narrower version of this same fix was written earlier for the declined-prompt
path. That one treated the symptom it had seen; this window was always the real
shape of it.

**Python was never affected** — its callback wait is synchronous, raises, and the
process lives. This is an async-language hazard, and TypeScript is the
implementation inside the `.mcpb`. The half that ships had the bug.

### Round 14: the comments are hypotheses, and one of them was wrong

Round 13's lesson generalized: **an assertion a comment makes about its own code
is an untested claim.** It reads like a fact and it's the opinion of whoever
wrote it, possibly years and several refactors ago. So every "never", "always",
"before", "atomic", "cannot" in both codebases was collected and the testable
ones were tested.

Four held, and are now known rather than assumed:

- **«The listener waits for THE CALLBACK, not the first request.»** A real
  browser asks for `/favicon.ico` on its own; serving one request would let the
  favicon take the turn and the real callback get *connection refused*.
  Verified with favicon, `/`, and Chrome's devtools probe ahead of the callback:
  all 404, callback delivered.
- **«`keyring` is NEVER a dependency.»** Absent from both dependency
  declarations.
- **«All three tools are read-only, and that isn't a promise.»** No POST, PUT or
  DELETE anywhere near the data API.
- **«The path is ALWAYS absolute.»** A bare `OURA_CREDENTIALS=cred.json`
  resolves against the working directory in both.

One was false, and it was the same shape as round 13:

    catch { /* failing to open isn't fatal: the URL was already printed */ }

**`spawn` does not throw when the command is missing.** It emits an `error`
EVENT, so that `catch` caught nothing — and in Node an `error` event with no
listener is an uncaught exception. On any machine without `xdg-open`, which is
most minimal Linux installs, **asking to authorize killed the process** instead
of printing a URL. The call site marks the call `void`, so a rejection had
nowhere to go either; both routes out were open.

Two crashes in two rounds, both in TypeScript, both from a promise or an event
nobody was listening to, both in the half that ships inside the `.mcpb`. Python
was safe in both: `webbrowser.open()` catches `OSError` internally, and its
callback wait is synchronous. **This is an async-language hazard and the audit
should have gone looking for it as a class, not found it twice by accident.**

### Round 15: sweeping the class instead of tripping over it again

Rounds 13 and 14 each found a process crash in TypeScript, both from a promise
or an event nobody was listening to. Finding the same class twice by accident is
not auditing. So this round enumerated it: every `EventEmitter` created
(`createServer`, `spawn`, `createInterface`, `listen`), every promise created and
awaited late or marked `void`, every async callback handed to an API that doesn't
await, every timer with an async body.

Most of it was already sound. The HTTP server has an `error` listener, the child
process got one last round, no timer body is async, and the success path clears
what it armed.

**One was broken, and it's the same idea from the other side.** The `error`
handler rejected and left everything running:

    error reported in 2 ms
    …still alive after 25 s

An occupied port — something else on 9876 — printed «could not listen on port
9876 (EADDRINUSE)» in two milliseconds and then **held the process open for the
full five-minute timeout**. The success path clears the timer; this one didn't.
From outside: an error message, and a terminal that never comes back.

The report was right and the behaviour was wrong. **An error has to stop things,
not only describe them** — which is this package's subject, applied to itself
from an angle the previous fourteen rounds hadn't looked from.

Closing the server needed a guard too: closing one that never bound emits another
`error`, straight back into the same handler.

### Two clean results, and one durable change

`--authorize --manual` with **stdin closed** — a script rather than a person —
exits in about a second instead of waiting forever on a prompt nobody will
answer. And the whole server run under `--unhandled-rejections=strict` answered
every request with **empty stderr**: no hidden rejections anywhere.

That last one is now permanent. The bundle verification runs under
`--unhandled-rejections=strict`, so the next floating promise fails the build
rather than reaching someone mid-authorization. Under the default mode it would
be a warning on stderr that nobody reads.

### Round 16: nothing, and that is the finding

Four classes swept in Python, the way round 15 swept TypeScript, and every one
came back clean:

- **Swallowed exceptions.** All eight `except Exception` blocks are narrow in
  purpose: a version lookup falling back to "unknown", an unreadable error body
  becoming "", a browser that won't open, `keyring` absent. None hides a failure
  that matters.
- **Resource lifecycle.** The HTTP server is shut down, joined and closed on
  *every* exit path, including the timeout and the state-mismatch — which is the
  exact bug found in TypeScript one round earlier, absent here.
- **Port release.** After a timeout, both implementations free the port and a
  retry works. Untested until now, and a plausible way for a second attempt to
  fail for a reason nothing explained.
- **The listener timeout**, in both. Correct, and now exercised rather than
  assumed.

Nothing was found. Under the stopping rule set before the round began, that ends
the audit.

---

## The audit, closed — 10 August 2026

Sixteen rounds over roughly eight hours, fifteen of them producing a real
finding. Every one is written up above with what was broken, what it cost, and
how it was verified.

### What was actually wrong

Ordered by what it would have done to somebody:

| | |
|---|---|
| Two concurrent queries spent the single-use refresh token twice; one failed and could lock the account out | round 10 |
| A callback with a wrong `state` — which any web page can send — **crashed the server** | round 13 |
| A machine without `xdg-open` **crashed the server** when asked to authorize | round 14 |
| "What was my heart rate on January 1st" returned nothing, and blamed Oura | round 3 |
| Sample data reached a model with nothing saying whose it was | rounds 1–2 |
| An occupied port reported in 2 ms and then hung for five minutes | round 15 |
| A lone carriage return shifted every CSV column after it | round 8 |
| A recovered rate limit left no trace, so the next query walked into the ceiling | round 1 |
| A 403 said "Forbidden" while the package knew exactly which scope was missing | round 9 |
| `fields="day,score"` — the likeliest mistake here — answered with a validator dump | round 2 |
| `continue_from` handed back a token no parameter accepts | round 6 |
| Cold-start errors advised deleting a file the person had no permission to delete | round 11 |
| The "no credentials" message assumed a terminal the `.mcpb` user doesn't have | round 12 |
| Four dead vocabularies in the docs: flags, response keys, parameters, return values | rounds 1, 3–5 |
| The handoff document sent the next reader to directories that don't exist | round 12 |

### What changed about how this is tested

Test count went from 124+35 to **215 Python + 87 TypeScript**, coverage from 78%
to 89% — but the counts are the least interesting part.

**`tools/mutate.py`** breaks each core guarantee on purpose and reports which
ones no test notices. It found two with nothing behind them in a repository that
already had 255 passing tests. *A green suite says the tests pass; it does not
say they would fail if the product broke.*

**`tests/test_public_surface.py`** pins every name a client can see. Four classes
of name had broken one at a time, each guard written after the fact and none
generalizing.

**The bundle verification** now completes a handshake, issues a real `tools/call`,
reads the resource, and runs under `--unhandled-rejections=strict` — so the next
floating promise fails the build instead of reaching someone mid-authorization.

### Three habits that produced most of the findings

1. **Test the claims the code makes about itself.** Comments saying "never",
   "always", "before", "atomic" are untested hypotheses. Checking them found two
   crashes.
2. **Sweep the class, don't chase the instance.** The same async hazard was hit
   twice by accident before being enumerated deliberately — and the sweep found a
   third.
3. **A surviving mutant is a question, not a verdict.** One survives correctly,
   because a `chmod` makes the line it targets redundant. Chasing the number
   would have added a test asserting something already guaranteed twice.

### What was NOT reviewed, and why

- **Anything needing a real Oura account.** The headline measurements — 1,231
  samples across 2 pages, 252,000 characters for 30 days of `daily_activity` —
  date from 9 August and were not re-measured. Re-checking them means handling
  someone's heart rate to verify a README, which is not a trade worth making.
  The arithmetic between them *is* now tested.
- **`end_datetime` inclusivity.** Still unmeasured; the code hedges toward losing
  one second rather than contaminating a day, and says so.
- **Cross-process credential races.** One process cannot lock against another.
  The recovery covers it; the limit is stated in the code.
- **Real Claude Desktop installation.** The bundle is verified by running it, not
  by installing it. Gatekeeper's behaviour on a downloaded `.mcpb` is unknown.

### What is Oscar's

1. **Install the `.mcpb`** and confirm macOS doesn't block it. Nothing here can
   test that.
2. **Submit to the Claude extension directory** — a Google Form behind a sign-in.
   `SUBMISSION.md` has every answer written out.
3. **Decide on 0.3.2.** It is unreleased and unlabelled, and carries sixteen
   rounds of fixes including three that crash or lock out. Publishing is
   `git tag v0.3.2 && git push origin v0.3.2`.
4. **The two third-party filings** — `awesome-mcp-servers` PR #11833 and mcp.so
   issue #3503 — are open and awaiting his call on whether they stay.

## The Fable wave — 11 August 2026

Three agents in parallel on separate ground: behaviour bugs, tests without
teeth, and unexploited capability. Every finding below was re-verified here
before being acted on; agent reports are leads, not conclusions.

### Wrong answers that looked right

**An impossible date became a confident «no data».** `2026-02-29` — 2026 is not
a leap year, and a model asking for February 29th is not rare. TypeScript's
`Date.UTC` **rolls over** instead of failing: the window was built around March
1st, the trim then discarded every record because none was stamped 2026-02-29,
and the answer was `n: 0` with *"the query succeeded; Oura has no records in that
range"*. Every word false. `2026-13-01` became **December**.

Python passed it through and let Oura's 422 explain — defensible, and it spent a
round trip to say what is knowable offline. Both refuse now, with the same
sentence, before anything reaches the network. A real leap day still works.

**`latest=true` silently discarded the dates.** «My most recent heart rate on
July 3rd» sent `?latest=true` and answered with the most recent sample *ever*,
presented as an answer to the dated question, with no warning key. That is the
family this package refuses `latest` on seventeen collections for, committed by
the parameter that refusal was about. The combination is now a refusal that says
which half to drop.

### Four divergences between the halves

| | |
|---|---|
| The handshake reported **0.3.0** while everything else said 0.3.2 | the version is read from `package.json` now |
| `rate_limited` printed **milliseconds with an `s`** — «waiting 1000s» for a one-second pause | the old test used `Retry-After: 0`, where the bug is invisible |
| The size warning summed **values only**, undercounting by ~2× | both count the record, with the separators that actually travel |
| «Today» was computed in **UTC** | anyone west of it in the evening lost the "the ring hasn't synced" explanation |

And a fifth, from Python: `Retry-After: -1` reached `time.sleep(-1)` and died
with a raw `ValueError` the tool handler doesn't catch.

**`tests/test_parity.py`** now asks both implementations the same question and
compares — size warning, CSV escaping, date shifting, impossible dates, and
which day a record belongs to. Differential testing has been the highest-yield
technique in this repository and it had never been automated.

### A fifth vocabulary

The `collection` parameter's **description** read «Nombre exacto. Ver
`oura_collections`.» — sent to every client in `tools/list`, in both halves.
`test_public_surface.py` pins names; descriptions were the class nobody had
thought of. Four vocabularies broke one at a time in rounds 1–5, each guard
written after the fact; this is the fifth, found by asking what else a client
can see.

### Six guarantees that had no teeth

A mutation sweep beyond what `tools/mutate.py` knew found six behaviours no test
would have noticed breaking — including the actionable half of the 401 message
(the tests asserted "says 401" and "doesn't say scope", which the generic
fallback also satisfies), the missing-scope reason on an *empty* response, and
`OURA_SANDBOX=0` in TypeScript, where removing the normalization silently serves
sample data to someone trying to turn it **off**.

All six now have tests, and all eleven new mutations are in `tools/mutate.py`.

### Field intelligence: Oura runs two portals and two token endpoints

Oscar forwarded release notes from an unrelated Home Assistant Oura integration,
reporting that applications registered on the newer `developer.ouraring.com`
**fail every token refresh** against the legacy
`https://api.ouraring.com/oauth/token` with `400 invalid_request` — all their
endpoints failing at once, on every update cycle.

This repository used that same legacy endpoint, so the same bug was here.

**Verified before acting on it**, because a third party's release notes are a
lead and not a conclusion. Probed 12 August 2026: both portals answer 200, and
both token endpoints are live and speak OAuth2. Bogus credentials get:

    api.ouraring.com/oauth/token       400  {"error":"invalid_client",
                                             "error_description":"Invalid client_id."}
    moi.ouraring.com/oauth/v2/ext/…    401  {"error":"invalid_client"}

That comparison is the one thing the release notes don't contain, and it changed
the design. Their fallback retries on any 400 and lets the second endpoint's
error propagate. **A 400 is also what a genuinely mistyped client ID produces** —
and the legacy endpoint answers that with «Invalid client_id.» while the new one
answers a bare `invalid_client`. Retrying must not cost someone the sentence that
tells them what they typed wrong.

So: try legacy, on a 400 try the new one, and **if both reject, the legacy error
is what propagates**. On success the choice sticks for the process, because
paying a doubled request on every refresh to re-learn the same answer is waste.
A 401 or a 5xx says nothing about which portal an app belongs to and is never
retried.

Put in `_post` rather than in the refresh path alone, so the initial code
exchange is covered too — the reporting project fixed only refresh.

**What is NOT verified, and is stated in the code:** that the new endpoint
accepts a new-portal application. That needs an application registered on that
portal, which this repository does not have. What is verified is that the
endpoint exists, speaks OAuth2, that the fallback fires, that it sticks, and that
the legacy error survives it.

The severity is worth naming: without this, someone who registers today gets a
server that works **exactly once** — until the first access token expires, an
hour later — and then fails forever, with an error that names neither the cause
nor the fix.

### Checked and deliberately not adopted

**Argument completion** (`completion/complete`). `oura_query`'s `collection`
takes exactly 19 valid values and a model has to know them or call
`oura_collections` first, so autocomplete looked like an obvious win. It isn't
available: the protocol scopes completions to prompt arguments and resource
template arguments, never tool arguments. Verified against the SDK's own types.

## Cutting 0.3.3 found four more bugs than it shipped to fix — 17–19 August 2026

0.3.3 was supposed to ship one thing: the CSV lone-carriage-return fix, pinned
in TypeScript in 0.3.2 but only reported pinned — Python's half was still the
stdlib's own `csv.writer`, which quotes `\r` only from CPython 3.11 on, so the
same test read the file back with the writer that wrote it and passed on 3.13
while failing on the 3.10 job the repo requires. Six runs, red, since 11 August.

Fixing it surfaced that the mechanism meant to catch exactly this kind of thing
had never run.

### The suite that had never run once

`tests/test_parity.py` — the file that itself calls differential testing the
highest-yield technique here — skips itself without Node and a compiled
`ts/dist`. No workflow installed either. So the `16 skipped` that every job
reported on every push, since the file was written, was not a handful of edge
cases: it was the entire suite. The TypeScript half had no CI at all — 108
vitest tests, unexecuted, in the implementation that ships as the `.mcpb` the
README recommends first.

Both gaps are closed the same way: Node 22 and a `ts/dist` build now run
alongside the Python matrix, on **both** 3.10 and 3.13 on purpose — the
carriage-return divergence existed only on one of them — and TypeScript gets its
own job. Result on this release: **254 passed, 0 skipped**, on both
interpreters, plus **108 passed** in TypeScript.

### Ten places declare the version; six were pinned

| Declaration | Said | Should have said |
|---|---|---|
| `ts/package-lock.json` (root + `packages[""]`) | **0.3.0** | 0.3.2 |
| `oura_mcp.__version__` | **0.1.0** | 0.3.2 |
| `marketplace.json` `metadata.version` | 0.3.2 (agreed, unguarded) | — |

Both wrong copies share a cause: nobody reads them. Nobody hand-edits a
lockfile, and `npm ci` is the only consumer; and `import oura_mcp;
oura_mcp.__version__` is the conventional way to ask a Python package what it
is, which makes it the one number a curious user is likeliest to read and the
one nothing here ever did. This is the third and fourth arrival of a bug this
repository had already fixed twice — the handshake announced 0.1.0 at 0.2.0,
then TypeScript's `VERSION` announced 0.3.0 at 0.3.2.

Both are read now, never typed — `importlib.metadata`, mirroring
`package.json` — and the coherence test, which said it pinned six places and
covered four of them by accident, now pins and states all ten. The
`__version__` guard asserts *no literal version is assigned* rather than a
digit, so it can't go stale the way the thing it guards did — checked both
ways: it flags `= "0.1.0"`, it lets `"unknown"` (the no-package-installed
fallback) pass, and it would have caught the 0.3.0 lockfile.

### The one-click bundle could not be built anywhere but one laptop

`ts/build-mcpb.sh` calls `npx mcpb pack`, and `npx` resolves package names, not
binary names — the package is `@anthropic-ai/mcpb`; a package literally named
`mcpb` 404s on the registry. So the command only ever worked on the one machine
that already had it installed globally, and died everywhere else with an error
naming a package this repository never intended to install. It had built for
three releases and broken on the first laptop that hadn't installed the tool by
hand — the `.mcpb` is attached to every release manually, and `Publish` doesn't
build it, so nothing had ever exercised this path but that one machine.

Fixed by naming the real package, pinned to an exact version rather than a
floating major (a minor is still free to change which files a bundle contains,
which a release should not discover mid-cut).

A second bug turned up reviewing the first fix: the script's own verification
step — which unpacks the bundle and runs a real handshake — sat inside a
pipeline under `set -euo pipefail`. A bundle that fails to start took the whole
script down on that line, before the three checks written for exactly that case
could print anything. The build had a mode that failed in total silence, in the
one scenario its own diagnostics exist for — which the file's opening comment
already names as the failure this repository is about. Reproduced by pointing
the check at a bundle that cannot start (silence, before; the intended message
plus Node's real error, after), then fixed with `|| true` on the pipeline,
since the `grep` checks after it already decide pass or fail.

Neither bug was the kind a reader catches by inspection — both are "this only
breaks on a machine I don't have." A fourth job, `Bundle`, now builds and
verifies the `.mcpb` on every push and PR, on a runner that starts as clean as
the laptop that first broke it: 2149 files packed, handshake completed, sandbox
data confirmed to announce itself, `oura://collections` answering.

### One process lesson, for free

The CSV fix and the CI-parity work were two stacked pull requests — the second
based on the first's branch rather than on `main`, so GitHub could retarget it
once the first merged. It didn't: this repository has `deleteBranchOnMerge:
false`, and GitHub only retargets a stacked PR when its base branch is deleted.
Both PRs showed **MERGED** on GitHub; `main` had only the first one. Re-landed
by cherry-picking the rebased commit onto a fresh branch off `main` rather than
merging the stale one, which would have duplicated a commit `main` already had.
Worth knowing before stacking PRs here again.

### Result

`v0.3.3` is the first tag since `v0.3.1` where `Publish` went green —
`v0.3.2`'s tag push had failed with `not in gzip format` fetching the MCP
publisher binary, fixed on `main` but never exercised by an actual release
until this one. PyPI carries `mcp-oura==0.3.3` as latest; the MCP registry
entry for `io.github.proscar87/oura-mcp` is marked `isLatest`; the GitHub
Release carries the rebuilt, re-verified `.mcpb`.

## Sixty near-identical repos later, three competitors did what we declined — 31 August 2026

Prompted by a usage check that found nothing: zero GitHub stars, zero `.mcpb`
downloads across all four releases, one page view in fourteen days. Before
spending effort on features, worth confirming the gap is distribution and not
something the field has since solved better. It hadn't — mostly — but three
projects are worth reading closely.

### The field commoditized

A search for "oura mcp" alone — not "oura ring" — now returns **60+ repositories**,
almost all 0–1 stars, most created in the three weeks since the original scan.
The category went from crowded to disposable: dozens of one-weekend personal
servers, indistinguishable by star count because nobody has any.

The names that mattered on 9 August mostly didn't move. `Th0rgal/open_oura`
grew 475★ → **502★** and is **still unlicensed**. `daveremy/oura-mcp` hasn't
pushed since 4 August. `davidmosiah/oura-mcp` keeps committing on GitHub (29
August) without republishing to the MCP registry, which still shows 0.4.6 —
a reminder that registry version numbers lag real activity and aren't a
freshness signal on their own.

### Three that solved a problem we left open

**`loganmurphy/oura-mcp-server`** (2★) built the door this roadmap declined —
a genuine **remote connector**, on Cloudflare Workers, tested against
Claude web, desktop, and mobile via `claude.ai/settings/connectors`. It also
answers the caching question this file left conditional: a D1 cache keyed per
day, tiered TTL (5m today / 6h yesterday / 24h older), fetching only the
missing range on a partial hit, and **never caching an empty response** —
exactly the one invariant this roadmap required before caching could land.
Concrete prior art, not just an idea.

**`Rajskij/oura-mcp`** (1★, committed the day this was written) is the
closest thing to a mirror of this project's own strategy: `.mcpb`,
double-click, and a demo mode that works with **zero setup, no Oura account**
— which this server already does too, and says so in the same place in its
own README (the Install section, not a footnote). Not a gap; cross-validation
that the install-first bet was the right one. What it has and we don't: a
Docker image on `ghcr.io`, and a README that demonstrates the multi-language
claim in Russian rather than just asserting it.

**`shimabukuromeg/oura-mcp-go`** (0★, new, Go) ships `get_morning_context` —
one call returning last night's sleep, today's readiness, the delta against a
7-day average, and what's missing. It's aggregation, not interpretation, so it
doesn't cross the line this project draws against analysis — but it does cost
a tool, in a project whose stated differentiator is **three tools, not
twelve**.

### What matching any of this would cost, and the one real tension

The remote connector and the caching are separable. Caching is safe to take
outright: this server is single-user and local, so the rule is simpler than
loganmurphy's tiered TTL — **a day that has already closed never changes and
can be cached forever; today is never cached**, because the ring can still
resync. That alone satisfies both conditions this roadmap already required.
The remote connector's liability — hosting someone else's health data — is
avoidable by shipping it **self-hostable** (a Worker script or a Docker image
the user deploys) rather than as a service we run, which gets the
no-terminal, works-on-mobile win without the multi-tenant exposure. The Docker
image is cheap regardless of the other two.

**DECIDED 10 September 2026: built, as `oura_today`, composing and not
aggregating. See the entry above.** The original reasoning follows.

`get_morning_context` is the one with a real trade rather than a checklist
item: it would work by composing data the existing tools already return, so
it costs no new analysis — but it does cost the **three tools** figure, the
one differentiator in this field with an editorial stance behind it. Whether
that's worth spending is a product-identity call, not an engineering one, and
belongs with whoever owns that claim — not decided here.

## The 115-star repo we never counted, and the download number nobody checked — 6 September 2026

Six days after the last rescan, a re-measurement. Two of the numbers this
roadmap has been reasoning from were wrong, and both are measurement gaps
rather than errors of judgement: one metric was never collected, and one
liveness filter hid the second-largest project in the field.

### The zero-usage premise rested on three numbers, and PyPI was not one of them

The 31 August entry opens on "zero GitHub stars, zero `.mcpb` downloads across
all four releases, one page view in fourteen days" and reasons from there that
the gap is distribution. Two of those three still hold. The package index was
never checked. Measured 6 September, over a window that happens to be the
package's entire life — `0.1.0` was uploaded 9 August:

| | |
|---|---|
| PyPI downloads, mirrors excluded | **950** |
| PyPI downloads, mirrors included | 3,347 |
| GitHub clones, 14 days | 211 from 49 uniques |
| GitHub page views, 14 days | **0** |
| `.mcpb` downloads, all releases | 1 |
| Stars / forks / watchers | 0 / 0 / 0 |

**This is not evidence of users, and it should not be written up as if it
were.** Zero page views alongside 211 clones is machine traffic by definition,
and the machines that clone also install. `without_mirrors` strips
bandersnatch-style mirrors and nothing else: it does not strip Glama or
Smithery, both of which score servers by running the documented install
command, which for this one is `uvx --from mcp-oura`. The README carries a live
Glama badge, so that path is not hypothetical.

Our own CI was ruled out and came back clean — `ci.yml`, `drift.yml` and
`publish.yml` all install `-e .` from the checkout and never the published
package.

What the breakdown does and does not support:

| Python reported | downloads | System reported | downloads |
|---|---|---|---|
| **none** | **750** | **none** | **750** |
| 3.12 | 90 | Linux | 172 |
| 3.11 | 33 | Darwin | 28 |
| 3.10 | 28 | | |
| 3.13 | 23 | | |
| 3.14 | 18 | | |
| 3.9 | 8 | | |

**79% report no interpreter and no operating system at all**, which is the
signature of something that is not pip. The remaining 200 are the interesting
part: a single indexer or one CI matrix collapses onto one pinned version and
Linux, and this does not — it spreads across six minor versions and two
operating systems, with 28 on macOS and 8 on a 3.9 that cannot satisfy
`requires-python = ">=3.10"` and would fail at resolution.

The honest reading is that usage is **not literally zero, and nothing here
confirms a human**. It does not overturn the distribution diagnosis. It does
mean "nobody is using it" was asserted from three numbers when a fourth was one
HTTP request away, and that is the part worth not repeating.

### Three repos rank above every tracked name but one, and none were counted

| stars | repo | last push | in this file |
|---|---|---|---|
| 513 | `Th0rgal/open_oura` | 31 Aug 2026 | tracked |
| **115** | `YuzeHao2023/MCP-oura` | 4 May 2026 | **never** |
| **51** | `elizabethtrykin/oura-mcp` | 16 Mar 2025 | **never** |
| **38** | `tomekkorbak/oura-mcp-server` | 27 Feb 2025 | **never** |
| 27 | `mitchhankins01/oura-ring-mcp` | 8 Feb 2026 | registry only |

A liveness filter explains the omission and is a defensible thing to have done:
all three are four months cold or worse, and two have not been touched since
early 2025. The scans were looking for competitors that could still move. But
"nobody in this category has any stars" was the premise underneath *the
category commoditized* three weeks ago, and it was measured against a
population these three had already been filtered out of.

### A copy of a dead repo out-stars its source three to one, in three languages

`YuzeHao2023/MCP-oura` is **not a GitHub fork** — the API reports `fork=false`
with no parent and no source. It is a hard copy of `tomekkorbak/oura-mcp-server`,
and it still carries the original's badges: the CI badge points at
`tomekkorbak/oura-mcp-server/workflows`, the PyPI badge at the
`oura-mcp-server` project. Neither is the copy's own.

It has **115 stars against its source's 38**. Both were last touched over a
year and four months apart respectively, so neither is winning on maintenance.
The visible difference is that the copy ships its README in English, 简体中文
and 한국어, links all three from a table at the top, and has an open issue
recruiting more translators.

**This is the second independent data point for the same lever.** The 31 August
entry noted `Rajskij/oura-mcp` demonstrating the multi-language claim in Russian
rather than asserting it, and filed it as a nice-to-have in a list dominated by
caching and remote connectors. Two unrelated projects now suggest that
translated documentation moves stars in this field more reliably than any
engineering decision recorded in this file.

It stays correlation. Star counts have causes that a README does not explain,
and neither of these is a controlled comparison. But the cost of testing it is
translating a document that already exists, against a caching design that costs
a schema, an invalidation rule and a test matrix. **If distribution is the
diagnosis, this is the cheapest available prescription, and it is the only item
in the backlog with two measurements behind it.**

### The remote-connector precedent is four months cold

`loganmurphy/oura-mcp-server` **last pushed 30 April 2026**. The 31 August entry
presents its Cloudflare Worker and D1 cache as "concrete prior art, not just an
idea" without dating it, which reads considerably fresher than it is. The prior
art is still real and the caching invariant it validates still holds. What
changes is urgency: nobody is racing us to that door, and the one project that
walked through it stopped walking in April.

### The rest of the field, 31 August → 6 September

- **`Th0rgal/open_oura`**: 502 → **513 stars**, pushed 31 August, and **still
  unlicensed** at 79 forks. Three scans running.
- **Movement this week**: `Rajskij/oura-mcp` pushed 4 September and
  `davidmosiah/oura-mcp` pushed 1 September. They are the only two of the
  tracked set with commits in the last five days.
- **MCP registry**: **no new Oura entrant since the last scan.** The most recent
  is `io.github.AntVsl/oura-mcp` at 0.4.2 on 30 August. `io.github.davidmosiah/ouramcp`
  still reads 0.4.6 from 29 May while its GitHub repo commits into September,
  which is the registry-lag point from the last entry, now with a second
  confirmation.
- **Ours**: `io.github.proscar87/oura-mcp` 0.3.3, `active`, `isLatest` true. All
  ten version locations still agree.
- **Field size**: the repository search returns **104** today. Do not read this
  against the "60+" recorded on 31 August — the query is not the same
  measurement, and the delta is not evidence of growth.

### What this changes in the order

Nothing is removed. One thing moves up and one moves down.

**Up: translate the README.** Two data points, no new code, no new failure
mode, and it is testable — if stars do not move in a month, the hypothesis is
dead and cost almost nothing. Chinese and Korean are what the 115-star copy
ships; Spanish is free given who maintains this.

**Down: the remote connector.** The precedent has been static since April and
the liability analysis is unchanged. It stays on the list and stops being
urgent.

**Unchanged: caching**, which is still safe to take outright on the closed-day
rule, and **`get_morning_context`**, which is still a product-identity call
about the *three tools* figure and still not decided here.

## The bundle spoke Spanish to every model, and three guards said it didn't — 7 September 2026

Prompted by nothing more than checking that `SUBMISSION.md` was still accurate
before the form went out. It was, on all nine claims. What was not accurate was
the artifact the form points at.

### What the published bundle actually answers

Downloading the v0.3.3 `.mcpb` from the release, unpacking it and completing a
real handshake — not reading the source, running the thing a reviewer would
install — `tools/list` describes `start` and `end` as **«AAAA-MM-DD, o ISO 8601
con hora»**. Parameter descriptions are the only text a model reads before
deciding how to call a tool, and they are what Glama's tool-definition score is
computed against. The bundle has answered that way since the TypeScript port
landed.

Worse, and not a message at all: `ts/src/authorize.ts` returned the completed
OAuth result under a key named **`alcances_concedidos`**, where Python returns
`granted_scopes`. Two halves of the same product answering one call with
different field names, one of them in Spanish, and only the Python spelling
appears in the documentation.

Comparing the two implementations turned up two more that were not Spanish.
`fields` had quietly dropped `heartrate`; `format` had lost the whole reason to
prefer CSV. The half that ships in the bundle could give the advice and not the
grounds for it.

### The part worth keeping is why nothing caught it

Three tests exist for precisely this, and all three passed:

| guard | why it was blind |
|---|---|
| `test_no_parameter_description_is_in_spanish` | scans the right file with a regex that **does** match the string; none of its eight markers appear in it |
| `test_no_error_message_is_in_spanish` | lists four Python modules and three of TypeScript's four; the missing one held the Spanish |
| `test_no_dict_literal_returns_a_spanish_key` | reads no TypeScript at all, and compares keys for **equality** against a list that contains «alcances» |

And a fourth reason cutting across all of them: every extractor matched
*quoted* keys. TypeScript object literals do not quote theirs, so **every
object TypeScript returns was invisible to every guard in the file.**

This is the same shape as the bundle check that reported nothing in the one
case it was written for, and as the CSV test that read the file back with the
same stdlib that wrote it. A guard built from the last incident knows the last
incident's vocabulary. Each of these was written after a real bug, each was
correct about that bug, and each was useless against the next one.

**The replacement carries no vocabulary.** Two tests now compare the two
implementations directly: every `oura_query` parameter must be described
identically in both, and the OAuth result must carry the same keys in both.
There is no marker list to fall behind and no file list to forget an entry.
The old lists stay as a cheap net with the gaps filled, but they are no longer
what the invariant rests on.

### What it costs, and what it blocks

The fix is source-only. **The published bundle still carries all of it**, and
`SUBMISSION.md` points the form at `releases/latest`, so sending the form today
hands a reviewer the Spanish version. 0.3.4 has to be cut first. That is the
whole of the new dependency: not more work, just an ordering nobody had written
down.

`granted_scopes` is a rename in the TypeScript authorize result. It aligns the
bundle to what Python has always returned and what the docs describe, so it
removes a third spelling rather than adding one — but it is a rename, and the
CHANGELOG says so.

### One more, from the same pass

Writing the first version of the description guard reproduced the exact failure
this repository already has a commit titled for. Reading `Field(description=)`
only at the top level of an annotation saw seven parameters on 3.13 and three
on 3.10, where `get_type_hints` still re-wraps anything defaulting to `None`.
Green locally, red in CI. It recurses now and a second test pins the 3.10 shape
by hand — but the interpreter floor claimed another one, in the very test
written to stop a divergence between two implementations.

## Caching, taken outright, and the bug the other language found — 7 September 2026

The 31 August scan said caching was «safe to take outright» on the closed-day
rule. It was. What it did not say, because nobody had looked, is that the rule
has a constraint that decides the design before performance does.

### The constraint is a promise already made

`SUBMISSION.md` states that health data is never written to disk, and the README
says the same. `loganmurphy/oura-mcp-server`'s D1 cache is right for a Worker
serving many people; here it would make two published claims false in exchange
for a speed-up nobody has asked for, on a server whose entire argument is that
its answers can be trusted about themselves. **In memory, dying with the
process.** An MCP server is one process per session, so a session that asks
about the same week four times pays for it once — which is the case that
actually happens.

### The rule needed no tuning, only refusals

A day that has ended cannot gain records; today can. That is the whole policy,
and it beats the tiered TTL not because it is faster but because there is no
window in which it is wrong. What took thought was what to REFUSE:

| refused | because |
|---|---|
| an empty answer | nothing tells «no data» from «the ring hadn't synced», and holding the second makes a temporary gap permanent |
| a range reaching today | the ring syncs whenever it likes |
| `latest` | asks about now; no range that can close |
| a truncated or cycled answer | incomplete by its own admission |

The first is the one the previous entry already required, and it is the only one
that is not obvious. It is also the only one whose absence would produce a wrong
answer that looks exactly like a right one.

Every hit carries `cached`. Not politeness: a response that does not say how it
was produced is the failure this whole package refuses, and «why was that
instant?» must be answerable from the response. `rate_limited` is deliberately
not replayed, because it describes a request that did not happen on a hit.

### The other language found the bug

Implemented in Python first, then TypeScript. The TypeScript suite failed on its
first run for a reason that had nothing to do with TypeScript: `fields_split`
records how the CALLER phrased the request, `asFields` normalizes `"day,score"`
and `["day","score"]` to the same list, and the key did not distinguish them —
so a caller who sent a proper list was told its list had been split from a
string.

**Python had the identical hole and no test that happened to make both calls.**
It would have shipped. Writing the same thing twice is usually filed as a cost;
this is the second time this month it has been the thing that caught the defect,
after the parameter descriptions. Worth stating plainly: the two
implementations are not redundancy, they are a differential, and the differential
is finding bugs neither suite finds alone.

### What it cost to believe it

Nine mutants across the two languages, all killed. `tools/mutate.py` — the tool
that exists precisely to answer «do these tests have teeth?» — was hard-coded to
`.venv/bin/python`, a dead symlink on this machine, so it died before running a
single mutant. A guard that cannot start is worse than no guard, because the
absence of output reads like nothing to report.

Four existing tests also began failing the moment the cache landed, each passing
alone and failing in sequence. That is what shared state does, and the fix is a
`conftest.py` clearing it between tests rather than each test remembering to.
One test was left with an explicit `cache_clear()` and a comment, because it
deliberately asks the same question twice with different data underneath —
which is the one thing the cache declares impossible.

### Still not done, and still first

None of this unblocks anything. The desktop-extension form remains the only item
that cannot be finished from here, and 0.3.5 will need cutting before it carries
`cached` to anyone.

## The three-tools figure, spent on purpose — 10 September 2026

The 31 August scan named `get_morning_context` the one item with a real trade
rather than a checklist entry, and closed by saying the decision «belongs with
whoever owns that claim — not decided here». It has now been decided: build it.
This entry records what was spent and what was explicitly not.

### What it cost

**The «three tools, not twelve» figure.** In a field of 104 repositories where
everyone else sits at 8–12 tools, that number was the only differentiator with
an editorial stance behind it rather than a feature list. It is now four, and
four is a worse number than three for exactly the reason three was worth
having.

It also cost nine places where the count was hardcoded, including a test named
`test_no_document_promises_four_tools` that asserted the opposite of what was
about to become true. That guard was correct for a year and would have passed
while every document said three — a guard defending a number rather than an
invariant. The replacement derives the count from the server and fails on any
document naming a different one, which is the version that survives the next
change.

### What it did not cost, and this was the whole design question

**The stance the figure stood for.** `shimabukuromeg/oura-mcp-go` returns a
delta against a 7-day average. This returns the seven days raw.

That is not fussiness. Three published statements say that an average computed
inside this server reaches the model as a number without its method: the
module docstring, `llms.txt`, and the long description in `SUBMISSION.md` that
is going into the directory form. A delta would have made all three false in
the same commit, and the measurement behind them has not changed — across nine
years of real data, **three out of four changes between consecutive
measurements fall inside the metric's own normal oscillation.** A server
handing over «your HRV is up 12%» without that context is manufacturing a
signal.

So the tool composes and does not aggregate. One call instead of four, which
is the actual value the competitor demonstrated; the arithmetic stays where
the method can be cited. Every response says `computed` out loud, because a
caller must be able to tell a composition from an analysis without reading the
source.

### The distinction worth keeping

A convenience tool is allowed here when it saves round trips and forbidden
when it saves thinking. `oura_today` is on the right side of that line by
construction rather than by promise, and there are three mutants and a test
that scans the whole response for the words «average», «delta» and «trend»
holding it there.

If a fifth tool is ever proposed, the question is not «is four already too
many» — that argument was lost today. It is whether the tool moves data or
draws a conclusion.

## Execution order — reprioritized 10 August 2026

Rewritten after reading the WHOOP ecosystem and counting the field. The old
order assumed getting listed was the finish line. It isn't.

### The number that reorders everything

**The MCP registry already carries ten Oura servers.** Measured directly against
the registry API on 10 August 2026:

| version | server |
|---------|--------|
| 1.16.0  | `ai.smithery/eliu243-oura-mcp-server` (listed three times) |
| 0.6.0   | ~~`ai.foura/mcp`~~ — not Oura: web scraping (see 8 October) |
| 0.4.6   | `io.github.davidmosiah/ouramcp` |
| 0.4.1   | `io.github.AntVsl/oura-mcp` |
| 0.3.0   | `io.github.proscar87/oura-mcp` ← this one |
| 0.2.13  | `io.github.YasuakiOmokawa/oura-mcp` |
| 0.2.0   | `io.github.jordanburke/oura-ring-mcp-server` |
| 0.1.4   | `io.github.mitchhankins01/oura-ring-mcp` |
| 0.1.1   | `link.smirnov/mcp-oura` |
| 1.0.0   | ~~`com.sendyouragent/readiness`~~ — not Oura: website readiness (see 8 October) |

*Corrected 8 October 2026:* two of these rows matched the search on the
substring and nothing else. The real count that day was eight Oura servers,
this one included. The conclusion below doesn't move.

Being in the registry sat near the top of the old list. It is **table stakes**:
everyone is there, several of them for longer and at higher version numbers. A
listing is the cost of entry, not a differentiator, and any plan whose payoff is
"we get listed" is a plan to be tenth.

What is scarce is the **Claude desktop extension directory** — a separate, much
smaller door, and the only one that ends in a double-click.

### 1. Attach the `.mcpb` to a GitHub release · **done, 10 August 2026**

The README sends people to a releases page that is **empty** — verified, zero
releases. The most visible install path in the most-read file leads nowhere.
Everything below is worth less than fixing a broken promise that is already in
front of people. Costs one command.

### 2. Make the first screen of the README say the difference · **done**

The ecosystem scan showed the differentiator is real and invisible.
`jonnyhaynes/whoop-mcp-server` ships `nextToken` **as a tool parameter** — the
model is expected to paginate — and someone comparing ten Oura servers has no
way to tell which ones do that. Ours explains it well below the fold.

The claim has to be the first thing read, and checkable in the time someone
spends choosing: *one local day of heart rate is 1,231 samples across 2 pages; a
client that doesn't paginate returns 81% of them and says nothing.* Measured,
quotable, and nobody else in the field publishes a number like it.

### 3. Submit to the Claude desktop extension directory · **blocked on Oscar**

Now genuinely the highest-leverage listing, precisely because the registry is
crowded and this door is not.

The submission is a Google Form behind a sign-in, so it needs Oscar's account.
Everything it asks for is written and ready; this is the only item on the
roadmap that cannot be finished from here.

### 4. `awesome-mcp-servers` and mcp.so · **awesome merged 15 September; mcp.so silent**

- `awesome-mcp-servers` (92k stars): PR
  [#11833](https://github.com/punkpeye/awesome-mcp-servers/pull/11833), filed
  under **Health & Wellness**, which had exactly one entry. Being second in the
  semantically right category beats being the third Oura server buried in a
  400-line Biology section — and their CONTRIBUTING.md fast-tracks agent PRs
  that say so in the title, so it does.
- mcp.so: submitted as [issue
  #3503](https://github.com/chatmcp/mcpso/issues/3503), which is the route their
  form actually feeds.
- glama.ai already indexes the repository — verified, no submission needed.

**Re-checked 7 September 2026, and «done» was the wrong word.** Filing is done;
being listed is not. The `awesome-mcp-servers` PR has been open for four weeks
against a queue of **3,343 open items**, and the list today carries three Oura
servers — `fouradata/mcp`, `Rajskij/oura-mcp`, `tomekkorbak/oura-mcp-server` —
none of them this one. `Rajskij` was merged on 22 July, before the queue looked
like this. The mcp.so issue has had no reply since 10 August.

The maintainer did answer the PR on 7 September asking for the Glama server to
be claimed, which Oscar did, so it is now waiting on a merge rather than on us. **It merged on 15 September**,
after a rebase: Health & Wellness had moved underneath it. mcp.so issue #3503
is still open with no reply as of 22 September.
But the lesson stands and it points at item 3: a channel whose throughput
depends on someone draining three thousand items is not a channel, and marking
it done on submission hid that for a month. The desktop-extension form is the
only listing route here that does not queue behind a stranger's backlog.

### What the release itself turned up

Shipping 1 and 2 produced 0.3.1 rather than a doc change, because writing the
README lead honestly meant reading what the code did, and it didn't match.

The lead now poses a test — *does it take `next_token`, a `cursor`, or a `limit`
as a tool parameter?* — and applies it to this server too. Checking that, it
turned out `continue_from` handed back Oura's opaque token while **no parameter
accepted one**. The response told the model to continue from a value it had
nowhere to put. It is now the last day reached, which works with `start`.

And eight retired Spanish key names were still documented — `campos_ignorados`,
`ciclo_de_paginacion`, `descartados_fuera_de_rango`, `respuesta_grande`. Worse
than the dead CLI flags found earlier: a flag fails loudly, while a key that
never arrives just looks like the condition never happened.

Both were found by writing a claim aimed at strangers and then checking whether
it was true. That is worth more than the marketing.

### Settled — removed from the roadmap, not deferred

**Embedding OAuth app credentials.** Every WHOOP server examined makes the user
register their own application. That is what this category looks like when the
vendor requires registered apps. It was the last piece of install friction and
it is not ours to remove. What remains is keeping that one step short and
impossible to get wrong, which the manifest already does by spelling out the
trailing slash.

**More tools, and server-side analysis.** `thebriangao/totem` runs 47 tools and
still computes no trends, averages or correlations. Tool count was never what
forces analysis into a server, so growing ours wouldn't threaten the line we
drew — and wouldn't help either. Three tools stay. *(They became five: `oura_today`
in 0.3.5, and `oura_compare` on 23 September — the second by a deliberate
reversal, recorded at the end.)*

**Chasing stars.** The most-starred WHOOP repository (`OpenStrap/edge`, 427
stars) is about using the hardware *without a subscription*. Oura doesn't
paywall its API, so there is no equivalent lever here. The attention in this
category is for escaping a fee; mistaking it for interest in MCP servers would
send us building the wrong thing.

---

## Re-scan — 22 September 2026

Prompted by asking plainly: does any competitor leave us out, is anyone using
this, is there anything new, is anything broken?

**Broken: yes, one, and it shipped as 0.3.6.** Oura began granting scopes as
`extapi:daily` rather than `daily`, and both implementations compared them raw,
so every empty day told OAuth users to re-authorize a scope they had. Found by
reading a competitor's issue tracker (davidmosiah/oura-mcp#11), not by our
drift check — which watches collections, not the token endpoint. That is the
gap worth remembering: **the drift check covers the data surface and nothing of
the auth surface.**

**New in the API: almost nothing.** Spec 1.37 → 1.40 adds and removes no path,
parameter or schema. The OAuth block renamed `spo2Daily` to `spo2` (the name
already requested here) and added `heart_health`, which no collection in the
spec is documented as needing. Not requested until one is — but if
`daily_cardiovascular_age` or `vO2_max` ever answer 403 to an OAuth user, this
is the first suspect: its name fits them, and nothing here has verified it.
Same for `daily_stress`: another server says Oura's app form lists `stress` as
its own permission, while `SCOPE_OF` maps it to `daily`. If that is true the
cost is a missed diagnosis (an empty stress day stays silent about scopes),
not a false one. Unverified.

**Usage, measured:** 0 stars, 0 forks, 0 outside issues or PRs; 439 PyPI
downloads in the last month (mirrors included), 17 unique visitors in 14 days,
2 downloads of the 0.3.5 `.mcpb`. For scale, `@daveremy/oura-mcp` does ~11k a
month on npm. Distribution, not code, is the constraint — which keeps item 3,
the desktop-extension form, at the top.

**The field since 9 August:**

- Paginating to the end is now common (sumedhkhodke, gjlumsden, ktortti), so
  it no longer differentiates on its own. Silent caps remain common too:
  `Rajskij` stops at 5 pages with no flag, and `BrianVia` hands `next_token` to
  the model. What is still ours alone is the combination — a loud `truncated`,
  the inclusive `end_date` per collection, the `workout` UTC skew, `latest`
  passed through, and no analysis server-side.
- `benngermin/oura-mcp`, cited above as the resumable-cursor reference, is gone
  (404).
- No official Oura MCP server, and no official Oura connector in Claude or
  ChatGPT.

**What others ship that we don't, and the verdict on each:**

| Feature | Who | Verdict |
|---|---|---|
| Remote HTTP, for ChatGPT and claude.ai web | Rajskij, sumedhkhodke, BrianVia, hosted paid services | **Built, 23 September:** `ts/worker`, self-deployed on each person's Cloudflare account — never a hosted service of ours. See below |
| Persistent local store / CSV export | FelixWag, ktortti | Maybe. Only under the caching rule: never stale in silence, and the README's «never written to disk» would have to change first |
| Trends, correlations, period comparison | FelixWag, sumedhkhodke, ktortti | No — see *What is NOT on the roadmap* |
| Webhooks | sumedhkhodke | No — breaks the local model |
| User annotations (a write path) | FelixWag | No — this server reads Oura, it does not keep a second diary |
| Refresh token shared across processes | ktortti | Already done here: the lock plus cross-process recovery |

---

## Remote, self-deployed — 23 September 2026

Oscar chose the self-deployed Worker over a hosted service, and to build the
analysis layer on top of it (next section, once it exists).

**What made it possible without breaking Door B's reasoning.** Custom
connectors in claude.ai take any URL on any plan, and ChatGPT's developer mode
does the same. Only a *listed* connector needs a Team organization and a hosted
service. A Worker each person deploys on their own account is neither: nobody
holds anyone else's tokens.

**What the core got wrong for a multi-request process, found before any Worker
code existed:** the cache was keyed without the asker's identity; the token
came only from this machine; and «today» was the process's zone — UTC in a
Worker, which would have held the person's today as a closed day forever.
All three fixed in the core, each with a test that failed first.

**Three attacks the auth layer is shaped around** — confused deputy, a forged
approval, a spliced callback — are documented where they are guarded,
`ts/worker/src/authorize.ts`, and each is exercised: the forged approvals in
workerd by `tests/e2e.sh`, the rest against a fake Oura by the unit suite,
which was mutation-checked (removing each guard fails a test).

**A choice the library's own examples make the other way.** The OAuth provider
can keep upstream tokens in each grant and refresh them from its hook. With
Oura's single-use refresh token and KV's lack of transactions, two clients
refreshing together would lock the owner out. One Durable Object holds them
instead.

**Not verified: a real deployment, a real Oura login, and claude.ai or ChatGPT
completing the connection.** The branch ships as a PR, not a release, until
Oscar has done it once. *(8 October: it was merged and released in 0.4.0,
marked experimental in the README; the real deployment is still pending.)*

---

## Analysis, with its method — 23 September 2026

Oscar asked for trends, correlations and analysis. The objection that kept them
out still holds, so the rule was changed rather than dropped: **an analysis
tool ships only if the method travels with the number, and a simulation in the
test suite holds it to its error rate.** Written into AGENTS.md as the rule for
whatever comes next.

**`oura_compare` is the first, and the simulations chose its method.**

| How the noise band was estimated | False alarms at ρ=0.65 |
|---|---|
| Textbook: independent days | 34–38% |
| Autocorrelation from the two periods, t | 11–21% |
| …with Kendall's bias correction | 7–14% |
| **Autocorrelation from the person's preceding 120 days, t** | **about 5%** (measured up to 5.7%) |

With too little history (under 60 days) or too few days in a period (under 7)
it answers `cannot_tell` rather than guess. Its power is low when the metric is
strongly autocorrelated and the periods are short — which is why every answer
says a real change smaller than the band would be missed more often than seen.

**Found after the first push, by review:** real rings have gaps, and the lag-1
estimate summed over the pairs that survived but divided by every value, so ρ
shrank with the missing days and false alarms crept back (8.7% at 30% missing).
Each sum is now over its own count, the history needs 20 consecutive pairs,
and a simulated null with 25–30% of days missing holds it. A weekly pattern
with uneven weekday mixes turned out to make the method more cautious, not
less (0.2–3.8%), so it got a guard test rather than a rule.

**One parity trap found before it shipped:** Python rounds ties to even and
JavaScript's `toFixed` away from zero, so the mean of sixteen whole numbers
ending in .0625 would print differently per install. Python now copies
JavaScript, and a parity case with exactly that tie fails if it stops.

**Then correlation (`oura_relate`)**, which had more ways to lie — built the
same day, see the next section:

- a shared weekly pattern correlates any two series;
- a shared trend does too, which differencing removes and weekday means don't;
- differenced noise is negatively autocorrelated, so n_eff must be estimated,
  not assumed;
- testing several lags is several tests;
- and Oura's day convention decides which night follows which day.

Each gets a simulated null in the suite before the tool exists.

### `oura_relate`, built the same day

Each trap got a simulated null before the tool existed. False alarms at 95% on
unrelated metrics, with each safeguard removed from the full method:

| Removed | False alarms | The null that exposes it |
|---|---|---|
| Weekday means | 41–93% | both metrics higher on weekends |
| Differencing | 58% | both drifting over months |
| Bartlett's correction | up to 12% | differenced noise is anti-correlated |
| Cost of the 14 weekday means | up to 13% | short windows |
| **Nothing — the full method** | **about 5%** (measured up to 5.2%) | all of the above, and 30% of days missing |

What it gives up for that: it needs about three months, longer with gaps (180
days with 30% of days missing answers about nine times in ten; 90 days, only
between one time in twenty and three in ten), and with a modest real effect three months catch it about nine times
in ten. It measures whether **day-to-day changes** move together — not levels,
not cause. Differencing makes a real relation at one lag show up, reversed, at
the neighbouring lags, which the response says; the lag is one per call, and
`first_pair` shows the alignment so Oura's «sleep is filed under the morning»
convention cannot silently flip it.

One mutation survived the nulls: differencing across a missing day adds noise
but no bias, so no null could see it. A unit test guards it instead.

**Trends are still not built.** A slope over autocorrelated days is the easiest
signal of all to manufacture, and no method here has survived the same test
yet.

---

## The drift check covers the auth surface — 28 September 2026

The gap recorded on 22 September, closed. `tools/check_drift.py` now also
compares the spec's OAuth scopes with the ones requested, in both directions
(a rename like `spo2Daily` → `spo2` fails the run), checks that every offered
scope survives the `extapi:` prefix, and — the day Oura starts declaring scopes
per collection, which it does not yet — checks `SCOPE_OF` against them. That
last one is what would settle the open `heart_health` and `stress` questions
without an account.

**And a fingerprint of the whole spec**, committed as
`tools/spec_fingerprint.json`: every route and its parameters, every schema's
fields and enum values, and the scopes. Written because Oura DELETES
superseded specs — 1.37 and 1.40 both answer 404 now, so what 1.41 changed can
no longer be known. From here on, any change a client could depend on fails
the weekly job until someone reads it and updates the file.

Spec 1.41 was current on the day it was written. One thing in it to watch: the
webhook data-type enum already lists `meal`, with no `/v2/usercollection/meal`
route yet. The fingerprint will flag the route the week it appears.
*(Spec 1.42, seen 19 October: `meal` left the enum again, still with no route.
Nothing here used it. The fingerprint now records 1.42.)*
*(Spec 1.44, seen 21 December: `daily_cardiovascular_age` records gain a
`version` field, `v1` or `v2`. The server returns records as Oura sends them,
so the field reaches the client with no code change. Nothing here reads
`version` itself, but `oura_compare` and `oura_relate` do read the values whose
meaning it qualifies (`daily_cardiovascular_age` is in `DAILY`), and they do not
split by it: if `v2` changes how the age is estimated, a window that spans the
switch is treated as one series. Not measured; the spec does not say what
changed. The fingerprint now records 1.44.)*

Still not covered: the token endpoint's actual response format. That needs a
real grant, which CI will never have — the `extapi:` prefix was only ever in a
response, never in the spec.

---

## Re-scan — 8 October 2026

**The registry count was wrong from the start.** A `search=oura` on the
registry matches substrings, and two entries in the 10 August table are not
Oura at all: `ai.foura/mcp` is a web-scraping service and
`com.sendyouragent/readiness` scores websites for AI agents. Both are struck
through above. Today, checking each entry's description rather than its name,
there are **ten distinct Oura servers**, this one included, plus
`eliu243-oura-mcp-server` listed under three names. The rest of what the search
returns (`ourairports`, `authyouragent`, `ownyourai`, …) is noise of the same
kind.

**Two new ones since 22 September:**

- **`io.usefulapi/oura`** (registry, 29 September). Hosted only, at
  `oura.usefulapi.io/mcp`: you paste your Oura credentials into their service.
  Free for 100 tool calls a month, then $9/month. One of hundreds of servers
  the same account generates from API specs (`codegen.mjs`); the Oura folder
  holds a README and a `server.json`, no source. The tools are generic
  (`oura_list_documents`, `oura_get_document`) plus three webhook **write**
  tools and three billing tools. It answers the same need as our `ts/worker`
  with the opposite trade: nothing to deploy, but a third party holds the
  health data and the token. That trade is what the 23 September entry chose
  not to make.
- **`osjayaprakash/oura-ring-python-mcp`** (PyPI and registry, created
  27 September; 176 downloads in its first month). The most careful newcomer
  so far: OAuth2 only, eleven typed tools, read-only annotations, an
  inclusive `end_date` (it asks Oura for one more day and trims by `day`),
  and pagination to the end with a **loud** stop at 50 pages, never a silent
  cap. Read from the code, not run: it pads only the end of the range, so the
  `workout` UTC skew measured on 9 August should still cost it an evening
  workout on the last requested day at negative UTC offsets, and a morning one
  on the first day at positive offsets. It covers nine day-keyed collections plus heart rate; no
  `fields`, no `latest`, no analysis, and ranges capped at 90 days.

**One thing to take from it:** it requests the `stress` scope, with the comment
«Resilience needs `stress`, which Oura's scope list omits». That is the second
server to say so (22 September noted the first). `SCOPE_OF` still maps
`daily_stress` and `daily_resilience` to `daily`. Still unverified here, and
still costs at most a missed diagnosis, but two independent servers making the
same claim is reason to put it first in line for the day a real grant is
available.

**Usage, measured today:**

| | 22 Sep | 8 Oct |
|---|---|---|
| PyPI `mcp-oura`, last month (mirrors included) | 439 | 745 (156 last week) |
| `.mcpb` downloads | 2 (0.3.5) | 7 (0.4.0), 11 across releases |
| GitHub page views, 14 days | 17 uniques | 8 views / 4 uniques |
| GitHub clones, 14 days | — | 299 / 109 uniques |
| Stars / forks / outside issues | 0 / 0 / 0 | 0 / 0 / 0 |
| `@daveremy/oura-mcp` on npm, last month | ~11k | 16,720 |

Clones outnumber visitors by two orders of magnitude, so most of the PyPI number
is still machines (see 6 September). The gap with `@daveremy` widened, to about
22×, on a repo with 4 stars — npm is where the volume is, and the TypeScript
port that would publish there already exists. Stars still track age, not
quality: `YuzeHao2023/MCP-oura` leads with 116 and has not been pushed since
May.

**The conclusion from 22 September holds and got sharper:** the code is ahead
and distribution is the constraint. The desktop-extension form is still the
highest-leverage item and still waits on Oscar. Publishing the TS build to npm
is the second.

---

## Trends, measured and declined — 8 October 2026

Oscar asked for trends on 23 September; the 23 September entry left them
unbuilt because no slope method had survived the simulations yet. Before
building one, a narrower question: **does a trend test catch a real, steady
drift more often than `oura_compare` already does** when the model compares
the first half of the window with the second? If not, a seventh tool adds a
tool without adding an answer.

`tools/trend_study.py` answers it with the same null generators as
`test_compare.py` and `test_relate.py` (AR(1) from ρ=0 to 0.8, 30% missing
days, two weekday rhythms; 16 scenarios), the real `method.py`, 2,000 null and
1,000 power runs per cell, seeded. It reproduces to the digit in about 100 s.

**False alarms, worst and best scenario:**

| Days | Naive OLS | HAC (Newey–West) | OLS, effective n | Slope, history variance | Compare halves |
|---|---|---|---|---|---|
| 60 | 5–52% | 9–33% | 2.6–5.9% | 2.3–4.9% | 2.1–5.0% |
| 90 | 5–51% | 7–30% | 2.6–6.0% | 2.8–5.9% | 2.6–6.0% |
| 180 | 5–52% | 7–26% | 3.3–6.7% | 3.2–7.4% | 2.8–6.4% |

Naive OLS and HAC are out, as the 23 September entry predicted. With a 6%
ceiling in every scenario, two slope tests survive at 60 days, one at 90, and
none at 180.

**Power on a steady drift, averaged over the 16 scenarios:**

| Days | Total drift | Best surviving slope test | Compare halves |
|---|---|---|---|
| 60 | 1 SD | 24.6% | 19.1% |
| 60 | 2 SD | 63.3% | 51.0% |
| 90 | 1 SD | 32.7% | 25.6% |
| 90 | 2 SD | 75.5% | 65.5% |
| 180 | 1 SD | — | 45.8% |
| 180 | 2 SD | — | 86.5% |

**Declined.** The gain is real and small: 4–7 points at 1 SD, 10–12 at 2 SD,
and only at the lengths where a slope survived. At 180 days, the length of
«how have the last six months gone», no slope test kept every scenario under
6%. The halves reached 6.4% there too, though, so that is a slight
difference, not a clean one. What decided it is the price: a seventh tool, in
two languages, with parity, mutation tests and four READMEs, for a few points.

**What shipped instead** is one sentence, in the server instructions and in
`oura_compare`'s description, in both implementations: asked whether a metric
is trending, compare the two halves of the window. The model gets most of the
power through a method that already carries its band.

**Worth recording:** `oura_compare` on halves reached 6.4% false alarms in one
scenario (AR 0.3, 180 days), above the «up to 5.7%» the CHANGELOG quotes from
its own suite. That is 2,000 runs, a little over one standard error from 5.7%, so it
is not a regression. It does say the 5.7% is a measurement, not a ceiling.

The study was built by Codex and rerun here independently, with the same
result to the last digit.

---

## Re-scan — 18 October 2026

**Usage, measured today:**

| | 8 Oct | 18 Oct |
|---|---|---|
| PyPI `mcp-oura`, last month (mirrors included) | 745 | 745 (140 last week) |
| …of which no OS reported (mirrors, scanners) | — | 72% |
| `.mcpb` downloads, all releases | 11 | 15 |
| GitHub page views, 14 days | 8 / 4 uniques | 12 / 10 uniques |
| GitHub clones, 14 days | 299 / 109 | 256 / 90 |
| Stars / forks / outside issues | 0 / 0 / 0 | 0 / 0 / 0 |
| `@daveremy/oura-mcp` on npm, last month | 16,720 | 11,367 |

**And the one that matters more: the author has never used it as an MCP
tool.** Not configured in Claude Code, Claude Desktop or Codex, and no call
to any of its tools in any transcript. Real Oura data has gone through
scripts, never through the server. A directory reviewer with a real account
would be its first real user, which is backwards. Using it daily with a real
OAuth grant comes before the submission form — it is also the only way to
settle the `stress` scope question from 8 October.

**Five new repositories since 8 October**, read from their READMEs, not from
their code:

- `royreznik/oura-ring-mcp` (npm, 18 Oct): one-click install links for Cursor
  and VS Code, compact output in hours and km, a whole-day overview tool,
  OAuth with PKCE and a `0600` token file, sandbox mode. The closest in
  judgment so far.
- `mehmetaktug/oura-mcp` (10 Oct): remote, on Cloudflare Workers, with a
  **Deploy to Cloudflare** button. The same shape as `ts/worker`, with the
  ten minutes of setup turned into a click. Ships a `weekly_comparison` tool.
- `Allmight97/oura-mcp` (16 Oct): self-hosted container, two tools
  (`oura_catalog`, `oura_query`), native JSON, no summaries — the same
  «hand over data, don't conclude» position, arrived at independently.
- `lyzetam/mcp-oura` (15 Oct, Python): local, read-only; its README promises
  «compared with my 30-day average» answers.
- `soma-intelligence/open-health-sync` (11 Oct, Go): a self-hosted
  multi-wearable aggregator, «a Terra alternative». With AthleteData (hosted,
  17 Oura tools) and `davidmosiah`'s nine connectors, aggregation is now the
  direction the category is moving.

Still no official Oura MCP server or connector. The registry still carries
about ten Oura servers.

**What changed in the plan:** nothing in the order, everything in the
urgency. The code is ahead; nobody is using it, its author included.

1. Real use, with a real grant.
2. The desktop-extension form (`SUBMISSION.md`, ready since September).
3. npm. **Packing the tarball before the first publish found that the npm
   install did nothing at all**: `npx` runs the bin through a symlink, the
   entry point compared file names to decide whether it was the main module,
   and exited 0 having started nothing. Fixed with a test that fails first,
   along with the icon, which `files: ["dist"]` would have left out.
4. Cursor and VS Code install links — after the package exists on npm.
5. A Deploy button for `ts/worker`, once a real deployment has worked once.

---

## The `.mcpb`, checked the way the host reads it — 23 December 2026

v0.4 §3 and Door A were ticked, and the bundle had been built and started on
every push since September. What was never checked is what Claude Desktop does
*between* the manifest and the process: which command it builds, with which
environment. `@anthropic-ai/mcpb` is the package whose README says Claude for
macOS and Windows uses its code for exactly that, so it is now a dev
dependency, pinned to 2.1.2, and the tests call its functions instead of
re-reading the spec
([MANIFEST.md](https://github.com/modelcontextprotocol/mcpb/blob/main/MANIFEST.md),
current version 0.3; this manifest stays on 0.2, which the packer still
validates strictly).

**The first run found a bug.** An optional `user_config` field with no value
and no `default` is not substituted: the host passes the literal text
`${user_config.personal_token}` as `OURA_PAT` — reported upstream as
[mcpb#250](https://github.com/modelcontextprotocol/mcpb/issues/250), still
open. Four of the five fields were like that. With sample data on, nothing
shows. Turn sample data off to connect a real account by OAuth, and the server
finds a non-empty `OURA_PAT`, sends the placeholder to Oura as a bearer token,
gets a 401, and never reaches OAuth. `oura_check` would have called it
«personal token (OURA_PAT)». The fix is the workaround the issue gives:
`"default": ""` on each optional string. The test fails on the old manifest.

**The second: the bundle did not ship the versions CI tested.** The build ran
`npm install --omit=dev` against a package.json with no lockfile, so it
resolved `^1.32.2` on the day. Measured today: the old script puts
`@modelcontextprotocol/sdk` **1.32.3** in the bundle, while every test ran
against **1.32.2** from the lock. It now runs `npm ci --omit=dev
--ignore-scripts` from `package-lock.json`.

**And the bundle is byte-reproducible.** `mcpb pack` stamps every zip entry
with the current time, so no two builds matched. `ts/scripts/pack-mcpb.mjs`
packs the same files — it calls the same `validateManifest` and
`getAllFilesWithCount` that `pack` calls — with sorted entries, 644/755
permissions and the commit time (`SOURCE_DATE_EPOCH`). `build-mcpb.sh` still
runs the official `mcpb pack` on the same directory and fails if the two file
lists differ. Two builds here, one under `TZ=UTC`, gave the same SHA-256.

What CI's Bundle job does now, on every push:

1. builds the bundle (the handshake, the marked sample data and the resource,
   as before);
2. builds it again and `cmp`s the two;
3. runs `ts/tests/mcpb.test.ts` against it: the manifest through the strict
   schema, every `${user_config.*}` declared and every option used, every env
   var one the server reads, no unresolved placeholder in the launch command
   for a fresh install or with sample data off, the runtime dependencies at
   the lockfile's versions and no dev ones, and the server started from the
   unpacked bundle *with the command the host computes*, answering
   `tools/list` with the manifest's six tools and marking sample data.

**Not validated, and not validatable from here:** that a real Claude Desktop
installs this bundle and that it treats `"default": ""` on a `sensitive` field
as the issue says. The reference code does; the app was not run. Nothing was
published: no release, no tag, no npm.
