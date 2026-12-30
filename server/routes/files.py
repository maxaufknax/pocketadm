"""The file manager over HTTP: browse, preview, download, measure — and change
things, with the guardrails in files.py (system folders, credentials, versions
for an undo) and a trash for what gets deleted (trash.py)."""
import asyncio
import errno
import os
import queue
import shutil
import threading

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .. import audit, auth, config, demodata, files, trash
from . import authed

router = APIRouter(dependencies=[authed])
# opened by the browser itself: the ticket in the link is the permission
link_router = APIRouter()

# sent along with an error the apps can offer a way out of
NO_TRASH = {"X-PocketADM-Code": "no-trash"}


def _error(e: Exception) -> HTTPException:
    """The status code and a sentence for whatever the file layer raised."""
    if isinstance(e, trash.Unavailable):
        return HTTPException(409, f"{e.strerror} — delete it for good instead", NO_TRASH)
    if isinstance(e, (files.Conflict, FileExistsError)):
        return HTTPException(409, str(e) or "already exists")
    if isinstance(e, ValueError):
        return HTTPException(400, str(e))
    if isinstance(e, OSError) and e.errno:
        # raised by the system: its str() would show container paths
        code, text = {
            errno.ENOSPC: (507, "not enough free space on this drive"),
            errno.EDQUOT: (507, "the disk quota is used up"),
            errno.EROFS: (403, "this drive is mounted read-only"),
            errno.ENOENT: (404, "it is no longer there"),
            errno.ENOTEMPTY: (409, "the folder is not empty"),
            errno.EBUSY: (409, "it is in use by the system"),
            errno.EACCES: (403, "permission denied"),
            errno.EPERM: (403, "the server does not allow changing this (is it write-protected?)"),
        }.get(e.errno, (500, e.strerror or "the server could not do that"))
        return HTTPException(code, text)
    if isinstance(e, PermissionError):
        return HTTPException(403, str(e) or "permission denied")
    if isinstance(e, FileNotFoundError):
        return HTTPException(404, str(e) or "not found")
    return HTTPException(500, str(e) or "the server could not do that")


