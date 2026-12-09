"""Seek-bar pictures (thumbs.py) through a real Home Assistant and a real ffmpeg: Library, cast, replacement and expiry."""
import asyncio
import os
import shutil
import subprocess
import sys
import time
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components import media_source
from homeassistant.components.media_player import DOMAIN as MP
from homeassistant.helpers.network import NoURLAvailableError

from custom_components.foyer import media_player as player_module
from custom_components.foyer import thumbs as thumbs_module
from custom_components.foyer.media import IDLE_SECONDS
from test_media import CAPS, LIBRARY, make, media_dir  # noqa: F401  (fixture)
from test_protocol2 import CODE, SETTINGS, home, setup_entry, tv  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
ENTITY = "media_player.living_room"


def size(jpeg: bytes) -> tuple[int, int]:
    """Width and height from a JPEG's start-of-frame marker."""
    at = 2
    while at + 9 < len(jpeg):
        marker, length = jpeg[at + 1], int.from_bytes(jpeg[at + 2:at + 4], "big")
        if 0xC0 <= marker <= 0xC2:
            return int.from_bytes(jpeg[at + 7:at + 9], "big"), int.from_bytes(jpeg[at + 5:at + 7], "big")
        at += 2 + length
    raise AssertionError("no start-of-frame marker")


async def picture(client, url, status=200):
    response = await client.get(url)
    assert response.status == status, url
    return await response.read() if status == 200 else None


async def played(hass, tv, name):
    response = await tv.post("play", {"id": LIBRARY + name, "caps": CAPS})
    assert response.status == 200, await response.text()
    return (await tv(player="idle"))["command"]


async def test_library_video_offers_a_picture_every_ten_seconds(hass, tv, media_dir):
    command = await played(hass, tv, "Plain.mp4")  # 12 s, played as it is
    thumbs = command["thumbs"]
    assert thumbs["url"].startswith("/api/foyer/thumbs/") and thumbs["url"].endswith("/")
    assert {key: thumbs[key] for key in ("step", "w", "h", "count")} == {"step": 10, "w": 320, "h": 180, "count": 2}
    found = hass.data["foyer"].thumbs.sources[thumbs["url"].split("/")[-2]]
    assert found.source == "file:" + str(media_dir / "Plain.mp4") and found.command_id == command["id"]
    first = await picture(tv.client, thumbs["url"] + "0.jpg")
    second = await picture(tv.client, thumbs["url"] + "1.jpg")
    assert first[:2] == second[:2] == b"\xff\xd8" and size(first) == size(second) == (320, 180)
    assert first != second  # 0 s and 10 s of a moving test picture
    for name in ("2.jpg", "01.jpg", "-1.jpg", "x.jpg", "0.png", "100000.jpg"):
        await picture(tv.client, thumbs["url"] + name, 404)
    await picture(tv.client, "/api/foyer/thumbs/" + "A" * 24 + "/0.jpg", 404)
    await picture(tv.client, "/api/foyer/thumbs/short/0.jpg", 404)


async def test_repackaged_film_has_pictures_too_and_a_new_cast_replaces_them(hass, tv, media_dir):
    command = await played(hass, tv, "Film.mkv")  # DTS: repackaged to HLS
    assert command["format"] == "hls" and command["thumbs"]["count"] == 2
    old = command["thumbs"]["url"]
    assert size(await picture(tv.client, old + "1.jpg")) == (320, 180)
    newer = await played(hass, tv, "Plain.mp4")
    assert newer["thumbs"]["url"] != old
    await picture(tv.client, old + "0.jpg", 404)
    assert len(hass.data["foyer"].thumbs.sources) == 1


