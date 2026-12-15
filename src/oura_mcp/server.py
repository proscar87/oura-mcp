"""MCP server: six tools over Oura's 19 collections.

SIX, NOT NINETEEN. A server with one tool per collection forces the model to
choose among 19 similar names before knowing what any of them contain, and each
one has to be documented separately. Here the collection is a parameter and the
catalog is consulted when needed, not memorised.

TWO ANALYSIS TOOLS, AND THE CONDITION THEY EXIST UNDER. Through 0.3.x there were
none, for a reason that still holds: an average computed in here reaches the
model as a number without its method. Across nine years of real data, **three
out of four changes between two consecutive measurements fall within the
metric's own normal oscillation**, so "your HRV is up 12%" without saying how
much that metric swings on its own isn't informing: it's manufacturing a signal.

`oura_compare` and `oura_relate` are the answer to that objection rather than
an exception to it: each returns the band the metric moves in on its own —
measured from the person's own data, corrected for autocorrelation — with the
number, and reads «within noise» by default. The methods, and the simulations
that chose them, are in `method.py`, `tests/test_compare.py` and
`tests/test_relate.py`. No trends and no anomaly detection: neither has a
method here yet that survives the same test.
"""

from __future__ import annotations

import os
import pathlib
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import Icon, ToolAnnotations
from pydantic import Field

from .client import OuraError, _shift_days, _today, fetch

TOOLS_EXPUESTAS = ("oura_collections", "oura_query", "oura_today", "oura_compare",
                   "oura_relate", "oura_check")
"""The tool names, in the order they are declared.

Exists so the documentation guard can count them instead of trusting a number
typed into a test — the previous guard asserted the string "four tools"
appeared nowhere, which was correct until it wasn't."""

NOTHING_COMPUTED = (
    "raw records only: this call computed no average, no delta and no trend. "
    "Compare them yourself so the method travels with the number."
)
"""On every `oura_today` response. The tool exists to save round trips, not to
draw conclusions, and a caller has to be able to tell those apart without
reading the source."""
from .collections import COLLECTIONS, WITH_DATE, describe, shape

# ALL SIX ARE READ-ONLY, and that isn't a promise: there isn't a single write
# in the whole package — no POST, no PUT, no DELETE. Declaring it stops the
# client asking for confirmation on every call, and Claude's connectors
# directory requires it (`title` and `readOnlyHint` on every tool).
#
# `open_world_hint` is True because the data comes from an external service: the
# same call twice can return something different if the ring synced in between.
# Saying otherwise would invite someone to memoize the response.
_SOLO_LECTURA = dict(read_only_hint=True, destructive_hint=False,
                     idempotent_hint=True, open_world_hint=True)

def _version() -> str:
    """The installed package's version, not a hand-written copy.

    It was hand-written and stayed at 0.1.0 while `pyproject.toml` moved to
    0.2.0. The stdio smoke test caught it, not the function tests: the number an
    MCP client sees comes from the handshake's `serverInfo`, which no function
    test looks at. A server that lies about its version makes it impossible to
    answer "do you have the one with the fix?".
    """
    try:
        from importlib.metadata import version
        return version("mcp-oura")
    except Exception:
        return "unknown"


def _icon() -> list:
    """The ring, embedded, or nothing at all.

    EMBEDDED RATHER THAN LINKED, deliberately. An `https://…` icon makes every
    client fetch it from GitHub on every session — a request that says «somebody
    is using this right now» to a third party, from a health server that
    promises no telemetry. 16 KB down a local pipe, once, is the cheaper end of
    that trade.

    On the SERVER only, not on each tool: four copies of the same ring is three
    copies of nothing.

    Returns an empty list if the file isn't there. An icon is decoration and
    must never be the reason a server fails to start.
    """
    import base64
    ruta = pathlib.Path(__file__).parent / "icon.png"
    try:
        b64 = base64.b64encode(ruta.read_bytes()).decode()
    except OSError:
        return []
    return [Icon(src=f"data:image/png;base64,{b64}",
                 mime_type="image/png", sizes=["512x512"])]


