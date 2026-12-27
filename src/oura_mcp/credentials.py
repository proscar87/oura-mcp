"""Where the OAuth2 tokens live, and how they rotate without losing the session.

WHY THIS FILE EXISTS
Oura deprecated Personal Access Tokens in December 2025: new ones can't be
created. Anyone arriving at this server today has no way to get one, so OAuth2
stopped being a convenience and became the only door.

THE DANGER IS IN A SINGLE LINE
Oura's refresh token is **single-use**. When it's exchanged, Oura invalidates it
and issues a new one. Between those two things there's a window where the old one
no longer works and the new one isn't saved yet — and if the process dies there,
the session is lost and you have to authorize from the browser again.

That's why `refresh()` saves BEFORE returning, and saves atomically. You can't
do better: Oura offers no two-phase exchange. What you can do is make the window
as short as possible and ensure a half-written file never exists.

WHERE THEY ARE STORED
A file with mode 600, and the system keychain **if it happens to be installed**.
`keyring` is not a dependency of this package and mustn't be: the empty
dependency list is what makes packaging it as a binary for Claude Desktop
viable. It's imported inside a `try`, and whoever has it gains without costing
anything to whoever doesn't.
"""

from __future__ import annotations

import dataclasses
import http.client
import json
import os
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from .client import OuraError, Secret, json_object

TOKEN_URL = "https://api.ouraring.com/oauth/token"

TOKEN_URL_NEW_PORTAL = "https://moi.ouraring.com/oauth/v2/ext/oauth-token"
"""The token endpoint for apps registered on `developer.ouraring.com`.

Undocumented, and live: verified 12 August 2026 to exist and to answer a bogus
refresh with a proper OAuth2 `invalid_client`. Apps from the newer portal are
rejected by the legacy endpoint above on EVERY refresh, so without this a recent
registration works exactly once — until the first access token expires — and then
fails forever with nothing explaining why.
"""

_TOKEN_URL_EN_USO = TOKEN_URL
"""Which endpoint answered last. Process-local, and sticky on purpose."""
AUTORIZAR_URL = "https://cloud.ouraring.com/oauth/authorize"
REVOCAR_URL = "https://api.ouraring.com/oauth/revoke"

# The trailing slash is NOT a style detail: Oura's portal rejects `…/callback`
# with `invalid_redirect_uri` and accepts `…/callback/`. `crcatala` documents it
# after fighting with it, and the form the portal accepts is what's used here.
DEFAULT_REDIRECT = "http://localhost:9876/callback/"

# The eight scopes of the v2 API.
SCOPES = ("email", "personal", "daily", "heartrate", "workout", "tag",
            "session", "spo2")

# Oura's spellings of those same scopes. Since around September 2026 the token
# endpoint grants `extapi:daily`, not `daily`; and the spec before 1.40 called
# `spo2` `spo2Daily`. Compared raw, a scope the user DID grant reads as missing,
# and the only advice that follows — authorize again — cannot fix it.
_SCOPE_ALIASES = {"spo2Daily": "spo2"}


def normalize_scopes(scopes) -> tuple[str, ...]:
    """The scopes as this server names them, whatever Oura called them."""
    out = []
    for a in scopes:
        a = a.removeprefix("extapi:")
        a = _SCOPE_ALIASES.get(a, a)
        if a not in out:
            out.append(a)
    return tuple(out)


# Margin before treating an access token as expired. One that expires in three
# seconds is, practically speaking, already expired: the request launched with it
# will arrive late.
EXPIRY_MARGIN = 60

_KEYCHAIN_SERVICE = "oura-mcp"
# THE VALUE STAYS IN SPANISH ON PURPOSE. It is a storage key, not a message:
# anyone who authorized before the translation has their refresh token filed
# under this exact string, and renaming it would orphan those credentials
# silently — `load()` would find nothing and ask them to authorize again with
# no explanation, while the old secret stayed in their keychain forever.
_KEYCHAIN_ACCOUNT = "credenciales"