async def test_pictures_last_while_the_tv_plays_and_end_with_the_idle_sweep(hass, tv, media_dir):
    command = await played(hass, tv, "Plain.mp4")
    thumbs = hass.data["foyer"].thumbs
    token = command["thumbs"]["url"].split("/")[-2]
    await tv(player="playing", ack=command["id"], pos="3", dur="12")
    await hass.async_block_till_done()
    thumbs.sources[token].used = time.monotonic() - IDLE_SECONDS - 5
    await thumbs._sweep()
    assert token in thumbs.sources  # still playing
    await tv(player="idle")
    await hass.async_block_till_done()
    thumbs.sources[token].used = time.monotonic() - IDLE_SECONDS - 5
    await thumbs._sweep()
    assert token not in thumbs.sources and thumbs.sweeper is None
    await picture(tv.client, command["thumbs"]["url"] + "0.jpg", 404)


async def test_a_newer_request_drops_an_older_one_still_waiting(hass, tv, media_dir):
    command = await played(hass, tv, "Plain.mp4")
    thumbs = hass.data["foyer"].thumbs
    token = command["thumbs"]["url"].split("/")[-2]
    async with thumbs.busy:
        older = asyncio.ensure_future(thumbs.frame(token, 0))
        await asyncio.sleep(0)
        newer = asyncio.ensure_future(thumbs.frame(token, 1))
        await asyncio.sleep(0)
    assert await older is None  # the TV has moved on: no picture for a point it no longer shows
    assert (await newer)[:2] == b"\xff\xd8"
    assert await thumbs.frame(token, 0) is not None  # asked again, it is made


AUDIO = {"media_content_type": "audio/mpeg", "media_content_id": "http://198.51.100.7/a.mp3"}
IMAGE = {"media_content_type": "image/jpeg", "media_content_id": "http://198.51.100.7/a.jpg"}
VIDEO = {"media_content_type": "video/mp4", "media_content_id": "http://198.51.100.7/a.mp4"}


async def cast(hass, tv, **data):
    await hass.services.async_call(MP, "play_media", {"entity_id": ENTITY, **data}, blocking=True)
    return (await tv(player="idle"))["command"]


async def test_an_announcement_leaves_the_films_pictures_and_the_next_cast_ends_them(hass, tv, media_dir):
    film = await played(hass, tv, "Plain.mp4")
    thumbs = hass.data["foyer"].thumbs
    token = film["thumbs"]["url"].split("/")[-2]
    for data in ({**AUDIO, "announce": True}, {**VIDEO, "announce": True}):
        command = await cast(hass, tv, **data)
        assert command["kind"] == "play" and command["announce"] is True and "thumbs" not in command, data
        assert list(thumbs.sources) == [token] and thumbs.by_tv == {hass.config_entries.async_entries("foyer")[0].entry_id: token}
        assert size(await picture(tv.client, film["thumbs"]["url"] + "0.jpg")) == (320, 180)  # the film still has them
    command = await cast(hass, tv, **AUDIO)  # sound that is not an announcement replaces the film
    assert "thumbs" not in command and thumbs.sources == {}
    await picture(tv.client, film["thumbs"]["url"] + "0.jpg", 404)


@pytest.mark.parametrize("data", [AUDIO, IMAGE, {**IMAGE, "announce": True}], ids=["sound", "picture", "announced picture"])
async def test_sound_and_pictures_get_none_and_end_the_films_pictures(hass, tv, media_dir, data):
    await played(hass, tv, "Plain.mp4")
    assert len(hass.data["foyer"].thumbs.sources) == 1
    command = await cast(hass, tv, **data)
    assert command["kind"] == "play" and "thumbs" not in command
    assert hass.data["foyer"].thumbs.sources == {} and hass.data["foyer"].thumbs.by_tv == {}


async def test_a_camera_view_and_a_dashboard_view_end_the_films_pictures(hass, tv, media_dir):
    thumbs = hass.data["foyer"].thumbs
    await played(hass, tv, "Plain.mp4")
    assert len(thumbs.sources) == 1
    with patch("homeassistant.components.media_source.async_resolve_media",
               AsyncMock(side_effect=media_source.Unresolvable("Camera does not support MJPEG or HLS streaming."))):
        command = await cast(hass, tv, media_content_type="", media_content_id="media-source://camera/camera.door")
    assert command["kind"] == "view" and thumbs.sources == {} and thumbs.by_tv == {}
    await played(hass, tv, "Plain.mp4")
    assert len(thumbs.sources) == 1
    entry = hass.config_entries.async_entries("foyer")[0]
    hass.config_entries.async_update_entry(entry, options={**SETTINGS, "renderer_url": "http://renderer.local:8099",
                                                           "renderer_secret": "renderer-secret-0123"})
    await hass.services.async_call("foyer", "show_view", {"entity_id": ENTITY, "dashboard_path": "lovelace"}, blocking=True)
    assert (await tv(player="idle"))["command"]["kind"] == "view" and thumbs.sources == {} and thumbs.by_tv == {}