server = MCPServer(
    name="oura",
    version=_version(),
    icons=_icon(),
    # WHAT A MODEL CANNOT GUESS. Verified by simulating the questions a user
    # actually asks ("how did I sleep last night?", "am I recovered?", "how was
    # my heart rate during yesterday's workout?") and seeing what they were
    # missing to answer without inventing. These instructions travel in every
    # session, so only what changes an answer goes in.
    instructions=(
        "Raw data from the Oura ring, via its v2 API.\n\n"
        # AHEAD OF THE FOUR, not among them. The other four are about whether
        # the data is complete; this one is about WHOSE it is, which is a
        # different question and a worse mistake. Sample data is on by default
        # in the desktop bundle, and the instructions named `empty`, `truncated`
        # and `large_response` while never mentioning `synthetic` — so the most
        # consequential key in the default configuration was the one a model was
        # never told to look for.
        "BEFORE ANYTHING ELSE: if a response carries `synthetic`, the numbers in "
        "it are Oura's sample data and NOT this person's. Say so plainly and "
        "never report them as their own. Sample data is on by default so the "
        "server works before anyone has an account.\n\n"
        "FOUR THINGS THAT CHANGE THE ANSWER:\n\n"
        "1. `n: 0` does NOT mean the person didn't sleep, didn't move or didn't "
        "recover. It means Oura has no records in that range, and the most common "
        "cause is that the ring hasn't synced yet — the current day is almost "
        "always missing. When that happens the response carries `empty` with what "
        "is known. Read it before concluding anything, and say there is no data, "
        "not that it didn't happen.\n\n"
        "2. If `truncated` appears, data is MISSING: `continue_from` is the last "
        "day reached. It may be incomplete. Set `start` to `continue_from` and "
        "replace that day's records with the new results. If "
        "`pagination_cycle` appears, Oura repeated itself and what you have may "
        "be incomplete. Neither one gets ignored.\n\n"
        "3. The range is inclusive on both ends, and `day` is the shorthand for "
        "a single one. To join a workout with the heart rate during it: request "
        "`workout`, take `start_datetime` and `end_datetime` from the one you "
        "care about, and use them verbatim as `start` and `end` of `heartrate`.\n\n"
        "4. Some collections are enormous: 30 days of `daily_activity` is "
        "250,000 characters, and 92% of it is a single field. If the response "
        "carries `large_response`, ask again with `fields` limited to what you "
        "need.\n\n"
        "It computes exactly two things, and only when asked: `oura_compare` "
        "tests whether two periods differ by more than the metric's own noise, "
        "and `oura_relate` whether two metrics' day-to-day changes move "
        "together beyond chance. Each returns its band or interval with the "
        "verdict. Report them together, read `within_noise` as «not evidence "
        "of a change or a relation», never as «none», and never report a "
        "correlation as a cause. Everything else is raw data; no other "
        "average, delta or trend comes from here: asked whether a metric is "
        "trending, run `oura_compare` on the two halves of the window."
    ),
)


@server.tool(title="Oura collection catalog",
               annotations=ToolAnnotations(title="Oura collection catalog",
                                           **_SOLO_LECTURA))
def oura_collections() -> dict:
    """The 19 Oura collections, what each one carries and which parameters it takes.

    Use it before `oura_query` if you are unsure of the exact name.
    """
    return {n: {"shape": f, "carries": d} for n, (f, d) in COLLECTIONS.items()}


@server.resource("oura://collections",
                 name="Oura collection catalog",
                 description="The 19 collections, what each carries and which "
                             "parameters it takes. Static: no network, no "
                             "credentials, no health data.",
                 mime_type="application/json")
def collections_resource() -> str:
    """The same catalog as `oura_collections`, attachable instead of called.

    The most likely mistake on this server is inventing a collection name — the
    error for it exists and lists all nineteen, which is an admission that it
    was expected. A resource puts the list in front of the model BEFORE the
    mistake instead of after it, and costs no round trip.

    Static data, so it touches nothing: no network, no credentials, and no
    health values of any kind.
    """
    import json
    return json.dumps(
        {n: {"shape": f, "carries": d} for n, (f, d) in COLLECTIONS.items()},
        indent=2, ensure_ascii=False)


@server.tool(title="Query an Oura collection",
               annotations=ToolAnnotations(title="Query an Oura collection",
                                           **_SOLO_LECTURA))
