"""Tests for OAuth2 credential storage and rotation.

THEY NEVER TOUCH THE NETWORK. The token endpoint is replaced by a fake one.

What is tested here is not "saving a JSON": it is that the window where the old
refresh token has died and the new one is not yet saved stays as short as
possible, and that a half-written file never exists. Oura invalidates the refresh
token the moment it is exchanged; getting this wrong locks the user out of their
own account until they authorize from the browser again.
"""

import email.message
import urllib.error
import http.client
import io
import json
import os
import stat
import time

import pytest

from oura_mcp import credentials as cr
from oura_mcp.client import OuraError, Secret


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """Each test gets its own file, and nobody's keychain is touched."""
    monkeypatch.setenv("OURA_CREDENTIALS", str(tmp_path / "cred.json"))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    return tmp_path


class _RespuestaFalsa(io.BytesIO):
    """A urlopen response: a BytesIO that works as a context manager."""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _cred(refresh_token="R1", expires_at=None, scopes=("daily",)):
    return cr.Credentials(
        access=Secret("A1"),
        refresh_token=Secret(refresh_token) if refresh_token else None,
        expires_at=time.time() + 3600 if expires_at is None else expires_at,
        scopes=scopes,
    )


# ── Saving ─────────────────────────────────────────────────────────────────
def test_the_file_ends_up_at_600():
    path = cr.save(_cred())
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600, oct(mode)


def test_the_directory_ends_up_at_700(_isolate, monkeypatch):
    monkeypatch.setenv("OURA_CREDENTIALS", str(_isolate / "hondo" / "cred.json"))
    path = cr.save(_cred())
    mode = stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode)
    assert mode == 0o700, oct(mode)


def test_round_trip():
    cr.save(_cred(scopes=("daily", "heartrate")))
    leida = cr.load()
    assert leida.access.reveal() == "A1"
    assert leida.refresh_token.reveal() == "R1"
    assert leida.scopes == ("daily", "heartrate")


def test_no_file_means_no_credentials():
    assert cr.load() is None


def test_a_corrupt_file_says_what_to_do(_isolate):
    path = _isolate / "cred.json"
    path.write_text("{no es json")
    with pytest.raises(OuraError, match="authorize again"):
        cr.load()


def test_no_debris_is_left_if_it_fails_mid_write(_isolate, monkeypatch):
    """A half-written credentials file is worse than none: the old refresh token
    has already been consumed and the new one was the only thing that could save
    the session."""
    def revienta(*a, **k):
        raise OSError("disco lleno")

    monkeypatch.setattr(cr.os, "replace", revienta)
    with pytest.raises(OSError):
        cr.save(_cred())
    sobras = [p for p in os.listdir(_isolate) if p.startswith(".cred-")]
    assert sobras == [], sobras


def test_forget_does_not_fail_when_there_was_nothing():
    cr.forget()          # no exception
    cr.save(_cred())
    cr.forget()
    assert cr.load() is None


# ── Nothing may print the tokens ───────────────────────────────────────────
def test_the_credentials_repr_carries_no_tokens():
    """`Secret` protects itself, but a dataclass with an automatic repr would print
    them on its own."""
    c = _cred()
    assert "A1" not in repr(c)
    assert "R1" not in repr(c)
    assert "valid for" in repr(c)


def test_the_saved_file_is_not_readable_by_others(_isolate):
    """Obvious, which is why it is worth testing: the contents DO carry the tokens
    in the clear, and the only thing protecting them is the file mode."""
    path = cr.save(_cred())
    assert "R1" in open(path).read()
    assert stat.S_IMODE(os.stat(path).st_mode) & 0o077 == 0


# ── Expiry ─────────────────────────────────────────────────────────────────
def test_a_token_that_expires_in_three_seconds_is_already_expired():
    """The request launched with it will arrive late."""
    assert _cred(expires_at=time.time() + 3).expired()
    assert not _cred(expires_at=time.time() + 3600).expired()


# ── The rotation: where the session is lost if done wrong ──────────────────
def _fake_token_endpoint(monkeypatch, respuesta, registrar=None):
    def postear(data):
        if registrar is not None:
            registrar.append(data)
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta

    monkeypatch.setattr(cr, "_post", postear)


