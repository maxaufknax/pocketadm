"""Getting in and staying in: password, second factor, pairing, single sign-on,
and the devices that are signed in."""
import asyncio
import ipaddress
import os
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from .. import audit, auth, config, devices, oidc, pairing, push, sysinfo, tls
from . import authed

router = APIRouter()


# ------------------------------------------------------------------ auth

def _is_private_host(host: str) -> bool:
    """True if `host` is a loopback / LAN / mDNS name — i.e. NOT internet-facing.

    Used to decide whether this instance looks publicly exposed. Conservative:
    anything we can't positively classify as local is treated as public, so the
    security nudge errs toward warning rather than staying silent."""
    host = (host or "").strip().lower()
    if host.startswith("["):              # bracketed IPv6, maybe with :port
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:            # host:port (IPv4 or hostname)
        host = host.rsplit(":", 1)[0]
    host = host.strip()
    if not host or host == "localhost":
        return True
    if host.endswith((".local", ".lan", ".internal", ".home.arpa", ".localhost")):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private or ip.is_link_local
    except ValueError:
        return False  # a real DNS name (e.g. dev.example.com) -> public


def is_public_exposure(request: Request) -> bool:
    """Whether the client reached this instance over an internet-facing host.

    Heuristic, not a guarantee (a public FQDN can still sit behind a VPN), so
    the UI treats it as an advisory the user can acknowledge — but for the many
    self-hosters who put this on a domain without a second factor, it's the
    signal that turns 'root gateway wide open' into a visible warning."""
    host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
    # x-forwarded-host may carry a comma-separated chain; the first is the client's
    host = host.split(",")[0].strip()
    return not _is_private_host(host)


def _welcome(request: Request, via: str, detail: str, name: str = "") -> str:
    """Sign a device in: its token, the audit entry, and a word to the owner's
    phone — a sign-in nobody expected is the one thing worth waking up for."""
    token = auth.sign_in(request, via, name)
    if config.DEMO:
        return token
    ip = auth.client_ip(request)
    device = (name or "").strip()[:60] or devices.describe(request.headers.get("user-agent", ""))[0]
    audit.record("login", target=ip, detail=f"{device} ({detail})")
    push.notify("New sign-in", f"{device} signed in from {ip}. If that was not you, sign it out under "
                "Settings → Security and change the password.",
                kind="security", importance="important", thread="security")
    return token


class LoginBody(BaseModel):
    password: str
    totp: str = ""
    device: str = ""            # a name for the list of devices


@router.post("/api/login")
async def login(body: LoginBody, request: Request):
    ip = auth.limit(request)
    if config.DEMO:
        # public playground: fixed demo credentials, no lockout surprises
        if body.password == "demo":
            return {"token": auth.issue_token(), "demo": True}
        auth.failed(request)
        raise HTTPException(401, "Demo password is “demo”")
    # scrypt takes its time on purpose — not at everybody else's expense
    if not await asyncio.to_thread(auth.verify_password, body.password):
        auth.failed(request)
        audit.record("login_failed", target=ip, detail="wrong password", status="warn")
        raise HTTPException(401, "Wrong password")
    if auth.totp_enabled():
        if not body.totp:
            # password ok, but a second factor is required
            return JSONResponse({"detail": "2FA code required", "totp": True},
                                status_code=401)
        verdict = auth.check_totp(body.totp)
        if verdict == "used":
            return JSONResponse({"detail": "That code was already used — wait for the next one",
                                 "totp": True}, status_code=401)
        if verdict != "ok":
            auth.failed(request)
            audit.record("login_failed", target=ip, detail="wrong 2FA code", status="warn")
            return JSONResponse({"detail": "Wrong 2FA code", "totp": True},
                                status_code=401)
    return {"token": _welcome(request, "password", "password + 2FA" if auth.totp_enabled()
                              else "password", body.device)}


@router.get("/api/info")
async def server_info():
    """Unauthenticated, minimal server identity for the client Connect screen —
    lets a new device confirm it reached a real Helmsman before signing in."""
    return {
        "helmsman": True,
        "version": config.VERSION,
        "server_name": config.get_server_name() or sysinfo.hostname(),
        "demo": config.DEMO,
        "totp_required": auth.totp_enabled(),
        # label for a "Sign in with …" button, or None when SSO is off
        "sso": oidc.public_info(),
    }


# --------------------------------------------------------- device pairing

