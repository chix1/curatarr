"""Shared HTTP client for the programs Curatarr talks to.

Every call can be written to the activity log with method, path, status and time,
so the user can see exactly what was asked of which program.
"""
import time

import httpx

from .. import events


class ServiceError(Exception):
    pass


class ServiceClient:
    kind = "service"
    auth_header = "X-Api-Key"

    def __init__(self, conn: dict):
        self.conn = conn
        self.name = conn.get("name") or self.kind
        self.base = conn["url"].rstrip("/")
        self.api_key = conn.get("api_key", "")

    def headers(self):
        h = {"Accept": "application/json"}
        if self.api_key:
            h[self.auth_header] = self.api_key
        return h

    def params(self, params):
        return params

    async def request(self, method, path, *, params=None, json=None, data=None, timeout=30.0,
                      log=False, item_id=None, job_id=None, describe=None):
        url = self.base + path
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                resp = await client.request(method, url, params=self.params(params), json=json, data=data,
                                            headers=self.headers())
        except httpx.HTTPError as exc:
            from .. import logs
            logs.write("error", self.kind, f"{method} {path}: could not reach {self.name}: {exc}",
                       duration_ms=int((time.monotonic() - started) * 1000))
            await events.log(self.kind, f"{describe or method + ' ' + path} – could not reach {self.name}: {exc}",
                             level="error", item_id=item_id, job_id=job_id)
            raise ServiceError(f"Could not reach {self.name}: {exc}") from exc
        ms = int((time.monotonic() - started) * 1000)
        ok = resp.status_code < 400
        from .. import logs
        logs.write("debug" if ok and ms < 3000 else "info" if ok else "warning", self.kind,
                   f"{method} {path} → {resp.status_code} in {logs._dur(ms)}", duration_ms=ms, item_id=item_id,
                   detail={"params": {k: v for k, v in (params or {}).items() if "token" not in k.lower() and "key" not in k.lower()}}
                   if params else None)
        if log or not ok:
            await events.log(
                self.kind,
                f"{describe or method + ' ' + path} → {resp.status_code} ({ms} ms)",
                level=("success" if method != "GET" else "info") if ok else "error",
                item_id=item_id, job_id=job_id,
                detail={"method": method, "path": path, "status": resp.status_code, "ms": ms,
                        **({"body": resp.text[:500]} if not ok else {})})
        if not ok:
            raise ServiceError(f"{self.name} answered {resp.status_code}: {resp.text[:200]}")
        if not resp.content:
            return None
        ctype = resp.headers.get("content-type", "")
        return resp.json() if "json" in ctype else resp.content

    async def get(self, path, **kw):
        return await self.request("GET", path, **kw)

    async def test(self) -> str:
        """Return a short description such as 'Radarr 5.14.0'. Raise ServiceError on failure."""
        raise NotImplementedError