def test_the_refresh_saves_before_it_returns(monkeypatch):
    """THE LINE THAT MATTERS. Oura invalidates the refresh token the moment it is
    exchanged; between the response and the save there is a window where the old
    one has died and the new one does not exist on disk. This test pins that
    window as short as possible: by the time it returns, it is already saved."""
    _fake_token_endpoint(monkeypatch, {"access_token": "A2", "refresh_token": "R2",
                                  "expires_in": 3600, "scope": "daily"})
    devuelta = cr.refresh(_cred(), "id", "the-secret")
    en_disco = cr.load()
    assert devuelta.refresh_token.reveal() == "R2"
    assert en_disco.refresh_token.reveal() == "R2"      # it was already saved


def test_the_refresh_sends_the_old_token(monkeypatch):
    enviados = []
    _fake_token_endpoint(monkeypatch, {"access_token": "A2", "refresh_token": "R2",
                                  "expires_in": 3600}, registrar=enviados)
    cr.refresh(_cred(refresh_token="R1"), "id", "the-secret")
    assert enviados[0]["grant_type"] == "refresh_token"
    assert enviados[0]["refresh_token"] == "R1"


def test_if_another_process_already_refreshed_the_session_is_not_lost(monkeypatch):
    """Two MCP tools called in parallel is a real case. The one that loses the race
    sees a 400 even though the session is alive, already renewed by the other."""
    cr.save(cr.Credentials(access=Secret("A9"), refresh_token=Secret("R9"),
                               expires_at=time.time() + 3600, scopes=("daily",)))
    _fake_token_endpoint(monkeypatch, OuraError("Oura rejected the exchange (400)"))
    recuperada = cr.refresh(_cred(refresh_token="R1"), "id", "the-secret")
    assert recuperada.access.reveal() == "A9"


def test_if_it_fails_and_nothing_is_saved_it_propagates(monkeypatch):
    _fake_token_endpoint(monkeypatch, OuraError("Oura rejected the exchange (400)"))
    with pytest.raises(OuraError, match="400"):
        cr.refresh(_cred(), "id", "the-secret")


def test_without_a_refresh_token_it_says_to_authorize(monkeypatch):
    with pytest.raises(OuraError, match="authorize again"):
        cr.refresh(_cred(refresh_token=None), "id", "the-secret")


def test_the_granted_scopes_are_saved_not_the_requested_ones(monkeypatch):
    """The consent screen returns what the user ACCEPTED, which is not always what
    was asked for. The self-check relies on this."""
    _fake_token_endpoint(monkeypatch, {"access_token": "A2", "refresh_token": "R2",
                                  "expires_in": 3600, "scope": "daily personal"})
    nueva = cr.refresh(_cred(scopes=("daily", "heartrate", "spo2")), "id", "s")
    assert nueva.scopes == ("daily", "personal")


def test_a_response_without_access_token_is_an_error(monkeypatch):
    _fake_token_endpoint(monkeypatch, {"token_type": "Bearer"})
    with pytest.raises(OuraError, match="without `access_token`"):
        cr.refresh(_cred(), "id", "the-secret")


def test_exchanging_the_code_saves_too(monkeypatch):
    enviados = []
    _fake_token_endpoint(monkeypatch, {"access_token": "A1", "refresh_token": "R1",
                                  "expires_in": 3600}, registrar=enviados)
    cr.exchange_code("the-code", "id", "the-secret")
    assert enviados[0]["grant_type"] == "authorization_code"
    assert enviados[0]["code"] == "the-code"
    assert cr.load().access.reveal() == "A1"


def test_the_default_redirect_has_a_trailing_slash():
    """Not style: Oura's portal rejects `…/callback` with `invalid_redirect_uri`
    and accepts `…/callback/`."""
    assert cr.DEFAULT_REDIRECT.endswith("/callback/")