def oura_query(
    collection: Annotated[str, Field(description="Exact name. See `oura_collections` if you are unsure.")],
    start: Annotated[str | None, Field(description="YYYY-MM-DD, or ISO 8601 with time")] = None,
    end: Annotated[str | None, Field(description="YYYY-MM-DD, or ISO 8601 with time")] = None,
    day: Annotated[str | None, Field(
        description="Shorthand for a single day: equivalent to start=end=day.")] = None,
    fields: Annotated[list[str] | str | None, Field(
        description="Only these fields. Oura trims on its side, so less comes "
                    "down: use it on long heartrate ranges. `day` and `id` "
                    "always come back.")] = None,
    latest: Annotated[bool, Field(
        description="Only the most recent record. heartrate and "
                    "ring_battery_level only; it needs no range.")] = False,
    format: Annotated[str, Field(
        description="`json` (default) or `csv`. CSV for large volumes: "
                    "a month of heartrate is ~37,000 records and in JSON the "
                    "keys repeat 37,000 times.")] = "json",
) -> dict:
    """Fetches a COMPLETE Oura collection over the requested range.

    Follows pagination to the end: Oura returns `next_token` and whoever doesn't
    chase it receives the first page with nothing saying so. One local day of
    `heartrate` is 1,231 samples across 2 pages; a month, ~37,000.

    The range is INCLUSIVE on both ends: equal `start` and `end` return that
    day. Oura does not behave that way — some collections exclude the last day
    and others don't, and `workout` is skewed to UTC — but that is corrected
    here.

    Date-range collections use YYYY-MM-DD. `heartrate` and `ring_battery_level`
    use ISO 8601 with time. `personal_info` and `ring_configuration` take no
    range.
    """
    if collection not in COLLECTIONS:
        return {"error": f"«{collection}» is not an Oura collection",
                "available": sorted(COLLECTIONS)}
    if day:
        # "A single day" is the most common query and the one that was broken.
        # Making the common path not require a range is half the fix; the other
        # half is already in the client.
        if start or end:
            return {"error": "use `day`, or `start` and `end`, but not both"}
        start = end = day
    if shape(collection) in WITH_DATE and not latest and not (start and end):
        return {"error": f"{collection} needs `start` and `end`",
                "format": "YYYY-MM-DD" if shape(collection) == "date_range" else "ISO 8601 with time"}
    try:
        if format not in ("json", "csv"):
            return {"error": f"format «{format}» does not exist; there is `json` and `csv`"}
        return fetch(collection, start, end, fields=fields, latest=latest,
                       format=format)
    except OuraError as e:
        # Returned as data, not raised: an exception cuts the whole conversation
        # short over what is almost always a malformed date or an expired token.
        return {"error": str(e)}


@server.tool(title="Last night and the days before it",
               annotations=ToolAnnotations(title="Last night and the days before it",
                                           **_SOLO_LECTURA))
def oura_today(
    days: Annotated[int, Field(
        description="How many days of context, ending yesterday. 1-30.")] = 7,
) -> dict:
    """Last night's sleep and today's readiness, with the days before them.

    ONE CALL INSTEAD OF FOUR, and that is the whole of it. «How did I sleep?»
    is the most common question there is, and answering it well means today's
    two records plus enough history to know whether they are unusual — which
    was four round trips through `oura_query` and four chances to stop early.

    IT COMPUTES NOTHING. No average, no delta, no «your HRV is up 12%». The
    records come back raw and the comparison happens where the method can be
    cited. That is not an omission: across nine years of real data, three out
    of four changes between consecutive measurements fall inside the metric's
    own normal swing, so a server that hands over a percentage without saying
    how much the metric wanders on its own is manufacturing a signal.

    `today` is very often empty and that is not an error: the ring syncs when
    it feels like it, and the current day is the one most likely to be missing.
    `missing` names whichever came back empty, so «no data yet» is never
    mistaken for «nothing happened».
    """
    import datetime

    if not 1 <= days <= 30:
        # Refused rather than clamped. Clamping answers a question nobody
        # asked and looks identical to having answered the one that was.
        return {"error": f"`days` must be between 1 and 30; got {days}",
                "next_step": "ask again with a value in that range"}

    try:
        hoy = datetime.date.fromisoformat(_today())   # the package's day, not the machine's
    except OuraError as e:
        return {"error": str(e)}
    desde = (hoy - datetime.timedelta(days=days)).isoformat()
    hasta = hoy.isoformat()

    out: dict = {"today": hasta, "days": days, "computed": NOTHING_COMPUTED}
    missing = []
    for nombre, clave in (("daily_sleep", "sleep"),
                          ("daily_readiness", "readiness")):
        try:
            r = fetch(nombre, desde, hasta)
        except OuraError as e:
            # ONE COLLECTION FAILING MUST NOT LOSE THE OTHER. A 403 on
            # readiness is no reason to withhold the sleep that arrived.
            out[clave] = {"error": str(e)}
            missing.append(clave)
            continue
        registros = r.get("data") or []
        out[clave] = {
            "n": len(registros),
            "records": registros,
            # Carried through rather than summarised: `truncated`, `empty`,
            # `synthetic` and `cached` all change how an answer should be read,
            # and a wrapper that drops them is a wrapper that lies by omission.
            **{k: v for k, v in r.items()
               if k in ("empty", "truncated", "pagination_cycle", "synthetic",
                        "cached", "rate_limited", "large_response")},
        }
        if not registros:
            missing.append(clave)
    if missing:
        out["missing"] = (
            f"no records came back for: {', '.join(missing)}. The most common "
            f"cause is that the ring has not synced yet, and the current day is "
            f"the one most often absent. This is NOT «it did not happen».")
    return out