def credentials_path() -> str:
    """Where the file lives. `OURA_CREDENTIALS` moves it.

    Always absolute. A bare relative path —`OURA_CREDENTIALS=cred.json`,
    which is exactly what someone would write — left the directory as an empty
    string and blew up the save with a `FileNotFoundError: ''` that explains
    nothing. It would also have made the credentials depend on the directory
    the server was started from, which in an MCP client is not the one you
    would think it is.
    """
    explicita = (os.environ.get("OURA_CREDENTIALS") or "").strip()
    if explicita:
        return os.path.abspath(os.path.expanduser(explicita))
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "oura-mcp", "credenciales.json")


@dataclasses.dataclass
class Credentials:
    """A pair of OAuth2 tokens and what is needed to renew them."""

    access: Secret
    refresh_token: Secret | None
    expires_at: float                    # epoch seconds
    scopes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Here rather than where scopes are read, so that a grant, a file written
        # by 0.3.5 and the keychain all arrive the same way.
        self.scopes = normalize_scopes(self.scopes)

    def expired(self, margen: float = EXPIRY_MARGIN) -> bool:
        return time.time() + margen >= self.expires_at

    def as_json(self) -> dict:
        return {
            "access": self.access.reveal(),
            "refresh_token": self.refresh_token.reveal() if self.refresh_token else None,
            "expires_at": self.expires_at,
            "scopes": list(self.scopes),
        }

    @classmethod
    def from_json(cls, d: dict) -> Credentials:
        return cls(
            access=Secret(d["access"]),
            refresh_token=Secret(d["refresh_token"]) if d.get("refresh_token") else None,
            expires_at=float(d.get("expires_at") or 0),
            scopes=tuple(d.get("scopes") or ()),
        )

    def __repr__(self) -> str:
        # Neither the access nor the refresh token leaves here. `Secret` already
        # protects itself, but a dataclass with `repr=True` would print them on
        # its own.
        when = "expired" if self.expired(0) else f"valid for {int(self.expires_at - time.time())}s"
        return (f"<Credentials {when}, refresh_token={'yes' if self.refresh_token else 'no'}, "
                f"scopes={len(self.scopes)}>")


# ── Keychain, if present ───────────────────────────────────────────────────
def _keyring():
    """The `keyring` module if the user has it, or None. NEVER a dependency."""
    if (os.environ.get("OURA_NO_KEYCHAIN") or "").strip():
        return None
    try:
        import keyring
        return keyring
    except Exception:
        # Any exception, not just ImportError: keyring fails to import in
        # environments with no backend configured, and that can't take the server
        # down.
        return None


# ── Save and load ─────────────────────────────────────────────────────────
def save(cred: Credentials) -> str:
    """Persists the credentials. Returns where they landed ('keychain' or path).

    Writes ATOMICALLY. A half-written credentials file is
    worse than none: the old refresh token has already been consumed, and the
    new one was the only thing that could have saved the session.
    """
    payload = json.dumps(cred.as_json(), ensure_ascii=False)

    kr = _keyring()
    if kr is not None:
        try:
            kr.set_password(_KEYCHAIN_SERVICE, _KEYCHAIN_ACCOUNT, payload)
            # If a file existed before, delete it: `load()` prefers the
            # keychain, so that file would never be read again — a dead
            # refresh token left on disk forever. A secret nobody uses is
            # still a secret somebody can read.
            try:
                os.unlink(credentials_path())
            except OSError:
                pass
            return "keychain"
        except Exception:
            pass                        # fall back to the file, which always works

    ruta = credentials_path()
    os.makedirs(os.path.dirname(ruta), mode=0o700, exist_ok=True)
    fd, temporal = tempfile.mkstemp(dir=os.path.dirname(ruta), prefix=".cred-")
    try:
        os.fchmod(fd, 0o600)            # 600 BEFORE writing, not after
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(temporal, ruta)      # atomic within the same filesystem
    except BaseException:
        try:
            os.unlink(temporal)
        except OSError:
            pass
        raise
    return ruta


