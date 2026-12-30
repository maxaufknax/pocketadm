"""The Home screen in one request."""
from fastapi import APIRouter
from pydantic import BaseModel

from .. import config, home
from . import authed

router = APIRouter(dependencies=[authed])


@router.get("/api/home")
async def get_home(since: float = 0):
    """What needs attention, the apps to open, and — with `since`, the time of
    the last visit — what happened in between."""
    return await home.build(since)


class HiddenBody(BaseModel):
    hidden: list[str]


@router.post("/api/home/apps")
async def set_home_apps(body: HiddenBody):
    """Which apps not to show on Home."""
    config.settings["home_hidden"] = sorted({str(x)[:80] for x in body.hidden})[:300]
    config.save_settings(config.settings)
    return {"ok": True}