@server.tool(title="Compare two periods against the noise",
               annotations=ToolAnnotations(title="Compare two periods against the noise",
                                           **_SOLO_LECTURA))
def oura_compare(
    metric: Annotated[str, Field(
        description="`collection.field`, e.g. `daily_readiness.score`, "
                    "`sleep.average_hrv`, `daily_activity.steps`, "
                    "`daily_readiness.contributors.hrv_balance`. Daily "
                    "collections and `sleep` only.")],
    a_start: Annotated[str, Field(description="First period, YYYY-MM-DD")],
    a_end: Annotated[str, Field(description="First period, YYYY-MM-DD, inclusive")],
    b_start: Annotated[str, Field(description="Second period, YYYY-MM-DD")],
    b_end: Annotated[str, Field(description="Second period, YYYY-MM-DD, inclusive")],
) -> dict:
    """Is the difference between two periods larger than this metric's own noise?

    THE ONE CALCULATION THIS SERVER MAKES, and it comes with its method. «Your
    HRV is up 12%» is a number without one: daily metrics swing on their own,
    and a good night tends to follow a good night, so a textbook comparison
    calls noise a change about a third of the time. This one measures how much
    the metric moves on its own from the person's preceding 120 days, and
    answers `within_noise`, `outside_noise`, or `cannot_tell` when it has too
    little to know. «within noise» is not «no change»: with those days, a real
    change smaller than `noise_band` is missed more often than seen.

    Asked whether a metric is trending, compare the first half of the window
    with the second. Simulated on the same noise, that catches a steady drift
    nearly as often as a dedicated slope test.

    Today is left out — it is still accumulating. It says whether the level
    differs, never why.
    """
    import datetime

    from . import method as M

    problem = M.check_metric(metric)
    if problem:
        return {"error": problem}
    collection, field = metric.split(".", 1)
    try:
        for d in (a_start, a_end, b_start, b_end):
            _shift_days(d, 0)
        hoy = _today()
    except OuraError as e:
        return {"error": str(e)}
    if a_start > a_end or b_start > b_end:
        return {"error": "a period runs backwards: its start is after its end"}
    if not (a_end < b_start or b_end < a_start):
        return {"error": "the periods overlap; a day cannot be evidence for both"}

    excluded: dict = {}
    ayer = _shift_days(hoy, -1)
    if a_end >= hoy or b_end >= hoy:
        excluded["today"] = ("left out: today is still accumulating, and a "
                             "partial day would pull its period down")
        a_end, b_end = min(a_end, ayer), min(b_end, ayer)
    if a_start > a_end or b_start > b_end:
        return {"error": "a period has no closed day in it: it starts today or later"}

    first = min(a_start, b_start)
    h_start = _shift_days(first, -M.HISTORY_DAYS)
    last = max(a_end, b_end)
    top = field.split(".", 1)[0]
    fields = [top, "type", "total_sleep_duration"] if collection == "sleep" else [top]
    try:
        r = fetch(collection, h_start, last, fields=fields)
    except OuraError as e:
        return {"error": str(e)}
    if "truncated" in r or "pagination_cycle" in r:
        return {"error": "Oura's answer came back incomplete, and a band computed "
                         "on part of the days would be a band about other days. "
                         "Try a shorter range."}

    s = M.series(r.get("data") or [], collection, field)
    if s["non_numeric"]:
        return {"error": f"`{field}` is not a number in `{collection}`; "
                         f"only numeric fields can be compared"}
    vals = s["values"]
    history = [x for x in vals if x[0] < first]
    pa = [x for x in vals if a_start <= x[0] <= a_end]
    pb = [x for x in vals if b_start <= x[0] <= b_end]

    out = M.compare_series(pa, pb, history)
    out["metric"] = metric
    out["period_a"].update(start=a_start, end=a_end)
    out["period_b"].update(start=b_start, end=b_end)
    if s["missing_values"]:
        excluded["missing_values"] = s["missing_values"]
    if s.get("without_main_sleep"):
        excluded["days_without_main_sleep"] = s["without_main_sleep"]
    if collection == "sleep":
        out["main_sleep_rule"] = M.MAIN_SLEEP_RULE
    if excluded:
        out["excluded"] = excluded
    for k in ("synthetic", "cached", "rate_limited"):
        if k in r:
            out[k] = r[k]
    return out


