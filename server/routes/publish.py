"""Giving an app an address of its own."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import audit, config, jobs, publish
from . import authed

router = APIRouter()


@router.get("/api/publish", dependencies=[authed])
async def state(container: str = ""):
    if config.DEMO:
        return {"proxy": {"kind": "caddy", "name": "Caddy", "container": "caddy", "needs": ""}, "bases": ["example.com"],
                "published": [], "target": {"container": container, "ports": [80], "port": 80, "domains": []}}
    try:
        target = await publish.target(container) if container else None
    except (ValueError, KeyError) as e:
        raise HTTPException(404, str(e))
    return {"proxy": await publish.proxy(), "bases": await publish.suggestions(), "published": publish.records(), "target": target}


class DomainBody(BaseModel):
    domain: str


@router.post("/api/publish/check", dependencies=[authed])
async def check(body: DomainBody):
    try:
        return await publish.check(body.domain)
    except ValueError as e:
        raise HTTPException(400, str(e))


class PublishBody(DomainBody):
    container: str
    port: int
    app: str = ""


@router.post("/api/publish", dependencies=[authed])
async def start(body: PublishBody):
    try:
        domain = publish.clean_domain(body.domain)
        if not 0 < body.port < 65536:
            raise ValueError("The port is a number between 1 and 65535")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"job_id": publish.start_job(domain, body.container, body.port, body.app[:60] or body.container).id}


@router.post("/api/publish/remove", dependencies=[authed])
async def remove(body: DomainBody):
    try:
        await publish.remove(body.domain)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    audit.record("unpublish", target=body.domain)
    return {"ok": True}


class LoginBody(BaseModel):
    email: str
    password: str
    code: str = ""


@router.post("/api/publish/login", dependencies=[authed])
async def login(body: LoginBody):
    try:
        await publish.npm_login(body.email, body.password, body.code.strip())
    except ValueError as e:
        if str(e) == "code":
            raise HTTPException(400, "Enter the code of your authenticator app too", headers={"X-PocketADM-Code": "code"})
        raise HTTPException(400, str(e))
    audit.record("proxy_login", target="Nginx Proxy Manager", detail=body.email[:80])
    return {"ok": True}


@router.post("/api/publish/logout", dependencies=[authed])
async def logout():
    publish.npm_logout()
    return {"ok": True}


@router.post("/api/publish/setup", dependencies=[authed])
async def setup():
    async def work(job: jobs.Job) -> None:
        try:
            await publish.set_up(job.log)
        except (ValueError, RuntimeError) as e:
            audit.record("proxy_setup", target="Caddy", detail=str(e)[:200], status="error")
            return job.finish(False, f"✗ {e}")
        audit.record("proxy_setup", target="Caddy")
        job.finish(True, "✓ Ready for the first domain")
    title = "Set up Caddy"
    return {"job_id": (jobs.running(title) or jobs.start(title, "publish", work)).id}