# ── Paths someone would actually write ─────────────────────────────────────
def test_a_bare_relative_path_does_not_blow_up(tmp_path, monkeypatch):
    """`OURA_CREDENTIALS=cred.json` left the directory as an empty string and blew
    up the save with `FileNotFoundError: ''`, which explains nothing. It would
    also have made the credentials depend on the directory the server was started
    from — which in an MCP client is not the one you think."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OURA_CREDENTIALS", "cred.json")
    path = cr.save(_cred())
    assert os.path.isabs(path)
    assert cr.load().refresh_token.reveal() == "R1"


def test_the_path_is_always_absolute(monkeypatch):
    monkeypatch.setenv("OURA_CREDENTIALS", "~/x/cred.json")
    assert os.path.isabs(cr.credentials_path())


# ── The keychain path, which nothing exercised ─────────────────────────────
# It was the least-covered code in the package and it is where someone's OAuth
# secret lives. The `_isolate` fixture sets OURA_NO_KEYCHAIN so no real keychain
# is ever touched; these tests re-enable it against a fake.
class _FakeKeyring:
    """A keychain in a dict. `falla` makes every write raise, like a machine
    with keyring installed and no backend configured."""

    def __init__(self, falla=False):
        self.store: dict[tuple[str, str], str] = {}
        self.falla = falla
        self.deleted: list[tuple[str, str]] = []

    def set_password(self, service, account, value):
        if self.falla:
            raise RuntimeError("no backend")
        self.store[(service, account)] = value

    def get_password(self, service, account):
        return self.store.get((service, account))

    def delete_password(self, service, account):
        self.deleted.append((service, account))
        self.store.pop((service, account), None)


@pytest.fixture
def keyring_falso(monkeypatch):
    kr = _FakeKeyring()
    monkeypatch.delenv("OURA_NO_KEYCHAIN", raising=False)
    monkeypatch.setattr(cr, "_keyring", lambda: kr)
    return kr


def test_the_keychain_is_preferred_and_the_file_is_removed(keyring_falso, _isolate):
    """A file left behind after a keychain save is a DEAD SECRET ON DISK.

    `load()` prefers the keychain, so that file would never be read again — and
    the refresh token inside it was already consumed. A secret nobody uses is
    still a secret somebody can read.
    """
    ruta = cr.credentials_path()
    # Put a file there first, the way a version without keychain support left it.
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write("{}")

    assert cr.save(_cred(refresh_token="NUEVO")) == "keychain"
    assert not os.path.exists(ruta), "the file survived a keychain save"
    assert "NUEVO" in keyring_falso.store[(cr._KEYCHAIN_SERVICE, cr._KEYCHAIN_ACCOUNT)]


def test_it_reads_back_what_it_wrote_to_the_keychain(keyring_falso):
    cr.save(_cred(refresh_token="R-LLAVERO", scopes=("daily", "heartrate")))
    leido = cr.load()
    assert leido is not None
    assert leido.refresh_token.reveal() == "R-LLAVERO"
    assert leido.scopes == ("daily", "heartrate")


def test_a_keychain_that_refuses_falls_back_to_the_file(monkeypatch, _isolate):
    """`keyring` imports fine on machines with no backend configured and then
    raises on write. Falling back is the difference between «authorize again»
    and «it just worked»."""
    roto = _FakeKeyring(falla=True)
    monkeypatch.delenv("OURA_NO_KEYCHAIN", raising=False)
    monkeypatch.setattr(cr, "_keyring", lambda: roto)

    destino = cr.save(_cred(refresh_token="R-ARCHIVO"))
    assert destino != "keychain"
    assert os.path.exists(destino)
    assert stat.S_IMODE(os.stat(destino).st_mode) == 0o600
    assert cr.load().refresh_token.reveal() == "R-ARCHIVO"


def test_forget_clears_the_keychain_as_well_as_the_file(keyring_falso):
    """Erasing only one of the two leaves a working credential behind, which is
    the opposite of what someone asking to forget them wants."""
    cr.save(_cred())
    cr.forget()
    assert (cr._KEYCHAIN_SERVICE, cr._KEYCHAIN_ACCOUNT) in keyring_falso.deleted
    assert cr.load() is None


def test_oura_s_rejection_reaches_the_person_who_is_stuck(monkeypatch):
    """Oura answers `{"error": ..., "error_description": ...}` and the
    description is the actionable half — «Invalid client_id.» Left inside raw
    JSON it forces whoever is ALREADY stuck to parse a payload to find out what
    they typed wrong."""
    import urllib.error

    def urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(
            cr.TOKEN_URL, 400, "Bad Request", None,
            io.BytesIO(json.dumps({"error": "invalid_client",
                                   "error_description": "Invalid client_id."}).encode()))

    monkeypatch.setattr(cr.urllib.request, "urlopen", urlopen)
    with pytest.raises(OuraError) as e:
        cr._post({"grant_type": "refresh_token"})
    assert "Invalid client_id." in str(e.value)
    assert "400" in str(e.value)


def test_an_unreadable_rejection_still_says_the_status(monkeypatch):
    """An HTML error page must not turn into a traceback: the status code alone
    is still worth something."""
    import urllib.error

    def urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(cr.TOKEN_URL, 502, "Bad Gateway", None,
                                     io.BytesIO(b"<html>nginx</html>"))

    monkeypatch.setattr(cr.urllib.request, "urlopen", urlopen)
    with pytest.raises(OuraError) as e:
        cr._post({"grant_type": "refresh_token"})
    assert "502" in str(e.value)


def test_an_unreachable_oura_is_not_a_traceback(monkeypatch):
    import urllib.error

    def urlopen(req, timeout=None):  # noqa: ARG001
        raise urllib.error.URLError("nombre o servicio desconocido")

    monkeypatch.setattr(cr.urllib.request, "urlopen", urlopen)
    with pytest.raises(OuraError) as e:
        cr._post({"grant_type": "refresh_token"})
    assert "could not reach Oura" in str(e.value)



@pytest.mark.parametrize("failure", [
    TimeoutError(), ConnectionResetError(), http.client.IncompleteRead(b""),
    b"<html>proxy</html>", b"\xff", b"[]", b"null", b'"ok"',
])
def test_an_unreadable_token_answer_is_an_oura_error(monkeypatch, failure):
    """A 200 whose body cannot be read, or is not a JSON object, must not
    escape as a raw exception: refresh only falls back to the session another
    process saved when the failure is an OuraError (#27)."""

    class Rota(_RespuestaFalsa):
        def read(self, *a):
            if isinstance(failure, bytes):
                return failure
            raise failure

    monkeypatch.setattr(cr.urllib.request, "urlopen",
                        lambda req, timeout=None: Rota())
    with pytest.raises(OuraError) as e:
        cr._post({"grant_type": "refresh_token"})
    assert "proxy" not in str(e.value)


# ── Two tool calls at once, after the token expired ────────────────────────
def test_two_threads_refreshing_exchange_the_token_once(monkeypatch):
    """Oura's refresh token is SINGLE USE, and MCP tools run concurrently.

    Two queries arriving after expiry started two exchanges of the same token:
    the first won and the second came back «Refresh token already used» — a
    failure the person cannot act on, reading like corruption, on a query that
    had nothing wrong with it.

    A recovery already existed (reload and use whatever another refresher
    saved), but it is ITSELF a race: it only works if the winner finished
    writing before the loser finished reading. The fake endpoint below sleeps on
    purpose so the race is reliable rather than occasional.
    """
    import threading

    usados = set()
    llamadas = []
    cerrojo = threading.Lock()

    def _post_falso(data):
        with cerrojo:
            llamadas.append(1)
            t = data["refresh_token"]
            ya = t in usados
            usados.add(t)
        time.sleep(0.02)                      # a real round trip
        if ya:
            raise OuraError("Oura rejected the exchange (400): Refresh token already used.")
        return {"access_token": "A2", "refresh_token": f"R2-{len(llamadas)}",
                "expires_in": 3600, "scope": "daily"}

    monkeypatch.setattr(cr, "_post", _post_falso)
    vencida = _cred(refresh_token="R1", expires_at=time.time() - 10)
    cr.save(vencida)

    salidas: list = []
    errores: list = []

    def correr():
        try:
            salidas.append(cr.refresh(vencida, "id", "the-secret"))
        except Exception as e:        # noqa: BLE001
            errores.append(e)

    hilos = [threading.Thread(target=correr) for _ in range(2)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()

    assert not errores, f"a caller was refused: {errores}"
    assert len(llamadas) == 1, "the single-use token was spent twice"
    assert salidas[0].refresh_token.reveal() == salidas[1].refresh_token.reveal()


def test_a_refresh_of_a_credential_nobody_replaced_still_happens(monkeypatch):
    """The re-read under the lock has to be narrow. Short-circuiting on «what's
    on disk looks fine» would make `refresh()` a no-op for the ordinary caller —
    the test is «different from the one I am holding», not merely «valid»."""
    llamadas = []

    def _post_falso(data):
        llamadas.append(data["refresh_token"])
        return {"access_token": "A2", "refresh_token": "R2", "expires_in": 3600}

    monkeypatch.setattr(cr, "_post", _post_falso)
    vigente = _cred(refresh_token="R1")
    cr.save(vigente)

    nueva = cr.refresh(vigente, "id", "the-secret")
    assert llamadas == ["R1"], "it skipped an exchange it was asked to make"
    assert nueva.refresh_token.reveal() == "R2"


# ── The cold start: what someone meets when the file is not what we expect ──
def test_an_unreadable_file_does_not_tell_you_to_delete_it(_isolate):
    """«Delete it and authorize again» is the WRONG advice for a permission
    problem: deleting needs permission too. Someone whose file is unreadable
    would try the suggested fix, fail at that as well, and end up further from
    an answer than when they started."""
    ruta = cr.credentials_path()
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write("{}")
    os.chmod(ruta, 0o000)
    try:
        with pytest.raises(OuraError) as e:
            cr.load()
        msg = str(e.value)
        assert "permission denied" in msg
        assert "Delete it" not in msg, "advice that cannot be followed"
        assert "600" in msg, "it has to say what the mode should be"
    finally:
        os.chmod(ruta, 0o600)


def test_a_directory_where_the_file_should_be_says_so(_isolate):
    """Something else created it. `rm` without `-r` won't remove it, so the
    generic advice sends someone in a circle."""
    ruta = cr.credentials_path()
    os.makedirs(ruta, exist_ok=True)
    with pytest.raises(OuraError) as e:
        cr.load()
    assert "DIRECTORY" in str(e.value)


@pytest.mark.parametrize("contenido", ["", "   \n", '{"hola":1}', "{not json"])
def test_a_broken_file_never_reaches_the_caller_as_a_traceback(_isolate, contenido):
    """Empty, blank, valid-JSON-wrong-shape and malformed all arrive as one
    readable error rather than four different Python exception names."""
    ruta = cr.credentials_path()
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(contenido)
    with pytest.raises(OuraError) as e:
        cr.load()
    assert "authorize again" in str(e.value)


# ── Oura runs two portals and two token endpoints ──────────────────────────
# Applications registered on the newer `developer.ouraring.com` are rejected by
# the legacy token endpoint — reported in the field as `400 invalid_request` on
# every refresh, which means every collection fails at once, forever, for anyone
# who registered recently. Both endpoints are live; verified 12 August 2026.
def _endpoints(monkeypatch, respuestas):
    """Fake both token endpoints. `respuestas[url]` is a dict or an HTTPError."""
    vistos = []

    def urlopen(req, timeout=None):  # noqa: ARG001
        vistos.append(req.full_url)
        r = respuestas[req.full_url]
        if isinstance(r, urllib.error.HTTPError):
            raise r
        return _RespuestaFalsa(json.dumps(r).encode())

    monkeypatch.setattr(cr.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(cr, "_TOKEN_URL_EN_USO", cr.TOKEN_URL)
    return vistos


def _http(codigo, cuerpo):
    return urllib.error.HTTPError("u", codigo, "x", email.message.Message(),
                                  io.BytesIO(json.dumps(cuerpo).encode()))


BUENA = {"access_token": "A", "refresh_token": "R", "expires_in": 3600}


def test_a_legacy_portal_app_never_touches_the_new_endpoint(monkeypatch):
    """The overwhelming majority. They must not pay a second request, and the
    fallback must never fire for them."""
    vistos = _endpoints(monkeypatch, {cr.TOKEN_URL: BUENA})
    assert cr._post({"grant_type": "refresh_token"})["access_token"] == "A"
    assert vistos == [cr.TOKEN_URL]


def test_a_new_portal_app_falls_back_and_then_goes_direct(monkeypatch):
    """The bug: without this, a recent registration works exactly ONCE — until
    the first access token expires — and then fails forever with nothing saying
    why."""
    vistos = _endpoints(monkeypatch, {
        cr.TOKEN_URL: _http(400, {"error": "invalid_request"}),
        cr.TOKEN_URL_NEW_PORTAL: BUENA,
    })
    assert cr._post({"grant_type": "refresh_token"})["access_token"] == "A"
    assert vistos == [cr.TOKEN_URL, cr.TOKEN_URL_NEW_PORTAL]

    # And it STICKS: re-learning the same answer on every refresh is waste.
    vistos.clear()
    assert cr._post({"grant_type": "refresh_token"})["access_token"] == "A"
    assert vistos == [cr.TOKEN_URL_NEW_PORTAL]


def test_a_mistyped_client_id_keeps_the_better_error(monkeypatch):
    """THE POINT OF DOING THIS DIFFERENTLY. A 400 is also what a genuinely wrong
    client ID produces. The legacy endpoint answers that with «Invalid
    client_id.» and the new one with a bare `invalid_client` — so a fallback
    that lets the second error win costs the person the sentence that would have
    told them what they mistyped."""
    _endpoints(monkeypatch, {
        cr.TOKEN_URL: _http(400, {"error": "invalid_client",
                                  "error_description": "Invalid client_id."}),
        cr.TOKEN_URL_NEW_PORTAL: _http(401, {"error": "invalid_client"}),
    })
    with pytest.raises(OuraError) as e:
        cr._post({"grant_type": "refresh_token"})
    assert "Invalid client_id." in str(e.value), str(e.value)


def test_only_a_400_triggers_the_fallback(monkeypatch):
    """A 401, a 500 or an outage say nothing about which portal the app belongs
    to. Retrying them doubles the traffic and delays the real answer."""
    for codigo in (401, 500):
        vistos = _endpoints(monkeypatch, {cr.TOKEN_URL: _http(codigo, {"error": "x"})})
        with pytest.raises(OuraError):
            cr._post({"grant_type": "refresh_token"})
        assert vistos == [cr.TOKEN_URL], codigo


def test_oura_prefixed_scopes_are_read_as_the_scopes_they_name(monkeypatch):
    """Oura started answering `extapi:daily extapi:heartrate …` where it used to
    answer `daily heartrate …` (reported against another server on 1 Sep 2026,
    davidmosiah/oura-mcp#11). Stored raw, every comparison against `daily`
    missed, and each empty day told the user they had not granted a permission
    they had — and re-authorizing could never fix it, because the next grant came
    back prefixed too. The old spec's `spo2Daily` is the same scope as `spo2`."""
    _fake_token_endpoint(monkeypatch, {
        "access_token": "A2", "refresh_token": "R2", "expires_in": 3600,
        "scope": "extapi:daily extapi:heartrate extapi:personal spo2Daily"})
    nueva = cr.refresh(_cred(), "id", "s")
    assert nueva.scopes == ("daily", "heartrate", "personal", "spo2")


def test_a_file_saved_with_prefixed_scopes_loads_them_normalized(tmp_path, monkeypatch):
    """0.3.5 already wrote `extapi:` scopes to disk for anyone who authorized
    after Oura's change; fixing only new grants would leave them misdiagnosed."""
    ruta = tmp_path / "c.json"
    ruta.write_text(json.dumps({"access": "A", "refresh_token": "R",
                                "expires_at": time.time() + 3600,
                                "scopes": ["extapi:daily", "extapi:workout"]}))
    monkeypatch.setenv("OURA_CREDENTIALS", str(ruta))
    monkeypatch.setenv("OURA_NO_KEYCHAIN", "1")
    assert cr.load().scopes == ("daily", "workout")