def load() -> Credentials | None:
    """The stored credentials, or None if there are none."""
    kr = _keyring()
    if kr is not None:
        try:
            crudo = kr.get_password(_KEYCHAIN_SERVICE, _KEYCHAIN_ACCOUNT)
            if crudo:
                return Credentials.from_json(json.loads(crudo))
        except Exception:
            pass

    ruta = credentials_path()
    try:
        with open(ruta, encoding="utf-8") as f:
            return Credentials.from_json(json.load(f))
    except FileNotFoundError:
        return None
    except PermissionError:
        # «Delete it and authorize again» is the WRONG advice here: deleting
        # needs permission too. Someone whose file is unreadable would try the
        # suggested fix, fail at that as well, and end up further from an answer
        # than when they started.
        raise OuraError(
            f"the credentials file exists but cannot be read: permission "
            f"denied. Check who owns it — it should be yours and mode 600: "
            f"{ruta}"
        ) from None
    except IsADirectoryError:
        raise OuraError(
            f"the credentials path is a DIRECTORY, not a file. Something else "
            f"created it; remove the directory and authorize again: {ruta}"
        ) from None
    except (OSError, ValueError, KeyError) as e:
        raise OuraError(
            f"the credentials file could not be read ({type(e).__name__}). "
            f"Delete it and authorize again: {ruta}"
        ) from None


def forget() -> None:
    """Erases the credentials from both places. Doesn't fail if there were none."""
    kr = _keyring()
    if kr is not None:
        try:
            kr.delete_password(_KEYCHAIN_SERVICE, _KEYCHAIN_ACCOUNT)
        except Exception:
            pass
    try:
        os.unlink(credentials_path())
    except OSError:
        pass


# ── The exchange, which is where the session is lost if done wrong ──────────
def _detail_of_token_error(e: urllib.error.HTTPError) -> str:
    """Oura's `error_description` — the actionable half — or the raw body.

    Burying "Invalid client_id." inside a JSON payload forces whoever is already
    stuck to parse it to find out what they mistyped.
    """
    try:
        crudo = e.read().decode("utf-8", "replace")
        cuerpo = json.loads(crudo)
        desc = cuerpo.get("error_description") or cuerpo.get("error")
        return f": {desc}" if desc else f": {crudo[:200]}"
    except Exception:
        return ""