@router.post("/api/pair/new", dependencies=[authed])
async def pair_new():
    """Mint a one-time pairing code (shown as a QR on the signed-in device).
    Another device scans it and calls /api/pair/claim to get its own token."""
    code, ttl = pairing.new_code()
    audit.record("pair_new", detail="pairing code issued")
    return {"code": code, "ttl": ttl,
            "server_name": config.get_server_name() or sysinfo.hostname(),
            # fingerprint of the self-signed HTTPS key; a client puts it in the
            # QR when it encodes the https://…:8443 address (see tls.py)
            "tls_fingerprint": tls.fingerprint()}


class QRBody(BaseModel):
    text: str


@router.post("/api/qr", dependencies=[authed])
async def make_qr(body: QRBody):
    """Render arbitrary text as a QR SVG (segno) — used for the pairing screen,
    which builds the payload from the browser's own origin + a pairing code."""
    svg = auth.qr_svg(body.text[:800])
    if not svg:
        raise HTTPException(501, "QR rendering unavailable (segno not installed)")
    return {"svg": svg}


class PairClaimBody(BaseModel):
    code: str
    device: str = ""


@router.post("/api/pair/claim")
async def pair_claim(body: PairClaimBody, request: Request):
    ip = auth.limit(request)
    if not pairing.claim(body.code):
        auth.failed(request)
        audit.record("pair_claim", target=ip, status="warn", detail="invalid/expired code")
        raise HTTPException(401, "Pairing code is invalid or expired")
    return {"token": _welcome(request, "pairing", "paired with a code", body.device),
            "server_name": config.get_server_name() or sysinfo.hostname()}


@router.post("/api/ws/ticket", dependencies=[authed])
async def ws_ticket(request: Request):
    """Trade the bearer token (sent as a header) for a single-use WebSocket
    ticket, so the long-lived token never appears in a URL or an access log."""
    return {"ticket": auth.issue_ws_ticket(request.state.device), "ttl": auth.WS_TICKET_TTL}


class PasswordBody(BaseModel):
    current: str
    new: str


@router.post("/api/settings/password", dependencies=[authed])
async def change_password(body: PasswordBody, request: Request):
    if os.environ.get("ADMIN_PASSWORD"):
        raise HTTPException(400, "The password comes from ADMIN_PASSWORD in the container's settings "
                                 "and is set again at every start — change it there")
    if not await asyncio.to_thread(auth.verify_password, body.current):
        raise HTTPException(403, "Current password is wrong")
    if len(body.new) < 8:
        raise HTTPException(400, "New password must have at least 8 characters")
    await asyncio.to_thread(auth.set_password, body.new)
    audit.record("password_change", detail="other sessions revoked")
    # everybody else is out; the caller stays signed in with a fresh token
    return {"ok": True, "token": auth.revoke_all_sessions(request.state.device)}


# ------------------------------------------------------- 2FA & sessions

@router.get("/api/settings/2fa/setup", dependencies=[authed])
async def totp_setup():
    secret = auth.new_totp_secret()
    uri = auth.provisioning_uri(secret)
    return {"secret": secret, "uri": uri, "svg": auth.qr_svg(uri)}


class TotpEnableBody(BaseModel):
    secret: str
    code: str


@router.post("/api/settings/2fa/enable", dependencies=[authed])
async def totp_enable(body: TotpEnableBody):
    if auth.totp_enabled():
        raise HTTPException(400, "2FA is already enabled")
    if not auth.enable_totp(body.secret.strip(), body.code):
        raise HTTPException(400, "That code didn't match — check your authenticator and try again")
    config.set_exposure_ack(False)  # risk resolved: stop the exposure warning
    audit.record("2fa_enable")
    return {"ok": True}


@router.post("/api/settings/exposure/ack", dependencies=[authed])
async def exposure_ack():
    """Record that the admin has knowingly chosen to run this root gateway on a
    public host without 2FA. Dismisses the warning; enabling 2FA re-arms it."""
    config.set_exposure_ack(True)
    audit.record("exposure_ack", status="warn",
                 detail="running publicly exposed without 2FA, acknowledged")
    return {"ok": True}


class TotpDisableBody(BaseModel):
    password: str
    code: str = ""


