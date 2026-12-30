"""The app store: what can be installed, installing it, taking it away."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import appstore, audit, config, dockerapi, home, hostnet, jobs
from . import authed

router = APIRouter()


@router.get("/api/apps", dependencies=[authed])
async def apps():
    installed = await appstore.installed()
    if installed:
        found = await home.domains(await dockerapi.list_containers())
        for info in installed.values():
            info.update(home.web_address(set(info["containers"]), found))
    return {"catalog": appstore.offer(), "installed": installed,
            "catalog_info": appstore.catalog_info(),
            "host": {"public": False, "addresses": ["192.168.1.10"]} if config.DEMO else
                    {"public": bool(hostnet.public_ipv4()), "addresses": hostnet.addresses()}}


@router.post("/api/apps/catalog/refresh", dependencies=[authed])
async def apps_catalog_refresh():
    return await appstore.refresh_remote(force=True)


class CatalogUrlBody(BaseModel):
    url: str


@router.post("/api/apps/catalog/url", dependencies=[authed])
async def apps_catalog_url(body: CatalogUrlBody):
    config.set_catalog_url(body.url)
    info = await appstore.refresh_remote(force=True)
    audit.record("catalog_url", detail=body.url[:120])
    return info


class InstallBody(BaseModel):
    values: dict[str, str] = {}
    access: str = ""        # "network" | "server" | "" = as it is
    follow: bool = False    # answer with a job to follow instead of waiting


@router.post("/api/apps/{app_id}/install", dependencies=[authed])
async def install_app(app_id: str, body: InstallBody):
    async def work(log=None) -> str:
        try:
            out = await appstore.install(app_id, body.values, body.access, log)
        except Exception as e:
            audit.record("app_install", target=app_id, status="error", detail=str(e)[:200])
            raise
        audit.record("app_install", target=app_id)
        return out

    if not body.follow:             # app versions that wait for the answer
        try:
            return {"output": await work()}
        except (ValueError, RuntimeError) as e:
            raise HTTPException(400, str(e))

    try:                            # what can be known now is said now, in the form
        app = await appstore.precheck(app_id, body.values, body.access)
    except appstore.PortTaken as e:
        raise HTTPException(409, str(e), headers={"X-PocketADM-Code": f"port:{e.key}:{e.free}"})
    except ValueError as e:
        raise HTTPException(400, str(e))

    async def job_work(job: jobs.Job) -> None:
        try:
            await work(job.log)
        except (ValueError, RuntimeError) as e:
            return job.finish(False, f"✗ {e}")
        job.finish(True, f"✓ {app['name']} is running")

    title = f"Install {app['name']}"
    job = jobs.running(title) or jobs.start(title, "app-install", job_work)
    return {"job_id": job.id}


@router.post("/api/apps/{app_id}/uninstall", dependencies=[authed])
async def uninstall_app(app_id: str, remove_data: bool = False):
    try:
        out = await appstore.uninstall(app_id, remove_data)
    except (ValueError, RuntimeError) as e:
        audit.record("app_uninstall", target=app_id, status="error", detail=str(e)[:200])
        raise HTTPException(400, str(e))
    audit.record("app_uninstall", target=app_id, detail="with data" if remove_data else "")
    return {"output": out}