@server.tool(title="Do two metrics move together?",
               annotations=ToolAnnotations(title="Do two metrics move together?",
                                           **_SOLO_LECTURA))
def oura_relate(
    x: Annotated[str, Field(
        description="First metric, `collection.field`, e.g. "
                    "`daily_activity.high_activity_time`. Daily collections "
                    "and `sleep` only.")],
    y: Annotated[str, Field(
        description="Second metric, `collection.field`, e.g. "
                    "`daily_readiness.score`.")],
    start: Annotated[str, Field(description="YYYY-MM-DD. About three months "
                                            "or more is needed to answer.")],
    end: Annotated[str, Field(description="YYYY-MM-DD, inclusive")],
    lag: Annotated[int, Field(
        description="Days from x to y, 0-7. Oura files a night's sleep and "
                    "the next morning's readiness under the day you woke up, "
                    "so activity on a day meets the sleep that followed it at "
                    "lag=1. ONE lag per question: trying several is several "
                    "tests.")] = 0,
) -> dict:
    """Do the day-to-day changes of two metrics move together, beyond chance?

    The second calculation this server makes, held to the same rule as
    `oura_compare`: the method travels with the number. Two metrics that both
    rise on weekends, or both drift over months, correlate without touching
    each other, so each weekday's usual level is removed and only day-to-day
    changes are compared, with the effective number of pairs corrected for
    autocorrelation. It answers `outside_noise`, `within_noise`, or
    `cannot_tell` — usually for anything under about three months.

    It measures co-movement, not cause and not direction. `first_pair` shows
    which day of x met which day of y, so a wrong `lag` is visible.
    """
    from . import method as M

    for m in (x, y):
        problem = M.check_metric(m)
        if problem:
            return {"error": problem}
    if x == y:
        return {"error": "a metric correlates with itself perfectly; that says nothing"}
    if isinstance(lag, bool) or not isinstance(lag, int) or not 0 <= lag <= M.MAX_LAG:
        return {"error": f"`lag` must be a whole number of days from 0 to {M.MAX_LAG}; "
                         f"got {lag}"}
    try:
        _shift_days(start, 0)
        _shift_days(end, 0)
        hoy = _today()
    except OuraError as e:
        return {"error": str(e)}
    if start > end:
        return {"error": "the range runs backwards: its start is after its end"}

    excluded: dict = {}
    ayer = _shift_days(hoy, -1)
    if end >= hoy:
        excluded["today"] = ("left out: today is still accumulating, and a "
                             "partial day is not a day-to-day change")
        end = ayer
    if start > end:
        return {"error": "the range has no closed day in it: it starts today or later"}
    y_end = min(_shift_days(end, lag), ayer)

    series = {}
    for key, metric, until in (("x", x, end), ("y", y, y_end)):
        collection, field = metric.split(".", 1)
        top = field.split(".", 1)[0]
        fields = [top, "type", "total_sleep_duration"] if collection == "sleep" else [top]
        try:
            r = fetch(collection, start, until, fields=fields)
        except OuraError as e:
            return {"error": str(e)}
        if "truncated" in r or "pagination_cycle" in r:
            return {"error": "Oura's answer came back incomplete, and a "
                             "correlation over part of the days is a correlation "
                             "about other days. Try a shorter range."}
        s = M.series(r.get("data") or [], collection, field)
        if s["non_numeric"]:
            return {"error": f"`{field}` is not a number in `{collection}`; "
                             f"only numeric fields can be related"}
        series[key] = (s, r)

    out = M.relate_series(series["x"][0]["values"], series["y"][0]["values"], lag)
    out["x"] = x
    out["y"] = y
    for key in ("x", "y"):
        s, r = series[key]
        if s["missing_values"]:
            excluded[f"missing_values_{key}"] = s["missing_values"]
        if s.get("without_main_sleep"):
            excluded[f"days_without_main_sleep_{key}"] = s["without_main_sleep"]
        for k in ("synthetic", "cached", "rate_limited"):
            if k in r:
                out[k] = r[k]
    if x.startswith("sleep.") or y.startswith("sleep."):
        out["main_sleep_rule"] = M.MAIN_SLEEP_RULE
    if excluded:
        out["excluded"] = excluded
    return out


