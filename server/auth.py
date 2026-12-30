"""Single-admin auth: password login -> HMAC-signed expiring token.

The admin password comes from ADMIN_PASSWORD env, or is auto-generated on
first run and printed to the log (like Portainer/Odysseus do).

Tokens carry a *generation* number; bumping it (on password change or an
explicit "sign out everywhere") invalidates every previously issued token.
Optional TOTP two-factor adds a second step at login.
"""
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import struct
import time

from fastapi import HTTPException, Request, WebSocket

from . import config, devices, store

try:                       # optional: pretty QR for the 2FA setup screen
    import segno
except Exception:          # pragma: no cover - QR just degrades to manual entry
    segno = None

_PW_FILE = config.DATA_DIR / "admin.pw"
TOKEN_TTL = 30 * 24 * 3600  # 30 days; mobile apps shouldn't log you out constantly

# ------------------------------------------------------------- rate limiting
#
# This app is a root-on-host gateway (see hostrun.py): between the whole
# internet and a root shell stands only the admin password. So the login
# limiter is deliberately stricter than a normal web app's, and it *persists*
# across restarts — an in-memory counter resets every `docker restart`, which
# is exactly the free retry window a brute-forcer wants. Failures are kept in a
# small JSON file so a container bounce doesn't wipe the lockout.
#
#   SOFT: N failures inside a short window -> short cool-off (per IP)
#   HARD: many failures inside an hour     -> long ban       (per IP)
#
# Demo mode keeps a looser limit: the password is literally "demo", there's
# nothing to brute-force, and a shared public playground shouldn't lock out.
_RL_FILE = config.DATA_DIR / "login_attempts.json"
SOFT_MAX, SOFT_WINDOW = 5, 300        # 5 tries / 5 min  -> 429
HARD_MAX, HARD_WINDOW = 15, 3600      # 15 tries / 1 h   -> 429 (long ban)
DEMO_MAX, DEMO_WINDOW = 30, 300       # lenient for the public demo
VIA_MAX, VIA_WINDOW = 100, 300        # all visitors of one reverse proxy together

_failed: dict[str, list[float]] = {}  # ip -> recent failure timestamps


def _rl_load() -> None:
    global _failed
    if _failed:
        return
    try:
        _failed = {ip: [float(t) for t in ts]
                   for ip, ts in json.loads(_RL_FILE.read_text()).items()}
    except Exception:
        _failed = {}


def _rl_save() -> None:
    try:
        store.write_json(_RL_FILE, _failed)
    except Exception:
        pass  # a persistence hiccup must never block a legitimate login


