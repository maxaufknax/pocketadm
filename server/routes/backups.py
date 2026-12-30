"""Backups of the apps: the plan, making one, putting one back."""
import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import appbackup, audit, config, demodata, files, jobs
from . import authed

router = APIRouter()


@router.get("/api/app-backups", dependencies=[authed])
async def overview():
    if config.DEMO:
        return demodata.app_backups()
    s, saved, problem = appbackup.settings(), [], ""
    apps = await appbackup.apps()
    if s["target"]:
        try:
            saved = await asyncio.to_thread(appbackup.listing)
        except (ValueError, OSError) as e:
            problem = str(e)
    storage = await asyncio.to_thread(files.storage)
    drives = [{k: d[k] for k in ("mount", "label", "model", "kind", "external", "free", "total")}
              for d in storage["filesystems"] if d["kind"] != "boot" and d["browsable"]]
    running = next((j for j in jobs.recent() if j["kind"] in ("app-backup", "app-restore") and j["status"] == "running"), None)
    return {"settings": {k: s[k] for k in ("target", "every", "at", "keep")}, "problem": problem,
            "apps": [{**a, "containers": [c["name"] for c in a["containers"]]} for a in apps],
            "backups": saved, "drives": drives, "unseen": storage["unseen"], "measuring": appbackup.measure(apps),
            "next": appbackup.next_run(s), "running": running and {"id": running["id"], "title": running["title"]}}


class SettingsBody(BaseModel):
    target: str | None = None
    every: str | None = None
    at: str | None = None
    keep: int | None = None


@router.post("/api/app-backups/settings", dependencies=[authed])
async def change_settings(body: SettingsBody):
    try:
        s = await asyncio.to_thread(appbackup.update_settings, body.model_dump(exclude_none=True))
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    audit.record("app_backup_settings", target=s["target"], detail=f"{s['every']} at {s['at']}, keeps {s['keep']}")
    return {"ok": True}


class ChooseBody(BaseModel):
    app: str
    on: bool | None = None
    source: str = ""
    take: bool | None = None


@router.post("/api/app-backups/choose", dependencies=[authed])
async def choose(body: ChooseBody):
    appbackup.choose(body.app, body.on, body.source, body.take)
    return {"ok": True}


class RunBody(BaseModel):
    app: str = ""


@router.post("/api/app-backups/run", dependencies=[authed])
async def run(body: RunBody):
    app = next((a for a in await appbackup.apps() if a["id"] == body.app), None) if body.app else None
    if body.app and not app:
        raise HTTPException(404, "This app has nothing to back up")
    if not appbackup.settings()["target"]:
        raise HTTPException(400, "Choose where the backups should go first")
    return {"job_id": appbackup.start_job(app).id}


class BackupBody(BaseModel):
    id: str


@router.post("/api/app-backups/restore", dependencies=[authed])
async def restore(body: BackupBody):
    try:
        return {"job_id": (await appbackup.start_restore(body.id)).id}
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))


@router.post("/api/app-backups/delete", dependencies=[authed])
async def delete(body: BackupBody):
    try:
        m = await asyncio.to_thread(appbackup.delete, body.id)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    audit.record("app_backup_delete", target=m["name"], detail=body.id)
    return {"ok": True}