@server.tool(title="Self-check of the Oura connection",
               annotations=ToolAnnotations(title="Self-check of the Oura connection",
                                           **_SOLO_LECTURA))
def oura_check() -> dict:
    """Self-check: is there a credential, and does Oura respond? Exposing nothing.

    Returns neither the token nor any health value. It reports the token's
    LENGTH, never the token: diagnostic messages are the ones most often copied
    into chats and issues.
    """
    return check()


def _auth_mode() -> str:
    """Which credential is in use, in the same order `_token()` decides."""
    if os.environ.get("OURA_PAT_FILE"):
        return "personal token (OURA_PAT_FILE)"
    if os.environ.get("OURA_PAT"):
        return "personal token (OURA_PAT)"
    return "OAuth2"


def _oauth_state() -> dict:
    """Scopes and expiry, WITHOUT a single token.

    The scopes answer the question people ask most when something comes back
    empty: "is there no data, or did I not grant permission?". Oura answers that
    difference with a 403 that isn't always distinguishable from a range with no
    records, so having them at hand saves the wrong diagnosis.
    """
    if os.environ.get("OURA_PAT_FILE") or os.environ.get("OURA_PAT"):
        return {}
    try:
        from .credentials import SCOPES, load
        cred = load()
    except OuraError as e:
        return {"credentials": f"unreadable: {e}"}
    if cred is None:
        return {}
    import time
    faltan = int(cred.expires_at - time.time())
    fuera = sorted(set(SCOPES) - set(cred.scopes))
    return {
        "granted_scopes": list(cred.scopes),
        "ungranted_scopes": fuera,
        "access_expires_in_seconds": faltan,
        "refreshes_itself": cred.refresh_token is not None,
    }


def check() -> dict:
    """Same as the tool, but callable from the command line."""
    from .client import _token, base, in_sandbox
    if in_sandbox():
        # In sandbox there is no token to check and it mustn't look like there
        # is: whoever reads this response has to know the data is made up.
        out: dict = {"mode": "sandbox", "data": "synthetic, from Oura, not yours",
                     "base": base()}
        try:
            # The pulse CANNOT be `personal_info`: it is the only one of the 19
            # the sandbox does not serve. That makes sense — it's the one
            # returning email, age, weight and height — but it means something
            # else has to be asked here, or the self-check reports an API as down
            # when it is up.
            r = fetch("daily_sleep", "2026-01-01", "2026-01-03")
            out["oura_responds"] = True
            out["sample_fields"] = sorted(r["data"][0]) if r["data"] else []
        except OuraError as e:
            out["oura_responds"] = False
            out["error"] = str(e)
        out["unavailable_in_sandbox"] = ["personal_info"]
        out["next_step"] = ("drop OURA_SANDBOX and set your own credential to see "
                                 "your data")
        return out
    try:
        t = _token()
    except OuraError as e:
        return {"token_present": False, "next_step": str(e)}
    out: dict = {
        "token_present": True,
        "token_length": len(t),
        "mode": _auth_mode(),
    }
    out.update(_oauth_state())
    try:
        r = fetch("personal_info")
        out["oura_responds"] = True
        # The field NAMES, not their values: confirms the API answers without
        # dumping anyone's profile into a log.
        out["profile_fields"] = sorted(r["data"][0]) if r["data"] else []
    except OuraError as e:
        out["oura_responds"] = False
        out["error"] = str(e)
    return out


async def main() -> None:
    await server.run_stdio_async()
