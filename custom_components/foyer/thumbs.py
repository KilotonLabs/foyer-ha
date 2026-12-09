"""Seek-bar pictures: one small JPEG per ten seconds of an on-demand video, made by Home Assistant's ffmpeg when the TV asks.

Roku's certification asks for pictures while seeking a video over 15 minutes (criterion 4.7). Foyer draws its own seek bar,
so a play command carries a "thumbs" address and the TV fetches the frame nearest the point it is seeking to. Nothing is
made ahead of time: each frame is one short ffmpeg run, kept in a small cache, and the address ends with the idle sweep.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import secrets
import time
from collections import OrderedDict

from aiohttp import web
from homeassistant.components.http import HomeAssistantView

from .media import IDLE_SECONDS, TOKEN_RE, _nice

_LOGGER = logging.getLogger(__name__)
STEP = 10  # Seconds between frames.
WIDTH, HEIGHT = 320, 180  # Every frame, letterboxed to 16:9.
MAX_FRAMES = 2160  # Six hours: the limit for a video whose length Home Assistant does not know.
KEEP = 60  # Frames kept in memory per video, about 10-20 KB each.
FRAME_SECONDS = 20  # One frame's time limit.
MAX_BYTES = 500_000
NAME_RE = re.compile(r"^(0|[1-9][0-9]{0,4})\.jpg$")
FILE_PROTOCOLS = "file"  # A Library file is read as a file and nothing else.
WEB_PROTOCOLS = "http,https,tcp,tls,crypto"  # A cast address is read over the web and never as a file.


def protocols(source: str) -> str:
    return FILE_PROTOCOLS if source.startswith("file:") else WEB_PROTOCOLS


def valid_duration(duration) -> bool:
    return isinstance(duration, (int, float)) and not isinstance(duration, bool) and 0 < duration < math.inf


def frame_step(duration) -> int:
    """Seconds between frames: 10, or more for a video too long to give every ten seconds a frame within MAX_FRAMES."""
    return max(STEP, math.ceil(duration / MAX_FRAMES)) if valid_duration(duration) else STEP


def frame_count(duration, step: int = STEP) -> int | None:
    """Frames at 0, step, 2 x step ... seconds up to the end; None when the length is unknown."""
    if not valid_duration(duration):
        return None
    return min(MAX_FRAMES, max(1, math.ceil(duration / step)))


def frame_args(binary: str, source: str, seconds: int) -> list:
    picture = f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:black"
    return [*_nice(), binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", protocols(source),
            "-ss", str(seconds), "-i", source, "-map", "0:v:0", "-frames:v", "1", "-an", "-sn", "-dn", "-vf", picture,
            "-pix_fmt", "yuvj420p", "-q:v", "5", "-f", "image2", "-c:v", "mjpeg", "pipe:1"]


class Source:
    """One video's pictures for one TV, alive while that TV plays the command that carried them."""

    def __init__(self, token: str, entry_id: str, source: str, count: int | None, step: int = STEP):
        self.token, self.entry_id, self.source, self.count, self.step = token, entry_id, source, count, step
        self.command_id: str | None = None
        self.used = time.monotonic()
        self.frames: OrderedDict = OrderedDict()
        self.wanted = -1  # The newest frame the TV asked for; an older request still waiting is dropped.

    def field(self) -> dict:
        thumbs = {"url": f"/api/foyer/thumbs/{self.token}/", "step": self.step, "w": WIDTH, "h": HEIGHT}
        if self.count is not None:
            thumbs["count"] = self.count
        return thumbs


