"""oura-mcp tests.

THEY NEVER TOUCH THE NETWORK. Oura's API is replaced by a fake one that serves
pages, which allows testing the one thing that genuinely matters here — the
pagination — against a case that in real life would need a month of data.

A CI that needs someone's token to pass is not a CI: it is a dependency on that
person.
"""

import email.message
import io
import json
import time
import urllib.error

import pytest

from oura_mcp import client, collections
from oura_mcp.client import OuraError


# ── The catalog ────────────────────────────────────────────────────────────
def test_the_nineteen_collections():
    assert len(collections.COLLECTIONS) == 19


def test_every_collection_declares_a_known_shape():
    validas = {"date_range", "datetime_range", "single", "token_only"}
    for nombre, (shape, desc) in collections.COLLECTIONS.items():
        assert shape in validas, nombre
        assert desc, nombre


def test_a_made_up_collection_blows_up_when_resolved():
    """It has to fail HERE and not turn into a request to a URL that doesn't
    exist, whose 404 then has to be interpreted."""
    with pytest.raises(KeyError):
        collections.shape("daily_vibraciones")


# ── Pagination: the package's reason to exist ──────────────────────────────
class _RespuestaFalsa(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_oura(pages, monkeypatch, registrar=None):
    """Replaces the API with one serving `pages`, each with its own next_token."""
    llamadas = []

    def urlopen(req, timeout=None):
        llamadas.append(req.full_url)
        if registrar is not None:
            registrar.append(req.full_url)
        i = 0
        if "next_token=" in req.full_url:
            i = int(req.full_url.split("next_token=")[1].split("&")[0])
        cuerpo = {"data": pages[i]}
        if i + 1 < len(pages):
            cuerpo["next_token"] = str(i + 1)
        return _RespuestaFalsa(json.dumps(cuerpo).encode())

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "token-de-prueba")
    return llamadas


def test_follows_next_token_to_the_end(monkeypatch):
    """THE SCAR THAT JUSTIFIES THE PACKAGE. Oura returns `next_token` and whoever
    does not chase it receives the first page with nothing saying so: the
    response is valid JSON, with real data, that looks complete."""
    pages = [[{"i": n} for n in range(100)] for _ in range(5)]
    _fake_oura(pages, monkeypatch)
    r = client.fetch("heartrate", "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z")
    assert r["n"] == 500
    assert r["pages"] == 5
    assert "truncated" not in r


def test_says_so_when_truncating(monkeypatch):
    """An incomplete result that doesn't declare itself incomplete is worse than an
    error: it looks exactly like a complete one."""
    pages = [[{"i": n}] for n in range(20)]
    _fake_oura(pages, monkeypatch)
    r = client.fetch("heartrate", "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z",
                        page_limit=3)
    assert r["pages"] == 3
    # These records carry no `day`, so there is no day to name — the message
    # falls back to asking for a narrower range.
    assert "truncated" in r and "narrow the range" in r["truncated"]
    assert "continue_from" not in r, "nothing to continue from without a day"