async def _do(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except Exception as e:  # noqa: BLE001 — mapped to a status code
        raise _error(e)


# ------------------------------------------------------------- looking

@router.get("/api/fs/start")
async def fs_start():
    """Where the file browser opens: "/" when PocketADM sees the whole server."""
    return await _do(files.start)


@router.get("/api/fs")
async def fs_list(path: str = "", want_files: int = Query(0, alias="files"), hidden: int = 0):
    """Directory browser over the configured workspaces (by default the whole
    host). ?files=1 also returns file entries, ?hidden=1 includes dotfiles."""
    return await _do(files.listing, path, bool(want_files), bool(hidden))


@router.get("/api/fs/read")
async def fs_read(path: str, full: bool = False):
    """A text file inside the allowed roots: its first 512 KB, or with ?full=1
    as much as can be edited (4 MB)."""
    return await _do(files.read_text, path, full)


@router.get("/api/fs/raw")
async def fs_raw(path: str, download: bool = False):
    """The file itself, for a preview (images, PDFs, video) or to save it on
    the phone. Range requests work, so large media can be scrubbed."""
    resolved = await _do(files.raw_path, path)
    audit.record("file_download", target=files.display(resolved),
                 detail="download" if download else "preview")
    # a page or drawing stored on the server must never run as PocketADM's own
    return FileResponse(resolved, filename=os.path.basename(resolved),
                        content_disposition_type="attachment" if download else "inline",
                        headers={"Content-Security-Policy": "sandbox; default-src 'none'"})


@router.get("/api/fs/archive")
async def fs_archive(path: str):
    """A folder as a zip file, to save or share on the phone."""
    out = await _do(files.make_archive, path)
    audit.record("file_download", target=files.display(files.resolve(path)), detail="folder as zip")
    return FileResponse(out, filename=os.path.basename(out), media_type="application/zip",
                        content_disposition_type="attachment",
                        background=BackgroundTask(shutil.rmtree, os.path.dirname(out),
                                                  ignore_errors=True))


class LinkBody(BaseModel):
    path: str
    download: bool = False
    zip: bool = False


@router.post("/api/fs/link")
async def fs_link(body: LinkBody, request: Request):
    """A link to one file (or a folder as zip) the browser can open by itself:
    to save it without loading it into memory, or to play it."""
    if body.zip:
        await _do(files.resolve, body.path)
    else:
        await _do(files.raw_path, body.path)
    ticket = auth.issue_file_link(request.state.device, body.model_dump())
    return {"url": f"/api/fs/open?ticket={ticket}"}


@link_router.get("/api/fs/open")
async def fs_open(ticket: str = ""):
    what = auth.file_link(ticket)
    if not what:
        raise HTTPException(403, "this link has expired — open the file again")
    if what["zip"]:
        return await fs_archive(what["path"])
    return await fs_raw(what["path"], what["download"])


@router.get("/api/fs/usage")
async def fs_usage(path: str):
    """What fills a folder: the size of everything directly inside it."""
    try:
        return await files.usage(path)
    except Exception as e:  # noqa: BLE001
        raise _error(e)


@router.get("/api/fs/search")
async def fs_search(path: str, q: str):
    return await _do(files.search, path, q)


@router.get("/api/storage")
async def storage():
    """The server's drives — system disk, data disks, USB drives, network
    shares — with how full each one is."""
    if config.DEMO:
        return demodata.storage()
    return await _do(files.storage)


# ------------------------------------------------------------- changing

class WriteBody(BaseModel):
    path: str
    content: str
    expected_modified: float | None = None
    create: bool = False
    whole: bool = False             # the client had loaded all of a large file


@router.post("/api/fs/write")
async def fs_write(body: WriteBody):
    """Save a text file (or create one with create=true). The previous version
    is kept: POST /api/fs/restore with the returned `version` undoes the save."""
    result = await _do(files.write_text, body.path, body.content,
                       body.expected_modified, body.create, body.whole)
    audit.record("file_create" if body.create else "file_edit", target=result["display"],
                 detail=f"{result['size']} bytes")
    return result


class RestoreBody(BaseModel):
    version: str


@router.post("/api/fs/restore")
async def fs_restore(body: RestoreBody):
    result = await _do(files.restore_version, body.version)
    audit.record("file_restore", target=result["display"])
    return result


class PathNameBody(BaseModel):
    path: str
    name: str


@router.post("/api/fs/mkdir")
async def fs_mkdir(body: PathNameBody):
    result = await _do(files.make_dir, body.path, body.name)
    audit.record("file_mkdir", target=result["display"])
    return result


@router.post("/api/fs/upload")
async def fs_upload(request: Request, path: str, name: str, overwrite: bool = False):
    """The request body is the file itself (any type, streamed to disk). When the
    connection breaks off, nothing on the server has changed."""
    chunks: "queue.Queue[bytes | None | Exception]" = queue.Queue(maxsize=64)
    length = request.headers.get("content-length", "")
    outcome: dict = {}

    def feed():
        while (item := chunks.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item

    def worker():
        try:
            outcome["result"] = files.save_upload(
                path, name, feed(), overwrite, int(length) if length.isdigit() else None)
        except BaseException as e:  # noqa: BLE001
            outcome["error"] = e

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    def put(item) -> None:
        """Hand a chunk over; a worker that already gave up takes none."""
        while thread.is_alive():
            try:
                return chunks.put(item, timeout=0.5)
            except queue.Full:
                continue

    end: Exception | None = ConnectionError("the upload was interrupted — nothing was changed")
    try:
        # read to the end even after a refusal: a browser only shows the answer
        # once it has sent everything
        async for chunk in request.stream():
            if chunk:
                await asyncio.to_thread(put, chunk)
        end = None
    finally:
        await asyncio.to_thread(put, end)
        await asyncio.to_thread(thread.join)
    if "error" in outcome:
        raise _error(outcome["error"])
    result = outcome["result"]
    audit.record("file_upload", target=result["display"], detail=f"{result['size']} bytes")
    return result


@router.post("/api/fs/rename")
async def fs_rename(body: PathNameBody):
    result = await _do(files.rename, body.path, body.name)
    audit.record("file_rename", target=files.display(body.path), detail=f"→ {body.name}")
    return result


class MoveBody(BaseModel):
    paths: list[str]
    dest: str
    action: str = "move"            # "move" | "copy"
    overwrite: bool = False


@router.post("/api/fs/move")
async def fs_move(body: MoveBody):
    if not body.paths:
        raise HTTPException(400, "nothing to move")
    result = await _do(files.move, body.paths, body.dest, body.action == "copy", body.overwrite)
    audit.record("file_copy" if body.action == "copy" else "file_move",
                 target=files.display(body.dest), detail=", ".join(result["done"])[:300])
    return result


class DeleteBody(BaseModel):
    paths: list[str]
    # Clients that know the trash ask for it. Older ones say "this cannot be
    # undone" and expect the space back, so for them deleting stays final.
    trash: bool = False


@router.post("/api/fs/delete")
async def fs_delete(body: DeleteBody):
    if not body.paths:
        raise HTTPException(400, "nothing to delete")
    result = await _do(files.delete, body.paths, body.trash)
    audit.record("file_trash" if body.trash else "file_delete",
                 target=", ".join(result["removed"])[:300])
    return result


class ChmodBody(BaseModel):
    path: str
    mode: str
    recursive: bool = False


@router.post("/api/fs/chmod")
async def fs_chmod(body: ChmodBody):
    result = await _do(files.chmod, body.path, body.mode, body.recursive)
    audit.record("file_chmod", target=result["display"], detail=body.mode)
    return result


class PathBody(BaseModel):
    path: str


@router.post("/api/fs/extract")
async def fs_extract(body: PathBody):
    result = await _do(files.extract, body.path)
    audit.record("file_extract", target=result["display"])
    return result


# ------------------------------------------------------------- the trash

@router.get("/api/fs/trash")
async def fs_trash():
    """What was deleted and can still be put back, newest first."""
    return await _do(trash.listing)


class TrashBody(BaseModel):
    ids: list[str]


@router.post("/api/fs/trash/restore")
async def fs_trash_restore(body: TrashBody):
    result = await _do(trash.restore, body.ids)
    audit.record("file_restore", target=", ".join(r["display"] for r in result["restored"])[:300])
    return result


class EmptyBody(BaseModel):
    ids: list[str] | None = None     # None: everything


@router.post("/api/fs/trash/empty")
async def fs_trash_empty(body: EmptyBody):
    result = await _do(trash.empty, body.ids)
    audit.record("file_delete", target="trash", detail=f"{result['removed']} items for good")
    return result