class Thumbs:
    def __init__(self, hass, media, announcing=lambda entry_id: False):
        self.hass, self.media = hass, media  # media.ffmpeg() and media.alive() are shared with repackaged streams.
        self.announcing = announcing  # Whether a TV is showing an announcement over its video.
        self.sources: dict[str, Source] = {}
        self.by_tv: dict[str, str] = {}
        self.busy = asyncio.Lock()  # One frame at a time on this box.
        self.sweeper = None

    async def offer(self, entry_id: str, source: str, duration=None) -> Source | None:
        """source is "file:<path>" or an absolute http(s) address. The caller ends the TV's last ones first (end_tv)."""
        if not source.startswith(("file:/", "http://", "https://")):
            return None
        if not await self.hass.async_add_executor_job(self.media.ffmpeg):
            return None
        token = secrets.token_urlsafe(18)
        step = frame_step(duration)
        found = Source(token, entry_id, source, frame_count(duration, step), step)
        self.sources[token] = found
        self.by_tv[entry_id] = token
        if self.sweeper is None:
            from datetime import timedelta
            from homeassistant.helpers.event import async_track_time_interval
            self.sweeper = async_track_time_interval(self.hass, self._sweep, timedelta(seconds=30))
        return found

    def end_tv(self, entry_id: str) -> None:
        token = self.by_tv.pop(entry_id, None)
        if token is not None:
            self.sources.pop(token, None)

    async def frame(self, token: str, number: int) -> bytes | None:
        found = self.sources.get(token) if TOKEN_RE.fullmatch(token) else None
        if found is None or number >= (found.count or MAX_FRAMES):
            return None
        found.used = time.monotonic()
        if number in found.frames:
            found.frames.move_to_end(number)
            return found.frames[number]
        found.wanted = number
        async with self.busy:
            if found.wanted != number or self.sources.get(token) is not found:
                return None  # The TV has moved on, or the video ended, while this waited.
            if number in found.frames:
                return found.frames[number]
            picture = await self._grab(found.source, number * found.step)
        if picture is not None:
            found.frames[number] = picture
            while len(found.frames) > KEEP:
                found.frames.popitem(last=False)
        return picture

    async def _grab(self, source: str, seconds: int) -> bytes | None:
        binary = await self.hass.async_add_executor_job(self.media.ffmpeg)
        if not binary:
            return None
        try:
            process = await asyncio.create_subprocess_exec(*frame_args(binary, source, seconds), stdin=asyncio.subprocess.DEVNULL,
                                                           stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        except OSError as err:
            _LOGGER.debug("Could not start ffmpeg for a seek picture: %s", type(err).__name__)
            return None
        try:
            async with asyncio.timeout(FRAME_SECONDS):
                output, _ = await process.communicate()
        except TimeoutError:
            return None
        finally:
            if process.returncode is None:  # Timed out or cancelled: the next frame must not start beside a running one.
                process.kill()
                await asyncio.shield(process.wait())
        if process.returncode != 0 or not output.startswith(b"\xff\xd8") or len(output) > MAX_BYTES:
            return None  # Past the end, unreadable, or not a JPEG.
        return output

    async def _sweep(self, _now=None) -> None:
        now = time.monotonic()
        for token, found in list(self.sources.items()):
            if found.command_id is not None and (self.media.alive(found) or self.announcing(found.entry_id)):
                found.used = now
            elif now - found.used > IDLE_SECONDS:
                self.sources.pop(token, None)
                if self.by_tv.get(found.entry_id) == token:
                    del self.by_tv[found.entry_id]
        if not self.sources and self.sweeper is not None:
            self.sweeper()
            self.sweeper = None

    async def shutdown(self, _event=None) -> None:
        self.sources.clear()
        self.by_tv.clear()
        if self.sweeper is not None:
            self.sweeper()
            self.sweeper = None


class ThumbsView(HomeAssistantView):
    url = "/api/foyer/thumbs/{token}/{name}"
    name = "api:foyer:thumbs"
    requires_auth = False  # The unguessable token in the address is the credential, as for repackaged streams.

    def __init__(self, thumbs: Thumbs):
        self.thumbs = thumbs

    async def get(self, request, token, name):
        match = NAME_RE.fullmatch(name)
        picture = await self.thumbs.frame(token, int(match.group(1))) if match else None
        if picture is None:
            raise web.HTTPNotFound
        return web.Response(body=picture, content_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})