def test_a_single_page_asks_for_no_more(monkeypatch):
    llamadas = _fake_oura([[{"i": 1}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-01", "2026-08-02")
    assert r["n"] == 1 and r["pages"] == 1
    assert len(llamadas) == 1


# ── The date range: the second scar ────────────────────────────────────────
# Measured against the real API on 2026-08-09. `end_date` is INCONSISTENT across
# collections — daily_activity, sleep and workout lose the last day requested;
# the others do not — and on top of that `workout` filters by UTC date while
# reporting `day` in local time, so at -06:00 an evening workout counted on the
# following day. Asking for [d..d] returned ZERO records with no warning at all:
# the same family of failure as not paginating.
def test_requests_two_extra_days_on_each_side(monkeypatch):
    """Not a courtesy margin: `workout` is exclusive AND skewed to UTC, and the two
    stack. One day was not enough."""
    urls = []
    _fake_oura([[{}]], monkeypatch, registrar=urls)
    client.fetch("daily_sleep", "2026-08-10", "2026-08-20")
    assert "start_date=2026-08-08" in urls[-1]
    assert "end_date=2026-08-22" in urls[-1]


def test_the_datetime_range_is_not_widened(monkeypatch):
    """`heartrate` is requested with a time. Shifting it two days would ask for a
    thousand times more samples than needed to fix a problem it doesn't have."""
    urls = []
    _fake_oura([[{}]], monkeypatch, registrar=urls)
    client.fetch("heartrate", "2026-08-10T00:00:00Z", "2026-08-10T06:00:00Z")
    assert "start_datetime=2026-08-10T00%3A00%3A00Z" in urls[-1]


def test_trims_the_extra_days_and_says_so(monkeypatch):
    """The extra day was requested on purpose; dropping it silently would leave
    whoever reads the response unable to tell "there is no data" from "we removed
    it"."""
    pagina = [{"day": d} for d in ("2026-08-08", "2026-08-09", "2026-08-10",
                                   "2026-08-11", "2026-08-12")]
    _fake_oura([pagina], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-09", "2026-08-11")
    assert [x["day"] for x in r["data"]] == ["2026-08-09", "2026-08-10", "2026-08-11"]
    assert r["n"] == 3
    # A SENTENCE, NOT A BARE NUMBER. This key fires on essentially every dated
    # query — the margin is always requested and always trimmed — and
    # `discarded_out_of_range: 2` reads as "2 of your records were thrown away",
    # which is the opposite of true.
    aviso = r["discarded_out_of_range"]
    assert aviso.startswith("2 record")
    assert "normal" in aviso and "nothing you asked for is missing" in aviso


def test_a_single_day_returns_that_day(monkeypatch):
    """The case that was broken: asking for [d..d] returned zero on daily_activity,
    sleep and workout."""
    pagina = [{"day": "2026-08-09"}, {"day": "2026-08-10"}, {"day": "2026-08-11"}]
    _fake_oura([pagina], monkeypatch)
    r = client.fetch("workout", "2026-08-10", "2026-08-10")
    assert r["n"] == 1 and r["data"][0]["day"] == "2026-08-10"


def test_the_day_comes_from_start_day_when_there_is_no_day(monkeypatch):
    """`rest_mode_period` and `enhanced_tag` carry no `day`: they carry `start_day`."""
    pagina = [{"start_day": "2026-08-09"}, {"start_day": "2026-08-30"}]
    _fake_oura([pagina], monkeypatch)
    r = client.fetch("enhanced_tag", "2026-08-09", "2026-08-09")
    assert r["n"] == 1


def test_what_cannot_be_dated_is_kept(monkeypatch):
    """Discarding what you do not understand is the fastest way to under-deliver,
    which is exactly what this package exists not to do."""
    pagina = [{"day": "2026-08-09"}, {"sin_fecha": True}, {"day": "2026-09-30"}]
    _fake_oura([pagina], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-09", "2026-08-09")
    assert r["n"] == 2
    assert {"sin_fecha": True} in r["data"]


def test_day_of_recognizes_the_keys_that_carry_a_time():
    assert client.day_of({"timestamp": "2026-08-09T12:00:00-06:00"}) == "2026-08-09"
    assert client.day_of({"bedtime_start": "2026-08-09T23:10:00-06:00"}) == "2026-08-09"
    assert client.day_of({"nada": 1}) is None
    assert client.day_of("not a dict") is None


def test_truncating_leaves_a_cursor_to_continue_from(monkeypatch):
    """`truncated` warned but didn't let you continue: whoever received it could
    only retry blind.

    And then it pointed at something unusable. `continue_from` was Oura's
    `next_token`, and no parameter accepts a token back — deliberately, because
    a cursor parameter hands pagination to the model, which is the failure this
    package exists to prevent. The response told the model to continue from a
    value it had nowhere to put.

    It is the last day actually reached, which works with `start`.
    """
    pages = [[{"day": f"2026-01-{d:02d}", "score": 70}] for d in range(1, 21)]
    _fake_oura(pages, monkeypatch)
    r = client.fetch("daily_sleep", "2026-01-01", "2026-12-31", page_limit=3)
    assert r["continue_from"] == "2026-01-03"
    assert "start" in r["truncated"]
    assert "next_token" not in str(r), "the opaque token must not leak"


# ── CSV: the same data without repeating the keys 37,000 times ─────────────
def test_the_header_comes_from_the_union_not_the_first_record(monkeypatch):
    """Taking the header from the first record is the easiest way to lose data
    here: one record with an extra field is enough for that field to vanish
    without a trace."""
    _fake_oura([[{"day": "2026-08-10", "score": 1},
                  {"day": "2026-08-11", "score": 2, "extra": 9}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-11", format="csv")
    assert "extra" in r["columns"]
    assert "9" in r["data"]


def test_it_warns_when_the_records_do_not_carry_the_same_keys(monkeypatch):
    """An empty cell can be an absent field or a null value. With records of
    differing shape the difference matters, and hiding it feigns regularity."""
    _fake_oura([[{"day": "2026-08-10"}, {"day": "2026-08-11", "extra": 1}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-11", format="csv")
    assert "uneven_columns" in r
    # The same query twice with different data underneath, which is precisely
    # what the cache says cannot happen to a closed range — so the second half
    # of this test is a different world, not a later moment in this one. It is
    # about the CSV warning, not about caching.
    client.cache_clear()
    _fake_oura([[{"day": "2026-08-10"}, {"day": "2026-08-11"}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-11", format="csv")
    assert "uneven_columns" not in r


def test_what_is_nested_goes_as_json_in_its_own_cell(monkeypatch):
    """Flattening would invent columns Oura does not have; omitting would lose data."""
    _fake_oura([[{"day": "2026-08-10", "contributors": {"deep": 91}}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-10", format="csv")
    assert '{""deep"":91}' in r["data"]


def test_the_date_is_the_first_column(monkeypatch):
    """It is the column you cross-reference against another source."""
    _fake_oura([[{"score": 1, "day": "2026-08-10", "aaa": 2}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-10", format="csv")
    assert r["columns"][0] == "day"


def test_the_csv_arrives_when_truncated_too(monkeypatch):
    """With two exits, the truncated one left without `format` or warnings — and
    it is precisely the response that most needs everything it says believed."""
    pages = [[{"day": "2026-08-10", "i": n}] for n in range(20)]
    _fake_oura(pages, monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-10",
                        format="csv", page_limit=3)
    assert r["format"] == "csv" and "truncated" in r
    assert r["continue_from"] == "2026-08-10"


# ── The 429: a bounded retry ───────────────────────────────────────────────
# Oura sends NO rate-limit headers on successful responses — verified 2026-08-09
# — so a client cannot know how close it is to the ceiling. It only finds out
# once it has been refused, and by then it may have 30 pages fetched that would
# be thrown away.
def _falla_n_veces(monkeypatch, veces, cabeceras=None, dormidas=None):
    if dormidas is None:
        dormidas = []
    estado = {"n": 0}

    def urlopen(req, timeout=None):
        if estado["n"] < veces:
            estado["n"] += 1
            raise urllib.error.HTTPError(
                req.full_url, 429, "Too Many Requests",
                email.message.Message() if cabeceras is None else cabeceras, None)
        return _RespuestaFalsa(json.dumps({"data": [{"ok": 1}]}).encode())

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(client.time, "sleep", dormidas.append)
    monkeypatch.setenv("OURA_PAT", "x")
    return estado


def test_retries_the_429_and_gets_through(monkeypatch):
    dormidas = []
    _falla_n_veces(monkeypatch, 2, dormidas=dormidas)
    assert client.fetch("personal_info")["n"] == 1
    assert dormidas == [1.0, 2.0]          # exponential backoff


def test_a_persistent_429_gives_up_having_said_everything(monkeypatch):
    _falla_n_veces(monkeypatch, 99)
    with pytest.raises(client.OuraError, match="2 retries"):
        client.fetch("personal_info")


def test_honors_retry_after_in_seconds(monkeypatch):
    cab = email.message.Message()
    cab["Retry-After"] = "3"
    dormidas = []
    _falla_n_veces(monkeypatch, 1, cabeceras=cab, dormidas=dormidas)
    client.fetch("personal_info")
    assert dormidas == [3.0]


def test_retry_after_cannot_hang_the_conversation(monkeypatch):
    """A header that asks for half an hour must not be allowed to stall anyone."""
    cab = email.message.Message()
    cab["Retry-After"] = "1800"
    dormidas = []
    _falla_n_veces(monkeypatch, 1, cabeceras=cab, dormidas=dormidas)
    client.fetch("personal_info")
    assert dormidas == [client.MAX_WAIT]


def test_only_the_429_is_retried(monkeypatch):
    """A 401 does not improve by waiting: retrying it only takes three times as long
    to deliver the same bad news."""
    intentos = {"n": 0}

    def urlopen(req, timeout=None):
        intentos["n"] += 1
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized",
                                     email.message.Message(), None)

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    with pytest.raises(client.OuraError, match="401"):
        client.fetch("personal_info")
    assert intentos["n"] == 1


# ── `fields` and `latest`: the two Oura ignores in silence ─────────────────
# Measured against the API on 2026-08-09. Both fail the same way: no error, just
# more than asked for. `fields=made_up` returns the COMPLETE record — the
# projection never happens — and `latest=true` on a collection that does not
# support it returns the entire collection. The asker believes they filtered and
# did not.
def test_the_requested_fields_go_as_fields(monkeypatch):
    urls = []
    _fake_oura([[{"day": "2026-08-10", "score": 1}]], monkeypatch, registrar=urls)
    client.fetch("daily_sleep", "2026-08-10", "2026-08-10", fields=["score", "day"])
    assert "fields=score%2Cday" in urls[-1]


def test_it_warns_about_the_fields_that_never_showed_up(monkeypatch):
    _fake_oura([[{"day": "2026-08-10", "score": 1}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-10",
                        fields=["score", "no_existe"])
    assert r["ignored_fields"] == ["no_existe"]


def test_no_fields_asked_for_means_no_warning(monkeypatch):
    _fake_oura([[{"day": "2026-08-10"}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-10", "2026-08-10")
    assert "ignored_fields" not in r


def test_latest_only_where_oura_respects_it(monkeypatch):
    urls = []
    _fake_oura([[{"bpm": 60}]], monkeypatch, registrar=urls)
    client.fetch("heartrate", latest=True)
    assert "latest=true" in urls[-1]


def test_latest_is_refused_where_oura_ignores_it(monkeypatch):
    """Rejected HERE rather than letting Oura return the whole collection: asking
    for the latest record and receiving ten while believing it is one is worse
    than an error."""
    _fake_oura([[{}]], monkeypatch)
    with pytest.raises(client.OuraError, match="it's ignored"):
        client.fetch("daily_sleep", "2026-08-01", "2026-08-10", latest=True)


def test_latest_demands_no_range(monkeypatch):
    """`latest` needs no dates, and demanding them would invent a requirement."""
    _fake_oura([[{"bpm": 60}]], monkeypatch)
    assert client.fetch("ring_battery_level", latest=True)["n"] == 1


# ── The sandbox: trying it with nothing to authenticate with ───────────────
# Oura deprecated personal tokens in December 2025. Anyone arriving today has no
# way to get one, so "install it and then get a token" stopped being a path. The
# sandbox is official — it is in the OpenAPI spec, with 34 mirror routes — and it
# accepts any string as Authorization.
def test_the_sandbox_asks_for_no_token(monkeypatch):
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.delenv("OURA_PAT_FILE", raising=False)
    monkeypatch.setenv("OURA_SANDBOX", "1")
    assert client._token().reveal() == "sandbox"


def test_the_sandbox_changes_the_base(monkeypatch):
    monkeypatch.setenv("OURA_SANDBOX", "1")
    assert client.base().endswith("/v2/sandbox/usercollection")
    monkeypatch.setenv("OURA_SANDBOX", "0")
    assert client.base().endswith("/v2/usercollection")


def test_the_base_can_be_forced(monkeypatch):
    """`OURA_API_BASE_URL` wins over everything: it is what allows pointing at a
    double in a test without monkeypatching the module."""
    monkeypatch.setenv("OURA_SANDBOX", "1")
    monkeypatch.setenv("OURA_API_BASE_URL", "http://localhost:9999/v2/x/")
    assert client.base() == "http://localhost:9999/v2/x"


def test_with_the_sandbox_off_credentials_are_needed_again(monkeypatch, tmp_path):
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.delenv("OURA_PAT_FILE", raising=False)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)
    monkeypatch.setenv("OURA_CREDENTIALS", str(tmp_path / "does-not-exist.json"))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    with pytest.raises(client.OuraError, match="no credentials"):
        client._token()


# ── Parameters ─────────────────────────────────────────────────────────────
def test_date_collections_require_a_range(monkeypatch):
    monkeypatch.setenv("OURA_PAT", "x")
    with pytest.raises(client.OuraError, match="needs start and end"):
        client.fetch("daily_sleep")


def test_each_shape_sends_the_parameter_that_belongs_to_it(monkeypatch):
    """`daily_*` uses start_date; `heartrate` uses start_datetime. Sending the wrong
    one returns a 400 that then has to be deciphered."""
    urls = []
    _fake_oura([[{}]], monkeypatch, registrar=urls)
    client.fetch("daily_sleep", "2026-08-01", "2026-08-02")
    assert "start_date=" in urls[-1] and "start_datetime=" not in urls[-1]
    client.fetch("heartrate", "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z")
    assert "start_datetime=" in urls[-1]
    client.fetch("personal_info")
    assert "?" not in urls[-1]      # with no range, no parameters are invented


def test_without_credentials_all_three_paths_are_offered(monkeypatch, tmp_path):
    """The message pointed at the personal-tokens page, and since December 2025
    that page issues none: whoever landed there got stuck without knowing why.
    Now the first option is the one that works."""
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.delenv("OURA_PAT_FILE", raising=False)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)
    monkeypatch.setenv("OURA_CREDENTIALS", str(tmp_path / "does-not-exist.json"))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    with pytest.raises(client.OuraError) as exc:
        client.fetch("personal_info")
    mensaje = str(exc.value)
    assert "OURA_SANDBOX=1" in mensaje          # the one with no paperwork, first
    assert "--authorize" in mensaje
    assert "December 2025" in mensaje       # why the PAT is no longer an option


# ── Garbage input: the error should say what to do ─────────────────────────
def test_the_backwards_range_is_caught_here(monkeypatch):
    """Caught before hitting the network because the EXTRA_DAYS margin changes the
    dates: Oura would return a 400 quoting two dates the asker never wrote, and
    diagnosing that costs more than the error itself."""
    _fake_oura([[{}]], monkeypatch)
    with pytest.raises(client.OuraError, match="runs backwards"):
        client.fetch("daily_sleep", "2026-08-10", "2026-08-01")


def test_the_range_error_quotes_the_dates_that_were_written(monkeypatch):
    _fake_oura([[{}]], monkeypatch)
    with pytest.raises(client.OuraError) as exc:
        client.fetch("daily_sleep", "2026-08-10", "2026-08-01")
    assert "2026-08-10" in str(exc.value) and "2026-08-01" in str(exc.value)
    assert "2026-08-08" not in str(exc.value)      # not the widened one


def test_ouras_422_is_translated_into_something_readable(monkeypatch):
    """Oura answers `detail` with pydantic's array of errors, whose JSON
    runs past 200 characters before reaching the only thing that matters. Trimmed
    raw it left `{"detail":[{"type":"datetime_from_date_pars` and nothing else."""
    cuerpo = json.dumps({"detail": [{
        "type": "datetime_from_date_parsing",
        "loc": ["query", "start_date", "datetime"],
        "msg": "Input should be a valid datetime or date",
        "input": "ayer"}]}).encode()

    def urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 422, "Unprocessable",
                                     email.message.Message(), io.BytesIO(cuerpo))

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    with pytest.raises(client.OuraError) as exc:
        client.fetch("daily_sleep", "2026-08-01", "2026-08-01")
    m = str(exc.value)
    assert "start_date" in m
    assert "valid datetime" in m
    assert "'ayer'" in m                    # what was received, which is what one looks for
    assert "datetime_from_date_parsing" not in m   # the noise, gone


def test_the_string_form_of_detail_is_read_too(monkeypatch):
    cuerpo = json.dumps({"detail": "Start time is greater than end time"}).encode()

    def urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request",
                                     email.message.Message(), io.BytesIO(cuerpo))

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    with pytest.raises(client.OuraError, match="Start time is greater"):
        client.fetch("personal_info")


def test_an_unreadable_error_body_breaks_nothing(monkeypatch):
    def urlopen(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "Server Error",
                                     email.message.Message(), io.BytesIO(b"<html>"))

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    with pytest.raises(client.OuraError, match="500"):
        client.fetch("personal_info")


# ── `day`: the most common query shouldn't require writing a range ─────────
def test_day_is_the_same_as_start_equal_to_end(monkeypatch):
    _fake_oura([[{"day": "2026-08-09"}, {"day": "2026-08-10"}]], monkeypatch)
    from oura_mcp.server import oura_query
    f = getattr(oura_query, "fn", oura_query)
    r = f(collection="workout", day="2026-08-10")
    assert r["n"] == 1 and r["data"][0]["day"] == "2026-08-10"


def test_day_and_a_range_together_is_an_error(monkeypatch):
    """Mixing the two has no obvious interpretation, and choosing one silently is
    how wrong ranges slip through."""
    _fake_oura([[{}]], monkeypatch)
    from oura_mcp.server import oura_query
    f = getattr(oura_query, "fn", oura_query)
    assert "not both" in f(collection="workout", day="2026-08-10",
                           start="2026-08-01")["error"]


# ── Annotations: what the MCP client needs to know without asking ──────────
def test_every_tool_declares_itself_read_only():
    """Not a promise: there is no POST, no PUT and no DELETE anywhere in the
    package. Declaring it saves the client from confirming on every call, and
    Claude's connectors directory requires it."""
    import asyncio
    from oura_mcp.server import server
    tools = asyncio.run(server.list_tools())
    # Counted against the frozen set rather than a literal, which is how this
    # line came to say 3 while a fourth tool was being added.
    from tests.test_public_surface import TOOLS as ESPERADAS
    assert {t.name for t in tools} == ESPERADAS
    for t in tools:
        assert t.title, t.name
        assert t.annotations.read_only_hint is True, t.name
        assert t.annotations.destructive_hint is False, t.name
        # The data comes from an external service: the same call twice
        # can differ if the ring synced in between. Saying otherwise would
        # invite someone to memoize the response.
        assert t.annotations.open_world_hint is True, t.name


def test_there_is_not_a_single_write_in_the_package():
    """The read-only annotation has to stay true when someone adds code. This test
    is the one that finds out."""
    import pathlib
    raiz = pathlib.Path(__file__).parent.parent / "src" / "oura_mcp"
    for file in raiz.glob("*.py"):
        texto = file.read_text(encoding="utf-8")
        for verbo in ('"POST"', "'POST'", '"PUT"', "'PUT'", '"DELETE"', "'DELETE'",
                      '"PATCH"', "'PATCH'"):
            assert verbo not in texto, f"{file.name} trae {verbo}"


# ── Nothing may carry the token away ───────────────────────────────────────
def test_the_token_is_not_printed_by_accident():
    """A str with the token inside leaks through too many routes: the repr of the
    locals in a traceback, a debug print that was left behind, an f-string
    written in a hurry. It already cost a token once here."""
    s = client.Secret("abcdefghij")
    assert "abcdefghij" not in repr(s)
    assert "abcdefghij" not in str(s)
    assert "abcdefghij" not in f"{s}"
    assert "abcdefghij" not in "{}".format(s)
    assert "10" in repr(s)              # the length yes, which is what diagnoses
    assert s.reveal() == "abcdefghij"  # revealing it is explicit and greppable


def test_the_secret_knows_how_long_it_is():
    """`--check` reports the length of the token, never the token."""
    assert len(client.Secret("abc")) == 3



def test_the_error_never_carries_the_token(monkeypatch):
    """Error messages are what gets copied and pasted most. The token travels in a
    header and has no business ever leaving it."""
    monkeypatch.setenv("OURA_PAT", "token-secretisimo-12345")

    def revienta(req, timeout=None):
        raise client.urllib.error.HTTPError(req.full_url, 401, "no", {}, None)

    monkeypatch.setattr(client.urllib.request, "urlopen", revienta)
    with pytest.raises(client.OuraError) as e:
        client.fetch("personal_info")
    assert "token-secretisimo-12345" not in str(e.value)


def test_check_reports_the_length_of_the_token_not_the_token(monkeypatch):
    from oura_mcp import server
    monkeypatch.setenv("OURA_PAT", "token-secretisimo-12345")
    monkeypatch.setattr(server, "fetch",
                        lambda *a, **k: {"data": [{"age": 39, "email": "x@y.z"}]})
    r = server.check()
    texto = json.dumps(r)
    assert "token-secretisimo-12345" not in texto
    assert r["token_length"] == len("token-secretisimo-12345")
    # And from the response only the field NAMES, never the values.
    assert r["profile_fields"] == ["age", "email"]
    assert "x@y.z" not in texto and "39" not in texto


def test_the_token_can_come_from_a_file(monkeypatch, tmp_path):
    """An MCP server is registered in a config JSON, and putting the token there
    leaves it in the clear in a file that gets backed up, synced, and shared when
    asking for help."""
    f = tmp_path / "pat"
    f.write_text("token-from-file\n")
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.setenv("OURA_PAT_FILE", str(f))
    assert client._token().reveal() == "token-from-file"


def test_the_file_wins_over_the_variable(monkeypatch, tmp_path):
    f = tmp_path / "pat"
    f.write_text("del-file")
    monkeypatch.setenv("OURA_PAT", "de-la-variable")
    monkeypatch.setenv("OURA_PAT_FILE", str(f))
    assert client._token().reveal() == "del-file"


def test_an_empty_file_does_not_pass_as_a_token(monkeypatch, tmp_path):
    f = tmp_path / "pat"
    f.write_text("   \n")
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.setenv("OURA_PAT_FILE", str(f))
    with pytest.raises(client.OuraError, match="empty file"):
        client._token()


# ── The loop's third exit: a repeated `next_token` ─────────────────────────
def test_a_repeated_next_token_is_caught_as_a_cycle(monkeypatch):
    """It would be ironic to carry this here. Without detecting it the client made
    50 identical requests, returned 50 copies of the same record, and the warning
    said "shorten the range" — useless advice, because shortening does not stop
    the API from repeating itself. It also burned 49 requests against a rate
    limit Oura announces in no header."""
    llamadas = []

    def urlopen(req, timeout=None):
        llamadas.append(req.full_url)
        return _RespuestaFalsa(json.dumps(
            {"data": [{"day": "2026-08-01"}], "next_token": "ALWAYS-THE-SAME"}
        ).encode())

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    r = client.fetch("daily_sleep", "2026-08-01", "2026-08-01")
    assert len(llamadas) == 2, f"hizo {len(llamadas)} peticiones"
    assert "pagination_cycle" in r
    assert "truncated" not in r, "not truncation: the API is misbehaving"


def test_the_cycle_guard_does_not_get_in_the_way_of_normal_pagination(monkeypatch):
    """Distinct tokens on each page run their course to the end."""
    pages = [[{"i": n}] for n in range(6)]
    _fake_oura(pages, monkeypatch)
    r = client.fetch("heartrate", "2026-08-01T00:00:00Z", "2026-08-02T00:00:00Z")
    assert r["n"] == 6 and r["pages"] == 6
    assert "pagination_cycle" not in r


# ── Response shapes Oura shouldn't send, but just in case ──────────────────
def test_data_that_is_not_a_list_is_reported(monkeypatch):
    """Wrapping the whole envelope would turn that into "one record" shaped like
    `{"data": …}` that looks legitimate. Staying quiet about it would be the
    usual failure, committed by us."""
    def urlopen(req, timeout=None):
        return _RespuestaFalsa(json.dumps({"data": {"day": "2026-08-01"}}).encode())

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    with pytest.raises(client.OuraError, match="no interpretation is being invented"):
        client.fetch("daily_sleep", "2026-08-01", "2026-08-01")


def test_the_collections_without_an_envelope_still_work(monkeypatch):
    """`personal_info` and `ring_configuration` are not wrapped in `data`: the whole
    body is the record. It is told apart by the ABSENCE of the key."""
    def urlopen(req, timeout=None):
        return _RespuestaFalsa(json.dumps({"email": "x", "age": 1}).encode())

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    r = client.fetch("personal_info")
    assert r["n"] == 1 and r["data"][0]["age"] == 1


def test_an_empty_response_is_zero_records_not_one(monkeypatch):
    def urlopen(req, timeout=None):
        return _RespuestaFalsa(b"{}")

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x")
    assert client.fetch("personal_info")["n"] == 0


# ── Response size, which nobody was looking at ─────────────────────────────
def test_an_enormous_response_comments_on_itself(monkeypatch):
    """Measured: 30 days of `daily_activity` is 252,000 characters, and 87% of it is
    a single field (`met`, a per-minute MET series). A server handing over a
    quarter of a million characters without comment spends the asker's context on
    data they probably did not want."""
    gordo = {"day": "2026-08-01", "score": 80, "met": list(range(6000))}
    _fake_oura([[dict(gordo, day=f"2026-08-{d:02d}") for d in range(1, 6)]], monkeypatch)
    r = client.fetch("daily_activity", "2026-08-01", "2026-08-05")
    aviso = r["large_response"]
    assert aviso["heaviest_field"] == "met"
    assert aviso["percentage"] > 90
    assert "fields" in aviso["suggestion"]


def test_nothing_is_trimmed_on_its_own_initiative(monkeypatch):
    """The warning does NOT come with a trim. Cutting without being asked would be
    under-delivering, which is precisely what this package exists not to do."""
    gordo = {"day": "2026-08-01", "met": list(range(6000))}
    _fake_oura([[dict(gordo, day=f"2026-08-{d:02d}") for d in range(1, 6)]], monkeypatch)
    r = client.fetch("daily_activity", "2026-08-01", "2026-08-05")
    assert r["n"] == 5
    assert all(len(x["met"]) == 6000 for x in r["data"])


def test_nobody_is_nagged_who_already_chose_columns(monkeypatch):
    gordo = {"day": "2026-08-01", "met": list(range(6000))}
    _fake_oura([[dict(gordo, day=f"2026-08-{d:02d}") for d in range(1, 6)]], monkeypatch)
    r = client.fetch("daily_activity", "2026-08-01", "2026-08-05", fields=["met"])
    assert "large_response" not in r


def test_a_normal_response_carries_no_warning(monkeypatch):
    _fake_oura([[{"day": "2026-08-01", "score": 80}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-08-01", "2026-08-01")
    assert "large_response" not in r


# ── `n: 0`: the most common answer to the most common questions ────────────
def test_an_empty_query_explains_what_is_known(monkeypatch):
    """"how did I sleep last night?" and "am I recovered?" often return n=0, and
    that does not distinguish between not wearing the ring, it not having synced,
    a future date, or a missing permission. A model receiving `{"n": 0}` will
    answer "you did not sleep" with complete confidence, and may be wrong."""
    _fake_oura([[]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-01-01", "2026-01-02")
    assert "empty" in r
    assert "you didn't sleep" in r["empty"]["do_not_confuse"]


def test_a_future_range_is_reported(monkeypatch):
    import datetime
    manana = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
    _fake_oura([[]], monkeypatch)
    r = client.fetch("daily_sleep", manana, manana)
    assert any("future" in x for x in r["empty"]["what_we_know"])


def test_asking_up_to_today_warns_about_syncing(monkeypatch):
    """The number-one cause of a legitimate empty result: the ring has not synced."""
    import datetime
    hoy = datetime.date.today().isoformat()
    _fake_oura([[]], monkeypatch)
    r = client.fetch("daily_sleep", hoy, hoy)
    assert any("syncs" in x for x in r["empty"]["what_we_know"])


def test_nothing_is_explained_when_there_is_data(monkeypatch):
    _fake_oura([[{"day": "2026-01-01"}]], monkeypatch)
    assert "empty" not in client.fetch("daily_sleep", "2026-01-01", "2026-01-01")


def test_every_collection_declares_its_scope():
    """It tells «there is no data» from «you didn't grant that permission»: the
    two look identical (n=0) and lead to opposite conclusions."""
    from oura_mcp.collections import SCOPE_OF, COLLECTIONS
    assert set(SCOPE_OF) == set(COLLECTIONS)
    from oura_mcp.credentials import SCOPES
    assert set(SCOPE_OF.values()) <= set(SCOPES)


def test_the_instructions_carry_what_cannot_be_guessed():
    """They travel in every session: only what changes an answer goes in."""
    from oura_mcp.server import server
    ins = server.instructions
    for imprescindible in ("n: 0", "truncated", "continue_from", "start_datetime",
                           "large_response", "fields"):
        assert imprescindible in ins, imprescindible


def test_the_instructions_lead_with_whose_data_it_is():
    """`synthetic` was missing from the instructions entirely.

    They told a model to read `empty`, `truncated` and `large_response` and never
    mentioned the one key that says the numbers are not this person's — in the
    configuration that ships turned ON. The marker was in the response; nothing
    told the model it outranked everything else.

    It goes AHEAD of the four rather than among them: those are about whether the
    data is complete, this one is about whose it is. A wrong answer about
    completeness is incomplete. A wrong answer about ownership is fiction
    presented as someone's health.
    """
    from oura_mcp.server import server
    ins = server.instructions
    assert "synthetic" in ins
    # Ahead of the list, not buried in it.
    assert ins.index("synthetic") < ins.index("FOUR THINGS")
    assert "NOT this person's" in ins


# ── The sandbox as the first experience of someone who just installed ──────
def test_the_profile_in_sandbox_explains_instead_of_returning_404(monkeypatch):
    """The sandbox answers a bare 404 for `personal_info`. A "404: Not Found"
    to someone who has just installed says the server is broken, when what is
    actually happening is that Oura publishes no fake data for the one collection
    carrying email, age, weight and height."""
    monkeypatch.setenv("OURA_SANDBOX", "1")
    with pytest.raises(client.OuraError) as exc:
        client.fetch("personal_info")
    m = str(exc.value)
    assert "does not exist in Oura's sandbox" in m
    assert "Everything else works here" in m       # so it does not look like all failed
    assert "--authorize" in m                     # and where to go next


def test_outside_the_sandbox_the_profile_is_requested_normally(monkeypatch):
    monkeypatch.delenv("OURA_SANDBOX", raising=False)
    _fake_oura([[{"email": "x"}]], monkeypatch)
    assert client.fetch("personal_info")["n"] == 1


def test_only_personal_info_is_missing_from_the_sandbox():
    """If Oura adds or drops one, the weekly drift job says so."""
    from oura_mcp.collections import COLLECTIONS, WITHOUT_SANDBOX
    assert WITHOUT_SANDBOX == {"personal_info"}
    assert WITHOUT_SANDBOX <= set(COLLECTIONS)



def test_a_recovered_429_says_so_in_the_response(monkeypatch):
    """A retry that SUCCEEDS used to leave no trace at all.

    The caller waited, the answer came back clean, and nothing said Oura had
    refused. The data is correct, so this isn't the same bug as the four this
    package was built for — but being throttled is a fact about the NEXT query,
    not this one. A model that doesn't know it was just refused will happily ask
    for another fifty pages, and that is the request that fails.
    """
    dormidas = []
    _falla_n_veces(monkeypatch, 2, dormidas=dormidas)
    r = client.fetch("daily_sleep", "2026-01-01", "2026-01-02")

    assert r["n"] == 1, "the data still arrives complete"
    aviso = r["rate_limited"]
    assert "429" in aviso
    assert "complete" in aviso, "it must not read as though data were lost"
    assert "smaller" in aviso or "wait" in aviso, "it has to say what to do next"


def test_a_clean_request_carries_no_rate_limit_notice(monkeypatch):
    """Otherwise it rides on every answer and stops being read."""
    _fake_oura([[{"i": 1}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-01-01", "2026-01-02")
    assert "rate_limited" not in r


def test_fields_accepts_a_comma_separated_string(monkeypatch):
    """THE MOST LIKELY MISTAKE ON THIS TOOL.

    Declared as `list[str]`, a model sending `"day,score"` got back:

        Input should be a valid list [type=list_type, input_value='day,score']
        For further information visit https://errors.pydantic.dev/2.13/v/list_type

    Technically correct, and a link to pydantic's website is not an answer — it
    is exactly the kind of response this package exists to stop shipping. No Oura
    field name contains a comma, so splitting is unambiguous and costs nothing.
    """
    llamadas = _fake_oura([[{"day": "2026-01-01", "score": 70}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-01-01", "2026-01-02", fields="day, score")

    assert "fields=day%2Cscore" in llamadas[0], "both fields must reach Oura"
    assert "ignored_fields" not in r, "splitting must not invent missing fields"
    assert "fields_split" in r, "reinterpreting input has to be said out loud"


def test_a_list_of_fields_is_not_announced_as_split(monkeypatch):
    """The notice is for the case that was reinterpreted. On the correct call it
    would just be noise."""
    _fake_oura([[{"day": "2026-01-01", "score": 70}]], monkeypatch)
    r = client.fetch("daily_sleep", "2026-01-01", "2026-01-02",
                     fields=["day", "score"])
    assert "fields_split" not in r


def test_a_bare_date_on_a_datetime_collection_means_the_whole_day(monkeypatch):
    """«What was my heart rate on January 1st» returned nothing.

    `heartrate` and `ring_battery_level` take `start_datetime`/`end_datetime`,
    and a bare `YYYY-MM-DD` went through untouched: `start_datetime=2026-01-01&
    end_datetime=2026-01-01` is an interval of NO DURATION. Oura returned zero
    records and the empty-reason blamed Oura — "the query succeeded; Oura has no
    records in that range" — for a window this client had made empty itself.

    This package's own thesis committed by this package: the answer looked right
    and wasn't, with the explanation pointing away from the cause.
    """
    llamadas = _fake_oura([[{"timestamp": "2026-01-01T10:00:00+00:00", "bpm": 60}]],
                          monkeypatch)
    r = client.fetch("heartrate", "2026-01-01", "2026-01-01")

    url = llamadas[0]
    assert "start_datetime=2026-01-01T00%3A00%3A00" in url, url
    assert "end_datetime=2026-01-01T23%3A59%3A59" in url, url
    assert r["n"] == 1


def test_an_explicit_time_is_left_exactly_as_given(monkeypatch):
    """Widening only fills in what wasn't said. Someone who asked for a
    two-hour window gets a two-hour window."""
    llamadas = _fake_oura([[]], monkeypatch)
    client.fetch("heartrate", "2026-01-01T08:00:00", "2026-01-01T10:00:00")
    assert "start_datetime=2026-01-01T08%3A00%3A00" in llamadas[0]
    assert "end_datetime=2026-01-01T10%3A00%3A00" in llamadas[0]


def test_date_collections_are_untouched_by_the_widening(monkeypatch):
    """`daily_sleep` still gets dates with the ±2-day margin, not timestamps."""
    llamadas = _fake_oura([[]], monkeypatch)
    client.fetch("daily_sleep", "2026-01-05", "2026-01-06")
    assert "start_date=2026-01-03" in llamadas[0]
    assert "T00" not in llamadas[0]


def test_the_secret_stays_hidden_through_every_escape_route():
    """A token has already leaked here once, through a traceback.

    The lesson wasn't «be more careful» — care can't be sustained by hand. So
    every route a string can take out of a Python object is checked, not just
    `repr`: the TypeScript half had three escape routes and only two were
    covered, and the uncovered one was `nodejs.util.inspect.custom`, which is
    exactly the one that fires in a stack trace.
    """
    import json
    import traceback

    s = client.Secret("TOKEN-THAT-MUST-NOT-LEAK")
    for salida in (repr(s), str(s), f"{s}", "%s" % s, "{}".format(s)):
        assert "MUST-NOT-LEAK" not in salida, salida

    # `json` must refuse rather than invent a serialization.
    with pytest.raises(TypeError):
        json.dumps({"s": s})

    # The scar itself: an exception carrying it, formatted.
    try:
        raise ValueError(f"algo con {s}")
    except ValueError:
        assert "MUST-NOT-LEAK" not in traceback.format_exc()

    # And still retrievable on purpose, which is the whole point.
    assert s.reveal() == "TOKEN-THAT-MUST-NOT-LEAK"


# ── CSV with values that shift columns ─────────────────────────────────────
# `tag` and `enhanced_tag` carry `comment`: text the person typed. Commas,
# quotes and newlines are not edge cases there, they are Tuesday. A CSV that
# escapes them wrong doesn't fail — it shifts every column to the right, and the
# numbers that come out are someone else's field read under this one's name.
@pytest.mark.parametrize("nombre,valor", [
    ("a comma", "ran 5k, felt great"),
    ("quotes", 'they said "excellent"'),
    ("a newline", "line1\nline2"),
    ("CRLF", "a\r\nb"),
    ("a lone quote", '"'),
    ("a semicolon and tab", "a;b\tc"),
    # A LONE CARRIAGE RETURN, the one that reached CI red. A reader that ends a
    # row on a bare `\r` — Excel among them — splits the row and shifts every
    # later column. TypeScript let it through first; then Python did too, on
    # 3.10 only, because `csv.writer` began quoting it in 3.11. This assertion
    # fires only on the version that gets it wrong — green on the developer's
    # 3.13, red in CI for six runs — so the one below pins the bytes instead.
    ("a lone carriage return", "a\rb"),
])
def test_csv_survives_free_text_and_reads_back_identical(nombre, valor):
    import csv as _csv
    import io as _io

    data = [{"day": "2026-01-01", "comment": valor, "score": 73}]
    texto, columnas, _ = client.to_csv(data)

    filas = list(_csv.DictReader(_io.StringIO(texto)))
    assert len(filas) == 1, f"{nombre}: the row count changed"
    assert set(filas[0]) == set(columnas), f"{nombre}: the columns shifted"
    assert filas[0]["comment"] == valor, f"{nombre}: the value came back changed"
    assert filas[0]["score"] == "73", f"{nombre}: a NUMBER moved column"


@pytest.mark.parametrize("nombre,valor,esperado", [
    ("a lone carriage return", "a\rb", '"a\rb"'),
    ("a newline", "a\nb", '"a\nb"'),
    ("CRLF", "a\r\nb", '"a\r\nb"'),
    ("a comma", "a,b", '"a,b"'),
    ("a quote", 'a"b', '"a""b"'),
    # Quoting what needs no quotes is not free: `heartrate` is ~37,000 records a
    # month and two characters a cell is real weight in a context window.
    ("nothing worth quoting", "a;b\tc", "a;b\tc"),
])
def test_csv_quotes_exactly_these_bytes(nombre, valor, esperado):
    """THE BYTES, not the round trip.

    The test above reads the CSV back with the same stdlib that wrote it, so
    when the writer stopped quoting `\\r` on Python 3.10 the failure only
    appeared on 3.10 — green here, red in CI, for six runs. Written as the exact
    expected output it fails on every interpreter or none, which is the only
    useful way to state a rule two implementations have to agree on.
    """
    texto, _, _ = client.to_csv([{"day": "2026-01-01", "comment": valor}])
    assert texto == f"day,comment\n2026-01-01,{esperado}\n", nombre


def test_csv_keeps_nested_structures_in_one_cell():
    """`contributors` is a dict and `hr_5min` a list. Flattening them would
    invent columns that differ per record; leaving them as JSON in one cell
    keeps the table rectangular and the data recoverable."""
    import csv as _csv
    import io as _io

    data = [{"day": "2026-01-01", "contributors": {"deep": 90, "rem": 70}}]
    texto, columnas, _ = client.to_csv(data)
    fila = list(_csv.DictReader(_io.StringIO(texto)))[0]
    assert set(fila) == set(columnas)
    assert json.loads(fila["contributors"]) == {"deep": 90, "rem": 70}


# ── 403: Oura answering «did you grant that permission?» ───────────────────
def test_a_403_names_the_scope_instead_of_restating_the_status(monkeypatch):
    """It used to answer `Oura responded 403: Forbidden`.

    `SCOPE_OF` exists in this package for exactly one purpose — telling «there is
    no data» apart from «you didn't grant that permission» — and a 403 is Oura
    ANSWERING that question. It was the one moment the table wasn't consulted.
    """
    def urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden",
                                     email.message.Message(),
                                     io.BytesIO(b'{"detail":"Forbidden"}'))

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x" * 32)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)

    with pytest.raises(OuraError) as e:
        client.fetch("workout", "2026-01-01", "2026-01-05")
    msg = str(e.value)
    assert "`workout` scope" in msg, msg
    assert "NOT «no data»" in msg, "the two must not be confusable"
    # BOTH DOCUMENTED CAUSES. Oura's spec says a 403 «usually means the user's
    # subscription to Oura has expired» — so naming only the scope sends that
    # person to re-approve a permission they already hold.
    assert "subscription" in msg, msg


def test_a_403_with_oauth_says_which_scopes_you_actually_have(monkeypatch, tmp_path):
    """With OAuth the granted list is readable, so the answer can be exact
    instead of probable. Someone staring at an empty result needs to know which
    of the two worlds they're in, and «you granted: daily» settles it."""
    monkeypatch.setenv("OURA_CREDENTIALS", str(tmp_path / "c.json"))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.delenv("OURA_PAT_FILE", raising=False)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)

    from oura_mcp import credentials as cr
    cr.save(cr.Credentials(client.Secret("A"), client.Secret("R"),
                           time.time() + 3600, ("daily",)))

    def urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden",
                                     email.message.Message(), io.BytesIO(b"{}"))

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)

    with pytest.raises(OuraError) as e:
        client.fetch("workout", "2026-01-01", "2026-01-05")
    msg = str(e.value)
    assert "`workout` scope" in msg
    assert "you granted: daily" in msg, msg
    assert "--authorize" in msg, "it has to say what to do next"


def test_a_401_still_talks_about_the_token_not_about_scopes(monkeypatch):
    """Expired and unauthorized are different problems with different fixes;
    blurring them sends someone to re-approve permissions they already have."""
    def urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized",
                                     email.message.Message(), io.BytesIO(b"{}"))

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x" * 32)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)

    with pytest.raises(OuraError) as e:
        client.fetch("workout", "2026-01-01", "2026-01-05")
    msg = str(e.value)
    assert "401" in msg and "scope" not in msg
    # THE ACTIONABLE HALF, which was unguarded: deleting the whole 401 branch
    # left the generic `Oura responded 401` fallback, and that satisfied both
    # assertions above. A status code is not advice.
    assert "expire" in msg, msg


def test_an_empty_response_names_the_scope_you_did_not_grant(monkeypatch, tmp_path):
    """The 403 path had a test and this one did not.

    They are different Oura behaviours: a 403 is a refusal, an empty 200 is
    silence. `_missing_scope` was extracted precisely so the refusal could reuse
    what the silence already knew — and the silence was the untested half.

    Someone staring at `n: 0` has two possible worlds, «there is no data» and
    «you never granted that permission», and this sentence is the only thing
    that tells them which one they are in.
    """
    monkeypatch.setenv("OURA_CREDENTIALS", str(tmp_path / "c.json"))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.delenv("OURA_PAT_FILE", raising=False)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)

    from oura_mcp import credentials as cr
    cr.save(cr.Credentials(client.Secret("A"), client.Secret("R"),
                           time.time() + 3600, ("daily",)))

    _fake_oura([[]], monkeypatch)
    monkeypatch.delenv("OURA_PAT", raising=False)      # _fake_oura sets one
    r = client.fetch("workout", "2026-01-01", "2026-01-05")

    razones = " ".join(r["empty"]["what_we_know"])
    assert "`workout` scope" in razones, razones
    assert "--authorize" in razones, "it has to say what to do next"


def test_a_prefixed_grant_does_not_invent_a_missing_scope(monkeypatch, tmp_path):
    """The case users actually hit: Oura now grants `extapi:workout`, the day is
    simply empty, and the reply must not send them to re-authorize a scope they
    have. The unprefixed scope they did NOT grant must still be named."""
    monkeypatch.setenv("OURA_CREDENTIALS", str(tmp_path / "c.json"))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.delenv("OURA_PAT_FILE", raising=False)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)

    from oura_mcp import credentials as cr
    cr.save(cr.Credentials(client.Secret("A"), client.Secret("R"),
                           time.time() + 3600, ("extapi:daily", "extapi:workout")))

    _fake_oura([[], []], monkeypatch)
    monkeypatch.delenv("OURA_PAT", raising=False)      # _fake_oura sets one
    r = client.fetch("workout", "2026-01-01", "2026-01-05")
    assert "scope" not in " ".join(r["empty"]["what_we_know"])

    r = client.fetch("session", "2026-01-01", "2026-01-05")
    assert "`session` scope" in " ".join(r["empty"]["what_we_know"])


def test_the_status_does_not_list_prefixed_grants_as_ungranted(monkeypatch, tmp_path):
    monkeypatch.setenv("OURA_CREDENTIALS", str(tmp_path / "c.json"))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    monkeypatch.delenv("OURA_PAT", raising=False)
    monkeypatch.delenv("OURA_PAT_FILE", raising=False)

    from oura_mcp import credentials as cr, server
    cr.save(cr.Credentials(client.Secret("A"), client.Secret("R"), time.time() + 3600,
                           tuple("extapi:" + a for a in cr.SCOPES)))
    assert server._oauth_state()["ungranted_scopes"] == []


def test_a_negative_retry_after_does_not_crash(monkeypatch):
    """`Retry-After: -1` reached `time.sleep(-1)`, which raises ValueError — not
    an OuraError, so the tool's handler didn't catch it and the call died with a
    raw traceback. A hostile or buggy header should never be able to do that."""
    m = email.message.Message()
    m["Retry-After"] = "-1"
    e = urllib.error.HTTPError("u", 429, "x", m, io.BytesIO(b"{}"))
    espera = client._requested_wait(e, 0)
    assert espera >= 0, espera
    time.sleep(espera)      # the actual call that used to raise


def test_an_impossible_date_is_refused_before_the_request(monkeypatch):
    """`2026-02-29` is not a date. 2026 is not a leap year, and a model asking
    for «February 29th» is not rare.

    TypeScript rolled it over to March 1st, built the window around the wrong
    day, discarded every record in the trim because none was stamped
    2026-02-29, and answered `n: 0` with «the query succeeded; Oura has no
    records in that range». Every word of that false. `2026-13-01` became
    December.

    Python passed it through and let Oura's 422 explain — defensible, and it
    spent a round trip to say what is knowable offline. Both refuse now, with
    the same sentence, before anything reaches the network.
    """
    llamadas = _fake_oura([[]], monkeypatch)
    for malo in ("2026-02-29", "2026-06-31", "2026-13-01"):
        with pytest.raises(OuraError) as e:
            client.fetch("daily_sleep", malo, malo)
        assert "not a real date" in str(e.value), malo
    assert llamadas == [], "an impossible date reached the network"


def test_a_real_leap_day_still_works(monkeypatch):
    """2024 WAS a leap year. Refusing the impossible must not refuse the real."""
    _fake_oura([[{"day": "2024-02-29"}]], monkeypatch)
    r = client.fetch("daily_sleep", "2024-02-29", "2024-02-29")
    assert r["n"] == 1


def test_latest_with_a_date_is_a_contradiction_and_says_so(monkeypatch):
    """It used to drop the dates without a word.

    `latest=true` skips the date block entirely, so «my most recent heart rate
    ON JULY 3rd» sent `?latest=true` and answered with the most recent sample
    EVER — presented as an answer to the dated question, with no warning key.

    That is the exact family this package refuses `latest` on seventeen
    collections for, committed by the parameter that refusal was about.
    """
    llamadas = _fake_oura([[{"timestamp": "2026-07-03T10:00:00+00:00"}]], monkeypatch)
    with pytest.raises(OuraError) as e:
        client.fetch("heartrate", "2026-07-03", "2026-07-03", latest=True)
    msg = str(e.value)
    assert "contradiction" in msg
    assert "Drop `latest`" in msg, "it has to say what to do instead"
    assert llamadas == [], "the contradictory query reached the network"


def test_latest_alone_still_works(monkeypatch):
    """Refusing the combination must not break the parameter."""
    llamadas = _fake_oura([[{"timestamp": "2026-07-03T10:00:00+00:00"}]], monkeypatch)
    r = client.fetch("heartrate", latest=True)
    assert r["n"] == 1 and "latest=true" in llamadas[0]


def test_a_403_names_the_subscription_before_the_scope(monkeypatch):
    """Oura's own spec: «Usually means the user's subscription to Oura has
    expired.» We told people to grant a scope — the less likely cause — and
    someone whose membership lapsed cannot fix that by re-authorizing anything.

    Order matters, so this asserts it: subscription first, because Oura says
    that is the common one.
    """
    def urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden",
                                     email.message.Message(), io.BytesIO(b"{}"))

    monkeypatch.setattr(client.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("OURA_PAT", "x" * 32)
    monkeypatch.delenv("OURA_SANDBOX", raising=False)

    with pytest.raises(OuraError) as e:
        client.fetch("workout", "2026-01-01", "2026-01-05")
    msg = str(e.value)
    assert msg.index("subscription") < msg.index("scope"), msg


def test_truncated_heartrate_resumes_on_the_partial_day(monkeypatch):
    rows = [{"timestamp": f"2026-01-0{day}T{hour:02}:00:00Z"}
            for day in (1, 2, 3) for hour in (0, 12)]
    _fake_oura([rows[:3], rows[3:]], monkeypatch)
    first = client.fetch("heartrate", "2026-01-01", "2026-01-03", page_limit=1)
    cursor = first["continue_from"]
    assert cursor == "2026-01-02"
    assert f"`start` set to {cursor}" in first["truncated"]
    _fake_oura([rows[2:]], monkeypatch)
    rest = client.fetch("heartrate", cursor, "2026-01-03")
    assert [r for r in first["data"] if client.day_of(r) < cursor] + rest["data"] == rows


@pytest.mark.parametrize("date", ["20260101", "2026-W01-4"])
@pytest.mark.parametrize("collection", ["daily_sleep", "heartrate"])
def test_noncanonical_date_rejected_before_request(monkeypatch, date, collection):
    calls = _fake_oura([[{"day": "2026-01-01"}]], monkeypatch)
    with pytest.raises(OuraError, match="YYYY-MM-DD"):
        client.fetch(collection, date, date)
    assert not calls


@pytest.mark.parametrize("side", ["start", "end"])
@pytest.mark.parametrize("collection", ["daily_sleep", "heartrate"])
def test_noncanonical_date_on_one_side_rejected(monkeypatch, side, collection):
    """Each side has its own check: a bad `start` with a good `end` (and the
    reverse) still fails before the network. The compact dates are picked to
    sort INSIDE the range, so the backwards-range check cannot catch them."""
    calls = _fake_oura([[{"day": "2026-01-01"}]], monkeypatch)
    bad = {"start": "20251231", "end": "20260103"}[side]
    dates = {"start": "2026-01-01", "end": "2026-01-02", side: bad}
    with pytest.raises(OuraError, match="YYYY-MM-DD"):
        client.fetch(collection, dates["start"], dates["end"])
    assert not calls