@router.post("/api/settings/2fa/disable", dependencies=[authed])
async def totp_disable(body: TotpDisableBody):
    if not await asyncio.to_thread(auth.verify_password, body.password):
        raise HTTPException(403, "Password is wrong")
    verdict = auth.check_totp(body.code)
    if verdict != "ok":
        raise HTTPException(403, "That code was already used — wait for the next one"
                            if verdict == "used" else "Enter a valid current 2FA code to disable it")
    auth.disable_totp()
    audit.record("2fa_disable", status="warn")
    return {"ok": True}


@router.post("/api/settings/sessions/revoke", dependencies=[authed])
async def revoke_sessions(request: Request):
    token = auth.revoke_all_sessions(request.state.device)
    audit.record("logout_all", detail="all other devices signed out")
    return {"ok": True, "token": token}


@router.get("/api/devices", dependencies=[authed])
async def devices_index(request: Request):
    """Every device that is signed in, the asking one first."""
    if config.DEMO:
        from .. import demodata
        return {"devices": demodata.devices()}
    return {"devices": devices.listing(request.state.device)}


class DeviceBody(BaseModel):
    name: str


@router.patch("/api/devices/{sid}", dependencies=[authed])
async def device_rename(sid: str, body: DeviceBody):
    if not devices.rename(sid, body.name):
        raise HTTPException(404, "this device is no longer signed in")
    return {"ok": True}


@router.delete("/api/devices/{sid}", dependencies=[authed])
async def device_end(sid: str):
    """Sign one device out: its token, open connections and notifications end."""
    device = devices.end(sid)
    if not device:
        raise HTTPException(404, "this device is no longer signed in")
    audit.record("device_end", target=device["name"], detail=f"last seen from {device.get('ip', '?')}")
    return {"ok": True}


@router.post("/api/logout", dependencies=[authed])
async def logout(request: Request):
    """End the asking device's own sign-in, so its token is worth nothing even
    if somebody kept a copy."""
    device = devices.end(request.state.device)
    if device:
        audit.record("logout", target=device["name"])
    return {"ok": True}


# ------------------------------------------------------- single sign-on

APP_SSO_CALLBACK = "pocketadm://sso"


def _sso_back(code: str = "", error: str = "", app: bool = False) -> RedirectResponse:
    """Back to the app after a sign-in attempt. The browser-binding cookie is
    spent either way. The iOS app signs in through ASWebAuthenticationSession,
    which catches the pocketadm:// redirect itself — no other app can receive
    it, and the one-time code still has to be claimed within 60 seconds."""
    if app:
        query = urlencode({"code": code} if code else {"error": error[:300]})
        resp = RedirectResponse(APP_SSO_CALLBACK + "?" + query, status_code=302)
        resp.delete_cookie(oidc.COOKIE, path="/api/auth/oidc")
        return resp
    query = urlencode({"sso": code} if code else {"sso_error": error[:300]})
    resp = RedirectResponse("/?" + query, status_code=302)
    resp.delete_cookie(oidc.COOKIE, path="/api/auth/oidc")
    return resp


@router.get("/api/auth/oidc/start")
async def oidc_start(client: str = ""):
    cfg = oidc.get_config()
    if not cfg:
        raise HTTPException(404, "Single sign-on is not set up")
    app_flow = client == "app"
    try:
        url, browser = await oidc.begin(app=app_flow)
    except oidc.SSOError as e:
        return _sso_back(error=str(e), app=app_flow)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(oidc.COOKIE, browser, max_age=oidc.FLOW_TTL, path="/api/auth/oidc",
                    httponly=True, samesite="lax",
                    secure=cfg["redirect_uri"].startswith("https://"))
    return resp


@router.get("/api/auth/oidc/callback")
async def oidc_callback(request: Request, state: str = "", code: str = "",
                        error: str = "", error_description: str = ""):
    # No failure counting here: state and code are unguessable, and behind a
    # reverse proxy every client shares one address, so a few aborted SSO
    # attempts would otherwise lock the password login too.
    ip = auth.client_ip(request)
    app_flow = oidc.flow_is_app(state)
    if error:
        msg = (error_description or error)[:160]
        audit.record("login_failed", target=ip, status="warn", detail=f"SSO: {msg}")
        return _sso_back(error=f"The provider stopped the sign-in: {msg}", app=app_flow)
    try:
        who = await oidc.complete(state, code, request.cookies.get(oidc.COOKIE, ""))
    except oidc.SSOError as e:
        audit.record("login_failed", target=ip, status="warn", detail=f"SSO: {e}")
        return _sso_back(error=str(e), app=app_flow)
    return _sso_back(code=oidc.new_login_code(who), app=app_flow)


