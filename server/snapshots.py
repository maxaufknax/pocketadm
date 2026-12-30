"""Pre-update snapshots — the safety net under one-tap updates.

Before an update pulls a new image, the currently running image is pinned
under a `helmsman/snapshot:<slug>-<ts>` tag (so `docker image prune` and the
moving upstream tag can't take it away) together with the names of the
containers that ran on it. Rolling back recreates those containers on the
snapshot image — same config, previous version.
"""
import json
import re
import secrets
import time

from . import config, dockerapi, hostrun, jobs, recreate, store

SNAP_FILE = config.DATA_DIR / "snapshots.json"
SNAP_REPO = "helmsman/snapshot"
KEEP_PER_IMAGE = 3


def _load() -> list[dict]:
    try:
        return json.loads(SNAP_FILE.read_text()) if SNAP_FILE.exists() else []
    except Exception:
        return []


def _save(items: list[dict]) -> None:
    store.write_json(SNAP_FILE, items, indent=1)


def list_snapshots() -> list[dict]:
    return sorted(_load(), key=lambda s: -s["time"])


def get(snap_id: str) -> dict | None:
    return next((s for s in _load() if s["id"] == snap_id), None)


def _slug(image: str) -> str:
    base = image.split("@")[0].lower()
    return re.sub(r"[^a-z0-9_.-]+", "-", base).strip("-.")[:48] or "image"


async def create_snapshot(image: str, containers: list[str], running: str = "") -> dict | None:
    """Pin the current image under a snapshot tag. Returns the record,
    or None when there is nothing to snapshot (image missing locally).
    `running` is the id of the image the containers really run on: the tag
    may already point at a newer one that was pulled but never started."""
    info = await dockerapi.inspect_image(running or image)
    if not info or not info.get("Id"):
        return None
    ts = int(time.time())
    tag = f"{_slug(image)}-{ts}"
    await dockerapi.tag_image(info["Id"], SNAP_REPO, tag)
    snap = {"id": secrets.token_hex(5), "time": ts, "image": image,
            "image_id": info["Id"].removeprefix("sha256:")[:12],
            "ref": f"{SNAP_REPO}:{tag}", "containers": containers[:20]}
    items = _load()
    items.append(snap)
    # retention: keep the newest KEEP_PER_IMAGE snapshots per image ref
    same = sorted((s for s in items if s["image"] == image), key=lambda s: -s["time"])
    for old in same[KEEP_PER_IMAGE:]:
        items.remove(old)
        try:
            await dockerapi.remove_image(old["ref"])
        except Exception:
            pass
    _save(items)
    return snap


def _repo(ref: str) -> str:
    repo, _, tag = ref.rpartition(":")
    return repo if repo and "/" not in tag else ref


async def remove_unused_images(log) -> dict:
    """Delete images no container refers to — except restore points, which exist
    for the day an update goes wrong, and PocketADM's own image, which its
    command helper starts from. (`docker image prune -a` takes both.)"""
    used = {c.get("ImageID") for c in await dockerapi.containers_raw()}
    own = _repo(hostrun.HELPER_IMAGE)
    before = await dockerapi.images_size()
    removed = kept = 0
    for image in await dockerapi.list_images():
        tags = [t for t in image.get("RepoTags") or [] if t != "<none>:<none>"]
        if any(t.startswith(SNAP_REPO + ":") for t in tags):
            kept += 1
        if image["Id"] in used:
            continue
        mine = [t for t in tags if _repo(t) in (SNAP_REPO, own)]
        # a digest-only reference would keep an untagged image alive
        for ref in [t for t in tags if t not in mine] or ([] if mine else [image["Id"]]):
            if await dockerapi.remove_image(ref):
                removed += 1
                log(f"  − {ref if ref in tags else 'an untagged image'}")
    return {"removed": removed, "restore_points": kept,
            "freed": max(0, before - await dockerapi.images_size())}


async def delete(snap_id: str) -> bool:
    items = _load()
    snap = next((s for s in items if s["id"] == snap_id), None)
    if not snap:
        return False
    items.remove(snap)
    _save(items)
    try:
        await dockerapi.remove_image(snap["ref"])
    except Exception:
        pass
    return True