async def test_the_sweep_keeps_pictures_while_the_tv_announces(hass, tv, media_dir):
    command = await played(hass, tv, "Plain.mp4")
    thumbs = hass.data["foyer"].thumbs
    token = command["thumbs"]["url"].split("/")[-2]
    await tv(player="playing", ack=command["id"], pos="3", dur="12")
    await tv(player="idle", ann="1")  # an announcement over two minutes long: the film is not what the TV reports
    await hass.async_block_till_done()
    assert hass.data["foyer"].announcing(hass.config_entries.async_entries("foyer")[0].entry_id)
    thumbs.sources[token].used = time.monotonic() - IDLE_SECONDS - 5
    await thumbs._sweep()
    assert token in thumbs.sources and time.monotonic() - thumbs.sources[token].used < 5
    await tv(player="idle")  # the announcement is over and the TV is not playing the film
    await hass.async_block_till_done()
    assert not hass.data["foyer"].announcing(hass.config_entries.async_entries("foyer")[0].entry_id)
    thumbs.sources[token].used = time.monotonic() - IDLE_SECONDS - 5
    await thumbs._sweep()
    assert token not in thumbs.sources and thumbs.by_tv == {} and thumbs.sweeper is None


async def test_a_cancelled_frame_request_ends_its_ffmpeg(hass, tv, media_dir, monkeypatch, tmp_path):
    command = await played(hass, tv, "Plain.mp4")
    thumbs = hass.data["foyer"].thumbs
    token = command["thumbs"]["url"].split("/")[-2]
    pidfile = tmp_path / "child.pid"
    code = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(20)"
    monkeypatch.setattr(thumbs_module, "frame_args", lambda binary, source, seconds: [sys.executable, "-c", code, str(pidfile)])
    task = asyncio.ensure_future(thumbs.frame(token, 0))
    for _ in range(100):
        if pidfile.exists() and pidfile.read_text():
            break
        await asyncio.sleep(0.05)
    pid = int(pidfile.read_text())
    os.kill(pid, 0)  # running
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # gone, and reaped
    assert not thumbs.busy.locked()


async def test_relative_cast_reaches_home_assistant_at_its_internal_address(hass, tv, media_dir, monkeypatch):
    await tv(player="idle")
    seen = []
    monkeypatch.setattr(player_module, "get_url", lambda hass, **kw: seen.append(kw) or "http://ha.internal:8123/")
    await hass.services.async_call(MP, "play_media", {"entity_id": ENTITY, "media_content_type": "video/mp4",
                                                      "media_content_id": "/api/example/film.mp4"}, blocking=True)
    command = (await tv(player="idle"))["command"]
    found = hass.data["foyer"].thumbs.sources[command["thumbs"]["url"].split("/")[-2]]
    assert found.source.startswith("http://ha.internal:8123/api/example/film.mp4") and found.count is None
    assert "count" not in command["thumbs"] and seen == [{"allow_external": False, "allow_cloud": False}]

    def no_url(hass, **kw):
        raise NoURLAvailableError
    monkeypatch.setattr(player_module, "get_url", no_url)
    await hass.services.async_call(MP, "play_media", {"entity_id": ENTITY, "media_content_type": "video/mp4",
                                                      "media_content_id": "/api/example/film.mp4"}, blocking=True)
    command = (await tv(player="idle"))["command"]
    assert "thumbs" not in command and hass.data["foyer"].thumbs.sources == {}