class SSOClaimBody(BaseModel):
    code: str
    device: str = ""


@router.post("/api/auth/oidc/claim")
async def oidc_claim(body: SSOClaimBody, request: Request):
    auth.limit(request)
    who = oidc.claim_login_code(body.code)
    if not who:
        auth.failed(request)
        raise HTTPException(401, "Sign-in code is invalid or expired")
    return {"token": _welcome(request, "sso", f"SSO as {who['user']}, {who['matched']}", body.device)}


@router.get("/api/settings/sso", dependencies=[authed])
async def sso_settings():
    cfg = config.get_oidc()
    return {
        "configured": oidc.get_config() is not None,
        "issuer": cfg.get("issuer", ""),
        "client_id": cfg.get("client_id", ""),
        "secret_set": bool(cfg.get("client_secret")),   # the secret never leaves
        "allowed": cfg.get("allowed", []),
        "label": cfg.get("label", ""),
        "redirect_uri": cfg.get("redirect_uri", ""),
        "callback_path": oidc.CALLBACK_PATH,
    }


class SSOSettingsBody(BaseModel):
    issuer: str
    client_id: str
    client_secret: str = ""          # empty = keep the stored one
    allowed: list[str] | str
    label: str = ""
    redirect_uri: str


@router.put("/api/settings/sso", dependencies=[authed])
async def sso_settings_save(body: SSOSettingsBody):
    secret = body.client_secret.strip() or config.get_oidc().get("client_secret", "")
    try:
        redirect_uri = oidc.check_redirect_uri(body.redirect_uri)
        allowed = oidc.parse_allowed(body.allowed)
        if not body.client_id.strip():
            raise oidc.SSOError("Client ID is required")
        if not secret:
            raise oidc.SSOError("Client secret is required")
        if not allowed:
            raise oidc.SSOError("Name at least one group or user that may sign in")
        doc = await oidc.discover(body.issuer, fresh=True)
    except oidc.SSOError as e:
        raise HTTPException(400, str(e))
    config.set_oidc({
        "issuer": doc["issuer"],
        "client_id": body.client_id.strip(),
        "client_secret": secret,
        "allowed": allowed,
        "label": body.label.strip()[:40] or "SSO",
        "redirect_uri": redirect_uri,
    })
    audit.record("sso_configure", target=doc["issuer"], detail="allowed: " + ", ".join(allowed))
    return {"ok": True}


@router.delete("/api/settings/sso", dependencies=[authed])
async def sso_settings_remove():
    config.set_oidc(None)
    audit.record("sso_remove", status="warn")
    return {"ok": True}


@router.get("/api/push", dependencies=[authed])
async def push_status():
    return push.status()


class PushDeviceBody(BaseModel):
    relay_id: str
    name: str = ""
    platform: str = "ios"
    min: str = "info"
    assistant: bool = True
    preview: bool = True


@router.post("/api/push/devices", dependencies=[authed])
async def push_register(body: PushDeviceBody, request: Request):
    """A phone that wants push notifications from this server (its relay id,
    see push.py)."""
    try:
        device = push.register(body.relay_id, body.name, body.platform, body.min,
                               body.assistant, body.preview, request.state.device)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return device


class PushDeviceUpdateBody(BaseModel):
    min: str | None = None
    assistant: bool | None = None
    preview: bool | None = None
    name: str | None = None


@router.patch("/api/push/devices/{device_id}", dependencies=[authed])
async def push_update(device_id: str, body: PushDeviceUpdateBody):
    device = push.update(device_id, **body.model_dump())
    if device is None:
        raise HTTPException(404, "no such device")
    return device


@router.delete("/api/push/devices/{device_id}", dependencies=[authed])
async def push_remove(device_id: str):
    if not push.remove(device_id):
        raise HTTPException(404, "no such device")
    return {"ok": True}


@router.post("/api/push/test", dependencies=[authed])
async def push_test():
    result = await push.send("Test notification",
                             "Push works: messages from the watch and the assistant reach this phone.",
                             kind="watch", importance="important", thread="watch")
    if not result["sent"]:
        errors = sorted({d["last_error"] for d in push.devices() if d["last_error"]})
        raise HTTPException(502, "Nothing was delivered" + (f": {', '.join(errors)}" if errors else
                                                            " — no phone is registered."))
    return result