def original_ref(ref: str) -> str:
    """The image a restore point was made of. Containers rolled back before 0.27
    run on the restore point's own tag, which no registry has updates for."""
    if ref.startswith(SNAP_REPO + ":"):
        return next((s["image"] for s in _load() if s["ref"] == ref), ref)
    return ref


async def listing() -> list[dict]:
    """The restore points for the app, each with whether it still works and how
    much space only it holds on to."""
    items = list_snapshots()
    try:
        images = {t: i for i in await dockerapi.list_images() for t in i.get("RepoTags") or []}
    except Exception:  # noqa: BLE001 — without Docker the list is still worth showing
        return items
    for s in items:
        image = images.get(s["ref"])
        s["available"] = bool(image)
        s["size"] = (image or {}).get("Size", 0)
    return items


# ---- versions somebody rolled back from: not offered again until the next one

def held(image: str) -> str:
    """The digest of a version of `image` that was rolled back ("" if none)."""
    return (config.settings.get("held_updates") or {}).get(image, "")


def hold(image: str, digest: str) -> None:
    kept = {**(config.settings.get("held_updates") or {})}
    if digest:
        kept[image] = digest
    else:
        kept.pop(image, None)
    config.settings["held_updates"] = kept
    config.save_settings(config.settings)


def _digests(info: dict | None) -> list[str]:
    return [d.split("@")[1] for d in (info or {}).get("RepoDigests") or [] if "@" in d]


async def _point_back(snap: dict) -> str:
    """Give the image its name back, so the container still belongs to its
    compose file and keeps getting updates. Returns the reference to start from."""
    image = snap["image"]
    if "@" in image or image.startswith(SNAP_REPO + ":"):
        return snap["ref"]                  # pinned by digest: the name cannot move
    repo, _, tag = image.rpartition(":")
    if not repo or "/" in tag:
        repo, tag = image, "latest"
    await dockerapi.tag_image(snap["ref"], repo, tag)
    return image


def start_rollback_job(snap: dict) -> jobs.Job:
    """Recreate the snapshot's containers on the pinned previous image."""

    async def work(job: jobs.Job) -> None:
        from . import updates  # runtime import (updates imports us)
        info = await dockerapi.inspect_image(snap["ref"])
        if not info:
            job.finish(False, f"✗ Snapshot image {snap['ref']} no longer exists")
            return
        containers = {c["name"] for c in await dockerapi.list_containers(all_=True)}
        job.log(f"↩ Rolling back to {snap['image']} as of "
                f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(snap['time']))} "
                f"(image {snap['image_id']})")
        leaving = await dockerapi.inspect_image(snap["image"])
        image = await _point_back(snap)
        done, missing, failed = 0, [], []
        for name in snap["containers"]:
            if name not in containers:
                missing.append(name)
                job.log(f"◌ {name}: container not found anymore — skipped")
                continue
            try:
                if await recreate.runs(name, info["Id"], image):
                    job.log(f"✓ {name} is on the previous version")
                    done += 1
                    continue
                async with job.step(f"♻ Recreating {name} on the previous version …"):
                    new_id = await recreate.recreate(name, job.log, image=image)
            except Exception as e:  # noqa: BLE001 — the others still get their turn
                failed.append(name)
                job.log(f"✗ {name}: {e}")
                continue
            job.log(f"✓ {name} is back ({new_id})")
            done += 1
        updates._cache["time"] = 0
        if done and leaving and leaving.get("Id") != info.get("Id"):
            digests = _digests(leaving)
            if digests:
                hold(snap["image"], digests[0])
                job.log("  The version you left is not offered again — the next one will be")
        if done and not failed:
            job.finish(True, f"✓ Rollback finished — {done} container"
                             f"{'s' if done != 1 else ''} back on the previous version"
                             + (f" ({len(missing)} skipped)" if missing else ""))
        elif failed:
            if not done and leaving:        # nothing changed: neither should the name
                await _retag(leaving["Id"], snap["image"])
            job.finish(False, f"✗ Rollback incomplete: {', '.join(failed)} could not be rolled back")
        else:
            job.finish(False, "✗ Rollback found none of the snapshot's containers")

    return jobs.start(f"Roll back {snap['image']}", "rollback", work)


async def _retag(image_id: str, ref: str) -> None:
    repo, _, tag = ref.rpartition(":")
    if repo and "/" not in tag and "@" not in ref:
        await dockerapi.tag_image(image_id, repo, tag)