def _local(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return False


def client_ip(request) -> str:
    """Who is really asking. Behind a reverse proxy every request comes from the
    proxy, so one stranger guessing passwords would lock the owner out and the
    audit log would name the proxy. A proxy appends the address it saw to
    X-Forwarded-For, so the last public one there is the visitor; anything
    before it is the visitor's own claim. The header only counts when the
    request comes from this network — nobody outside can hand it in directly."""
    client = getattr(request, "client", None)
    peer = client.host if client else "?"
    if not _local(peer):
        return peer
    chain = [a.strip() for a in request.headers.get("x-forwarded-for", "").split(",") if a.strip()]
    valid = []
    for a in chain:
        try:
            valid.append(str(ipaddress.ip_address(a)))
        except ValueError:
            continue
    return next((a for a in reversed(valid) if not _local(a)), valid[-1] if valid else peer)


def _via(request) -> str:
    """The limiter's second key: the proxy a request came through. Someone on the
    local network can make up addresses in the header, but not this one."""
    client = getattr(request, "client", None)
    peer = client.host if client else "?"
    return f"via:{peer}" if client_ip(request) != peer else ""


def _hash_pw(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def _store_password(password: str) -> None:
    salt = secrets.token_bytes(16)
    store.write_atomic(_PW_FILE, salt + _hash_pw(password, salt))


def bootstrap_password() -> None:
    """Ensure an admin password exists; generate + log one on first run."""
    env_pw = os.environ.get("ADMIN_PASSWORD")
    if env_pw:
        _store_password(env_pw)
        return
    if _PW_FILE.exists():
        return
    pw = secrets.token_urlsafe(12)
    _store_password(pw)
    print(f"\n{'='*56}\n  PocketADM first run — admin password: {pw}\n"
          f"  (set ADMIN_PASSWORD env to choose your own)\n{'='*56}\n", flush=True)


def set_password(new_password: str) -> None:
    """Change the admin password (used by Settings → Server).

    Also bumps the token generation so any other logged-in sessions are
    signed out — a password change should revoke access everywhere."""
    _store_password(new_password)
    config.bump_auth_generation()


def verify_password(password: str) -> bool:
    if not _PW_FILE.exists():
        return False
    blob = _PW_FILE.read_bytes()
    salt, expected = blob[:16], blob[16:]
    return hmac.compare_digest(_hash_pw(password, salt), expected)


# ------------------------------------------------------------- TOTP (2FA)

def totp_enabled() -> bool:
    return bool(config.get_totp_secret())


def new_totp_secret() -> str:
    """A fresh base32 secret (not yet activated)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _totp_code(secret_b32: str, at: float, step: int = 30, digits: int = 6) -> str:
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8), casefold=True)
    counter = int(at // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    num = struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF
    return str(num % (10 ** digits)).zfill(digits)


def verify_totp_code(secret: str, code: str, window: int = 1) -> bool:
    code = (code or "").strip().replace(" ", "")
    if not code.isdigit() or not secret:
        return False
    now = time.time()
    return any(hmac.compare_digest(_totp_code(secret, now + d * 30), code)
               for d in range(-window, window + 1))


def check_totp(code: str) -> str:
    """"ok", "used" or "wrong". A code signs in once: whoever reads it over a
    shoulder or in a log has nothing left to use."""
    secret, code = config.get_totp_secret(), (code or "").strip().replace(" ", "")
    if not code.isdigit() or not secret:
        return "wrong"
    now = int(time.time() // 30)
    step = next((s for s in (now, now - 1, now + 1)
                 if hmac.compare_digest(_totp_code(secret, s * 30), code)), None)
    if step is None:
        return "wrong"
    if step <= int(config.settings.get("totp_last", 0)):
        return "used"
    config.settings["totp_last"] = step
    config.save_settings(config.settings)
    return "ok"


def verify_totp(code: str) -> bool:
    return check_totp(code) == "ok"


def provisioning_uri(secret: str, label: str = "") -> str:
    # This issuer string is what an end user sees in their authenticator app
    # (Google Authenticator / 1Password / …), so it must be the *product* name.
    # Changing it only affects new enrolments; already-enrolled authenticators
    # keep working because TOTP verification uses the shared secret, not the
    # issuer label. See docs/BRANDING.md for the internal/external name split.
    issuer = "PocketADM"
    acct = label or (config.get_server_name() or "admin")
    from urllib.parse import quote
    return (f"otpauth://totp/{quote(issuer)}:{quote(acct)}"
            f"?secret={secret}&issuer={quote(issuer)}&digits=6&period=30")


def qr_svg(uri: str) -> str | None:
    if not segno:
        return None
    try:
        import io
        buf = io.BytesIO()
        segno.make(uri, error="m").save(buf, kind="svg", scale=5, border=2,
                                        dark="#0d1117", light="#ffffff")
        return buf.getvalue().decode("utf-8")
    except Exception:
        return None


def enable_totp(secret: str, code: str) -> bool:
    """Confirm the user's authenticator works before turning 2FA on."""
    if not verify_totp_code(secret, code):
        return False
    config.settings.pop("totp_last", None)
    config.set_totp_secret(secret)
    return True


def disable_totp() -> None:
    config.set_totp_secret("")


# ----------------------------------------------------------------- tokens

def _sign(payload: bytes) -> str:
    sig = hmac.new(config.get_secret(), payload, hashlib.sha256).digest()
    return (base64.urlsafe_b64encode(payload).decode().rstrip("=") + "." +
            base64.urlsafe_b64encode(sig).decode().rstrip("="))


def issue_token(ttl: int | None = None, sid: str = "") -> str:
    """A signed token for the device `sid` (see devices.py). With a `ttl` in
    seconds it is a short-lived one that belongs to no device."""
    payload = {"exp": int(time.time()) + int(TOKEN_TTL if ttl is None else ttl),
               "gen": config.get_auth_generation(), "n": secrets.token_hex(8)}
    if sid:
        payload["sid"] = sid
    elif ttl is not None:
        payload["once"] = True
    return _sign(json.dumps(payload).encode())


def sign_in(request, via: str, name: str = "") -> str:
    """A token for a device that just proved who it is."""
    if config.DEMO:
        return issue_token()
    clear_failures(client_ip(request))
    return issue_token(sid=devices.add(request.headers.get("user-agent", ""),
                                       client_ip(request), via, name))


def revoke_all_sessions(keep: str = "") -> str:
    """Invalidate every existing token and return a fresh one for the caller."""
    config.bump_auth_generation()
    devices.end_others(keep)
    return issue_token(sid=keep)


def check_token(token: str) -> bool:
    return read_token(token) is not None


def read_token(token: str) -> dict | None:
    """What a token says, or None when it is forged, expired or signed out."""
    try:
        p64, s64 = token.split(".")
        payload = base64.urlsafe_b64decode(p64 + "=" * (-len(p64) % 4))
        sig = base64.urlsafe_b64decode(s64 + "=" * (-len(s64) % 4))
        expected = hmac.new(config.get_secret(), payload, hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(payload)
        if data.get("gen", 0) != config.get_auth_generation() or not devices.valid(data):
            return None
        return data
    except Exception:
        return None


def _too_many(oldest: float, window: int, now: float) -> HTTPException:
    wait = max(1, int(oldest + window - now))
    text = f"{wait} seconds" if wait < 90 else f"{round(wait / 60)} minutes"
    return HTTPException(429, f"Too many attempts — try again in {text}", {"Retry-After": str(wait)})


def limit(request) -> str:
    """The check before a password, a code or a pairing is looked at. Returns the
    address to count a failure against (`failed`)."""
    ip, via = client_ip(request), _via(request)
    rate_limit(ip)
    if via and not config.DEMO:
        now = time.time()
        recent = [t for t in _failed.get(via, []) if now - t < VIA_WINDOW]
        if len(recent) >= VIA_MAX:
            raise _too_many(recent[-VIA_MAX], VIA_WINDOW, now)
    return ip


def failed(request) -> None:
    record_failure(client_ip(request))
    if _via(request):
        record_failure(_via(request))


def clear_failures(ip: str) -> None:
    """A successful sign-in forgives the typos before it."""
    if _failed.pop(ip, None):
        _rl_save()


def rate_limit(ip: str) -> None:
    """Raise 429 if this IP has failed too often. Persistent across restarts."""
    _rl_load()
    now = time.time()
    attempts = [t for t in _failed.get(ip, []) if now - t < HARD_WINDOW]
    if attempts:
        _failed[ip] = attempts
    else:
        _failed.pop(ip, None)
    if config.DEMO:
        recent = [t for t in attempts if now - t < DEMO_WINDOW]
        if len(recent) >= DEMO_MAX:
            raise _too_many(recent[-DEMO_MAX], DEMO_WINDOW, now)
        return
    if len(attempts) >= HARD_MAX:
        raise _too_many(attempts[-HARD_MAX], HARD_WINDOW, now)
    soft = [t for t in attempts if now - t < SOFT_WINDOW]
    if len(soft) >= SOFT_MAX:
        raise _too_many(soft[-SOFT_MAX], SOFT_WINDOW, now)


def record_failure(ip: str) -> None:
    _rl_load()
    now = time.time()
    kept = [t for t in _failed.get(ip, []) if now - t < HARD_WINDOW]
    kept.append(now)
    _failed[ip] = kept
    _rl_save()


def require_auth(request: Request) -> None:
    """FastAPI dependency for HTTP routes. The token only counts in the header:
    in an address it would end up in proxy logs and browser histories."""
    token = read_token(request.headers.get("authorization", "").removeprefix("Bearer ").strip())
    if token is None:
        raise HTTPException(401, "Not authenticated")
    sid = devices.seen(token, request.headers.get("user-agent", ""), client_ip(request))
    state = getattr(request, "state", None)
    if state is not None:
        state.device = sid


async def require_auth_ws(ws: WebSocket) -> bool:
    """WebSocket auth. Closes the socket if the credential is not valid.

    Browsers cannot set an Authorization header on a WebSocket, so the
    credential rides in the URL — and URLs end up in reverse-proxy access logs.
    Clients therefore first trade their token for a single-use ticket
    (POST /api/ws/ticket) that expires in seconds, and connect with
    `?ticket=`. A logged ticket is already spent.

    `?token=` still works for clients released before 0.23 (the 1.0.x App
    Store build bundles its own web UI); set POCKETADM_WS_LEGACY_TOKEN=0 to
    refuse it."""
    ticket = ws.query_params.get("ticket", "")
    sid = None
    if ticket:
        sid = _spend_ticket(ticket)
    elif LEGACY_WS_TOKEN:
        token = read_token(ws.query_params.get("token", ""))
        sid = devices.seen(token, ws.headers.get("user-agent", ""), client_ip(ws)) if token else None
    if sid is None:
        await ws.close(code=4401)
        return False
    devices.attach(sid, ws)
    return True


# ------------------------------------------------------- WebSocket tickets

WS_TICKET_TTL = 30          # seconds between minting a ticket and connecting
_WS_TICKET_MAX = 256
LEGACY_WS_TOKEN = os.environ.get("POCKETADM_WS_LEGACY_TOKEN", "1") != "0"
_ws_tickets: dict[str, tuple[float, int, str]] = {}   # ticket -> (expiry, auth generation, device)


def issue_ws_ticket(sid: str = "") -> str:
    """A single-use, short-lived credential for exactly one WebSocket connect."""
    now = time.time()
    for t in [t for t, (exp, *_) in _ws_tickets.items() if exp <= now]:
        _ws_tickets.pop(t, None)
    while len(_ws_tickets) >= _WS_TICKET_MAX:
        _ws_tickets.pop(min(_ws_tickets, key=lambda t: _ws_tickets[t][0]), None)
    ticket = secrets.token_urlsafe(24)
    _ws_tickets[ticket] = (now + WS_TICKET_TTL, config.get_auth_generation(), sid)
    return ticket


def consume_ws_ticket(ticket: str) -> bool:
    """True exactly once per valid ticket. "Sign out everywhere" also voids
    tickets minted before it."""
    return _spend_ticket(ticket) is not None


def _spend_ticket(ticket: str) -> str | None:
    """The device a valid ticket was made for, else None."""
    entry = _ws_tickets.pop(ticket or "", None)
    if not entry:
        return None
    expiry, gen, sid = entry
    return sid if expiry > time.time() and gen == config.get_auth_generation() else None


# ------------------------------------------------------------- file links

FILE_LINK_TTL = 3600        # long enough to watch a video, seeking included
_file_links: dict[str, tuple[float, int, str, dict]] = {}


def issue_file_link(sid: str, what: dict) -> str:
    """A link that opens exactly one file. A browser that downloads or plays
    something by itself cannot send the Authorization header, and the sign-in
    must not appear in a URL."""
    now = time.time()
    for t in [t for t, (exp, *_) in _file_links.items() if exp <= now]:
        _file_links.pop(t, None)
    while len(_file_links) >= _WS_TICKET_MAX:
        _file_links.pop(min(_file_links, key=lambda t: _file_links[t][0]), None)
    ticket = secrets.token_urlsafe(24)
    _file_links[ticket] = (now + FILE_LINK_TTL, config.get_auth_generation(), sid, what)
    return ticket


def file_link(ticket: str) -> dict | None:
    """What a link opens; None once it expired or its device was signed out."""
    expiry, gen, sid, what = _file_links.get(ticket or "", (0, 0, "", None))
    if what is None or expiry <= time.time() or gen != config.get_auth_generation() \
            or (sid and not devices.known(sid)):
        return None
    return what


# --------------------------------------------------- credentials in logs

_CRED_IN_URL = re.compile(r"((?:^|[?&])(?:token|ticket|code|sso)=)[^&\s\"']+")


def redact_url(text):
    """Mask token / ticket / code values in a URL or log line."""
    return _CRED_IN_URL.sub(r"\1***", text) if isinstance(text, str) else text


class RedactCredentials(logging.Filter):
    """uvicorn logs every request line, WebSocket handshakes included, with the
    query string. Masks credentials before anything reaches the log."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.args:
                record.args = tuple(redact_url(a) if isinstance(a, str) else a
                                    for a in record.args)
            if isinstance(record.msg, str) and "=" in record.msg:
                record.msg = redact_url(record.msg)
        except Exception:      # a log line must never break a request
            pass
        return True


def install_log_redaction() -> None:
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, RedactCredentials) for f in logger.filters):
            logger.addFilter(RedactCredentials())
