"""The web app's files, small and never stale.

The app is close to a megabyte of plain text; over a phone connection that was
seconds of waiting on every start. Files are compressed once and kept. Browsers
keep them too but ask whether they changed (a 304 with no body), so an update of
PocketADM is there on the next load."""
from __future__ import annotations

import gzip
import os

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles

COMPRESS = (".js", ".css", ".html", ".svg", ".json", ".webmanifest", ".txt")
MIN_SIZE = 1024
_packed: dict[str, tuple[tuple, bytes]] = {}


def _pack(path: str, st: os.stat_result) -> bytes:
    version = (st.st_mtime_ns, st.st_size)
    hit = _packed.get(path)
    if hit and hit[0] == version:
        return hit[1]
    with open(path, "rb") as fh:
        data = gzip.compress(fh.read(), 6, mtime=0)
    _packed[path] = (version, data)
    return data


class WebFiles(StaticFiles):
    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "no-cache"
        path = str(full_path)
        if not path.endswith(COMPRESS) or stat_result.st_size < MIN_SIZE:
            return response
        response.headers["Vary"] = "Accept-Encoding"
        wanted = Headers(scope=scope)
        if response.status_code != 200 or "gzip" not in wanted.get("accept-encoding", "") \
                or "range" in wanted:
            return response
        headers = {k: v for k, v in response.headers.items()
                   if k in ("content-type", "last-modified", "cache-control", "vary")}
        # a different body needs a different name, or a proxy mixes them up
        headers["etag"] = response.headers.get("etag", '""')[:-1] + '-gz"'
        headers["content-encoding"] = "gzip"
        packed = Response(_pack(path, stat_result), status_code=status_code, headers=headers)
        return NotModifiedResponse(packed.headers) if self.is_not_modified(packed.headers, wanted) else packed