def _post_to(url: str, data: dict) -> dict:
    """One POST to one token endpoint. Raises with the endpoint's own words."""
    req = urllib.request.Request(
        url, data=urllib.parse.urlencode(data).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.load(r)
    except urllib.error.URLError as e:
        if not isinstance(e, urllib.error.HTTPError):
            raise OuraError(f"could not reach Oura: {e.reason}") from None
        raise OuraError(
            f"Oura rejected the exchange ({e.code}){_detail_of_token_error(e)}"
        ) from None
    # Same as the data reads (#27): a body that fails mid-read or is not JSON
    # must be an OuraError, because `refresh` only falls back to the session
    # another process already saved when it catches one.
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise OuraError("Oura returned invalid JSON.") from None
    except (OSError, http.client.HTTPException):
        raise OuraError("Could not read the response from Oura. Try again.") from None
    return json_object(body)


def _post(data: dict) -> dict:
    """Exchange or refresh, against whichever token endpoint this app belongs to.

    OURA RUNS TWO PORTALS AND TWO TOKEN ENDPOINTS. Applications registered on
    the newer `developer.ouraring.com` are rejected by the legacy endpoint —
    reported in the field as `400 invalid_request` on every single refresh, which
    means every collection fails at once, forever, for anyone who registered
    recently. Both endpoints are live and speak OAuth2; verified 12 August 2026.

    So: try the legacy one, and on a 400 try the new one. On success the choice
    STICKS for the rest of the process, because paying a doubled request on every
    refresh to re-learn the same answer is waste.

    WHAT THIS DOES DIFFERENTLY from the fallback that reported the bug: when both
    endpoints reject, the LEGACY error is what propagates. A 400 is also what a
    genuinely mistyped client ID produces, and the legacy endpoint answers that
    with «Invalid client_id.» while the new one answers a bare `invalid_client`.
    Retrying must not cost someone the better sentence.

    NOT VERIFIED HERE: that the new endpoint accepts a new-portal application.
    That needs an application registered on that portal, which this repository
    does not have. What is verified is that the endpoint exists, speaks OAuth2,
    that the fallback fires, and that the legacy error survives it.
    """
    global _TOKEN_URL_EN_USO

    if _TOKEN_URL_EN_USO != TOKEN_URL:
        return _post_to(_TOKEN_URL_EN_USO, data)     # already switched; go direct

    try:
        return _post_to(TOKEN_URL, data)
    except OuraError as legado:
        if "(400)" not in str(legado):
            raise                                     # 401, 5xx, unreachable: not this
        try:
            respuesta = _post_to(TOKEN_URL_NEW_PORTAL, data)
        except OuraError:
            raise legado from None                    # the better sentence wins
        _TOKEN_URL_EN_USO = TOKEN_URL_NEW_PORTAL
        return respuesta


def _from_response(r: dict, alcances_previos: tuple[str, ...] = ()) -> Credentials:
    if not r.get("access_token"):
        raise OuraError("Oura responded without `access_token`")
    # The consent screen returns the GRANTED scopes, which aren't always the
    # requested ones and aren't always named the same. What Oura says it gave is
    # stored, not what we believed we asked for: the self-check relies on this.
    concedidos = tuple((r.get("scope") or "").split()) or alcances_previos
    return Credentials(
        access=Secret(r["access_token"]),
        refresh_token=Secret(r["refresh_token"]) if r.get("refresh_token") else None,
        expires_at=time.time() + float(r.get("expires_in") or 3600),
        scopes=concedidos,
    )


def exchange_code(codigo: str, client_id: str, client_secret: str,
                   redirect_uri: str = DEFAULT_REDIRECT) -> Credentials:
    """Exchanges the authorization code for the first token pair, and saves it."""
    cred = _from_response(_post({
        "grant_type": "authorization_code",
        "code": codigo,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }))
    save(cred)
    return cred


_REFRESH_LOCK = threading.Lock()
"""One refresh at a time IN THIS PROCESS.

Oura's refresh token is single-use, and MCP tools run concurrently. Two queries
arriving after the access token expired started two exchanges of the SAME token:
the first won and the second came back

    Oura rejected the exchange (400): Refresh token already used.

A failure the person cannot act on, reading like corruption, on a query that had
nothing wrong with it. Reproduced with two concurrent refreshes: two calls to the
token endpoint, one rejection.

There was already a recovery — on failure, reload and use whatever another
refresher saved — but that recovery is ITSELF a race: it only works if the winner
finished writing before the loser finished reading.

The lock removes the in-process case entirely. The cross-process case (the CLI
and the server at once) still needs the recovery below, because no lock here can
see another process.
"""


def refresh(cred: Credentials, client_id: str, client_secret: str) -> Credentials:
    """Renews the pair and SAVES IT BEFORE RETURNING IT.

    The order is the whole point. Oura's refresh token is single-use: the moment
    this request goes out, the one we held is dead. If the process died between
    the response and the save, the session would be lost and you'd have to
    authorize from the browser again.

    If the exchange fails, what's on disk is re-read before declaring the session
    lost: two processes refreshing at once is a real case — two MCP tools called
    in parallel — and the one that loses the race would see a 400 even though the
    session is perfectly alive, already renewed by the other.
    """
    with _REFRESH_LOCK:
        return _refresh_locked(cred, client_id, client_secret)


def _refresh_locked(cred: Credentials, client_id: str,
                    client_secret: str) -> Credentials:
    """Runs holding `_REFRESH_LOCK`.

    The re-read is the POINT of the lock, not a side effect: whoever waited on it
    is holding a credential the winner has already replaced, and exchanging that
    one would consume a token which is now dead.
    """
    ya = load()
    if (ya is not None and ya.refresh_token is not None and not ya.expired()
            and cred.refresh_token is not None
            and ya.refresh_token.reveal() != cred.refresh_token.reveal()):
        # SOMEBODY ELSE ALREADY DID IT. The test is "different from the one I am
        # holding", not merely "valid": a caller who asks to refresh a credential
        # that is still the current one means it, and short-circuiting on
        # freshness alone would turn `refresh()` into a no-op for everyone.
        return ya

    if not cred.refresh_token:
        raise OuraError("no refresh token; you need to authorize again")
    try:
        r = _post({
            "grant_type": "refresh_token",
            "refresh_token": cred.refresh_token.reveal(),
            "client_id": client_id,
            "client_secret": client_secret,
        })
    except OuraError:
        otra = load()
        if otra and otra.refresh_token and not otra.expired():
            return otra                 # somebody else already refreshed; the session lives
        raise
    nueva = _from_response(r, cred.scopes)
    save(nueva)                      # BEFORE returning. Do not move this line.
    return nueva
