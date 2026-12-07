"""The house's cameras, as devices: read from the cameras service's list.

The cameras service owns its cameras (adding one, its stream, its settings);
this only lists them, so a camera can be put on the floor plan beside the
lamps and the assistant can say which room it watches. Polled every few
minutes: cameras are added by hand, rarely, and a scan is one small GET.
"""
from __future__ import annotations

import asyncio
import logging

import aiohttp

from .registry import Candidate

log = logging.getLogger("home_devices.cameras")


def candidates(listing: dict) -> list[Candidate]:
    """`GET /api/cameras` -> one candidate per camera: {id: {name, ...}}."""
    out = []
    for cam_id, cam in (listing or {}).items():
        if not isinstance(cam, dict):
            continue
        key = str(cam.get("camera_id") or cam_id)
        out.append(Candidate(key=f"cam:{key}", backend="cam", name=str(cam.get("name") or key),
                             kind="camera"))
    return out


class Cameras:
    def __init__(self, url: str, on_scan, interval: float = 300):
        self.url = (url or "").rstrip("/")
        self.on_scan, self.interval = on_scan, interval

    async def scan(self) -> list[Candidate]:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
            async with http.get(f"{self.url}/api/cameras") as r:
                r.raise_for_status()
                return candidates(await r.json())

    async def run(self):
        if not self.url:
            log.info("cameras: no HOME_DEVICES_CAMERAS_URL, not listing cameras")
            return
        while True:
            try:
                self.on_scan(await self.scan())
            except Exception as exc:  # noqa: BLE001 -- a camera service down is not this one down
                log.warning("cameras: could not list them: %s", exc)
            await asyncio.sleep(self.interval)