@pytest.fixture
def web_server(media_dir):
    make(media_dir, "Web.mp4", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-movflags", "+faststart")
    server = subprocess.Popen([sys.executable, "-u", "-m", "http.server", "0", "--bind", "127.0.0.1", "--directory",
                               str(media_dir)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        line = server.stdout.readline()  # "Serving HTTP on 127.0.0.1 port 41234 (http://127.0.0.1:41234/) ..."
        yield f"http://127.0.0.1:{line.split(' port ')[1].split()[0]}"
    finally:
        server.terminate()
        server.wait(10)


async def test_url_cast_pictures_come_from_the_address(hass, tv, web_server):
    await tv(player="idle")
    await hass.services.async_call(MP, "play_media", {"entity_id": ENTITY, "media_content_type": "video/mp4",
                                                      "media_content_id": web_server + "/Web.mp4"}, blocking=True)
    thumbs = (await tv(player="idle"))["command"]["thumbs"]
    assert "count" not in thumbs  # length unknown here; the TV knows it from its player
    assert size(await picture(tv.client, thumbs["url"] + "1.jpg")) == (320, 180)
    await picture(tv.client, thumbs["url"] + "30.jpg", 404)  # past the end of a 12 s video
    await picture(tv.client, thumbs["url"] + str(thumbs_module.MAX_FRAMES) + ".jpg", 404)


def whitelist(source):
    args = thumbs_module.frame_args("ffmpeg", source, 40)
    return args[args.index("-protocol_whitelist") + 1]


def test_ffmpeg_reads_a_file_as_a_file_and_an_address_over_the_web_only():
    assert whitelist("file:/media/a.mkv") == "file"
    for address in ("http://198.51.100.7/a.mp4", "https://example.org/a.m3u8"):
        assert whitelist(address) == "http,https,tcp,tls,crypto" and "file" not in whitelist(address).split(","), address
    args = thumbs_module.frame_args("ffmpeg", "file:/media/a.mkv", 40)
    assert args[args.index("-ss") + 1] == "40" and args.index("-ss") < args.index("-i")
    assert thumbs_module.frame_count(12) == 2 and thumbs_module.frame_count(10) == 1 and thumbs_module.frame_count(7260) == 726
    assert thumbs_module.frame_count(10 ** 9) == thumbs_module.MAX_FRAMES
    for unknown in (None, 0, -5, float("nan"), float("inf"), True, "60"):
        assert thumbs_module.frame_count(unknown) is None
        assert thumbs_module.frame_step(unknown) == 10


def test_a_long_video_spreads_its_frames_over_a_longer_step():
    assert thumbs_module.frame_step(21600) == 10 and thumbs_module.frame_count(21600, 10) == 2160  # six hours
    assert thumbs_module.frame_step(21601) == 11 and thumbs_module.frame_count(21601, 11) == 1964
    assert thumbs_module.frame_step(28800) == 14 and thumbs_module.frame_count(28800, 14) == 2058  # eight hours
    assert thumbs_module.frame_step(60) == 10


async def test_an_eight_hour_video_sends_its_step_and_maps_frames_by_it(hass, tv, monkeypatch):
    await tv(player="idle")
    thumbs = hass.data["foyer"].thumbs
    seen = []

    async def grab(source, seconds):
        seen.append(seconds)
        return b"\xff\xd8picture"
    monkeypatch.setattr(thumbs, "_grab", grab)
    long = await thumbs.offer("one", "http://198.51.100.7/long.mp4", 28800)
    assert long.field() == {"url": f"/api/foyer/thumbs/{long.token}/", "step": 14, "w": 320, "h": 180, "count": 2058}
    assert await thumbs.frame(long.token, 100) == b"\xff\xd8picture" and await thumbs.frame(long.token, 2057)
    assert await thumbs.frame(long.token, 2058) is None
    assert seen == [1400, 28798]
    six = await thumbs.offer("two", "http://198.51.100.7/six.mp4", 21600)
    assert six.field()["step"] == 10 and six.field()["count"] == 2160
    await thumbs.frame(six.token, 5)
    assert seen[-1] == 50
