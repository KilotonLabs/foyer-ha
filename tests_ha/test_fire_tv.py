"""Fire TV: found, opened and paired over DIAL, and told about casts through its own held status poll."""
import asyncio
import ipaddress
import time
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.foyer.api import lan_host, lan_request, search_dial as SEARCH  # The real one; the tests' fixture replaces it.
from custom_components.foyer.core import DIAL_ST, activate_pairing, digest, new_pairing, resume_proof

HOST, OTHER = "192.168.1.60", "192.168.1.61"
UDN = "00000000-0000-4000-8000-000000000001"
SERIAL = "firetv-" + UDN
BASE = {"title": "Den", "entities": ["light.lamp"], "scenes": [], "attention_when_on": []}
# Word for word what a Fire TV Stick (AFTMM, Fire OS 6) answered on 12-28, with another name and id.
XML = ('<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0" xmlns:r="urn:restful-tv-org:schemas:upnp-dd"> <specVersion> '
       '<major>1</major> <minor>0</minor> </specVersion> <device> <deviceType>urn:schemas-upnp-org:device:tvdevice:1</deviceType> '
       '<friendlyName>Den Fire TV</friendlyName> <manufacturer>Amazon</manufacturer> <modelName>AFTMM</modelName> '
       f'<UDN>uuid:{UDN}</UDN> </device></root>')


def info(host=HOST):
    return SsdpServiceInfo(ssdp_usn=f"uuid:{UDN}::{DIAL_ST}", ssdp_st=DIAL_ST, ssdp_location=f"http://{host}:60000/dd.xml", upnp={})


def app(host=HOST):
    return f"http://{host}:8009/apps/com.kilotonlabs.Foyer"


def describe(mock, host=HOST, xml=XML, apps=None, installed=200, opened=201):
    mock.get(f"http://{host}:60000/dd.xml", text=xml, headers={"Application-URL": apps or f"http://{host}:8009/apps/"})
    mock.get(app(host), status=installed)
    mock.post(app(host), status=opened)


def posts(mock):
    return [(str(url), data) for method, url, data, _ in mock.mock_calls if method.upper() == "POST"]


@pytest.fixture
def heard(answered):
    answered.side_effect = lambda *_: {HOST: f"http://{HOST}:60000/dd.xml"}
    return answered


async def discover(hass, host=HOST):
    return await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=info(host))


async def test_found_opened_and_paired_with_no_code_to_type(hass, hass_client_no_auth, aioclient_mock, heard):
    hass.config.internal_url = "http://192.168.1.2:8123"
    describe(aioclient_mock)
    result = await discover(hass)
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "discovery_confirm")
    assert result["description_placeholders"] == {"name": "Den Fire TV"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    (url, payload), = posts(aioclient_mock)
    query = {key: value[0] for key, value in parse_qs(payload).items()}
    assert url == app() and set(query) == {"contentId", "mediaType", "server", "code", "match"}
    assert (query["contentId"], query["server"]) == ("pair", "http://192.168.1.2:8123")
    assert query["match"] == result["description_placeholders"]["match"]
    client = await hass_client_no_auth()
    pairing = asyncio.ensure_future(client.post("/api/foyer/pair", json={"code": query["code"]}))
    for _ in range(100):  # The frontend asks again until the TV has paired.
        await asyncio.sleep(0.02)
        if hass.config_entries.async_entries("foyer"):
            break
        progress = hass.config_entries.flow.async_progress_by_handler("foyer")
        if progress and progress[0]["step_id"] in ("link", "finish"):
            await hass.config_entries.flow.async_configure(result["flow_id"])
    assert (await pairing).status == 200
    entry, = hass.config_entries.async_entries("foyer")
    assert entry.unique_id == SERIAL and entry.title == "Den Fire TV"
    assert (entry.data["tv_host"], entry.data["tv_app"], entry.data["tv_platform"]) == (HOST, "com.kilotonlabs.Foyer", "firetv")
    result = await discover(hass)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")


@pytest.mark.parametrize(("change", "reason"), [
    ({"installed": 404}, "app_not_installed"), ({"installed": 500}, "cannot_connect"),
    ({"xml": XML.replace("Amazon", "Roku")}, "cannot_connect"), ({"xml": XML.replace("uuid:", "")}, "cannot_connect"),
    ({"apps": f"http://{OTHER}:8009/apps/"}, "cannot_connect"), ({"apps": "http://example.com/apps/"}, "cannot_connect"),
    ({"apps": f"https://{HOST}:8009/apps/"}, "cannot_connect"), ({"apps": f"http://u:p@{HOST}:8009/apps/"}, "cannot_connect"),
    ({"apps": "http://["}, "cannot_connect")])
async def test_what_is_no_fire_tv_with_foyer_is_turned_away(hass, aioclient_mock, change, reason):
    describe(aioclient_mock, **change)
    result = await discover(hass)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, reason)
    assert posts(aioclient_mock) == []


async def test_a_public_address_is_never_asked(hass, aioclient_mock):
    result = await discover(hass, "8.8.8.8")
    assert result["reason"] == "cannot_connect" and aioclient_mock.call_count == 0


async def test_adding_foyer_by_hand_offers_the_fire_tv_it_finds(hass, aioclient_mock, heard):
    hass.config.internal_url = "http://192.168.1.2:8123"
    describe(aioclient_mock)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "fire_tv")
    options = result["data_schema"].schema["tv"].config["options"]
    assert options == [{"value": SERIAL, "label": "Den Fire TV"}, {"value": "other", "label": "other"}]  # Its text is in strings.json.
    assert result["data_schema"].schema["tv"].config["translation_key"] == "fire_tv"
    chosen = await hass.config_entries.flow.async_configure(result["flow_id"], {"tv": SERIAL})
    assert (chosen["type"], chosen["step_id"]) == (FlowResultType.FORM, "user")
    opened = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    assert opened["type"] is FlowResultType.SHOW_PROGRESS and posts(aioclient_mock)[0][0] == app()
    assert hass.config_entries.flow.async_get(result["flow_id"])["context"]["unique_id"] == SERIAL


async def test_another_tv_is_paired_with_a_code_as_before(hass, aioclient_mock, heard):
    describe(aioclient_mock)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"tv": "other"})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    assert result["step_id"] == "pair" and posts(aioclient_mock) == [] and heard.call_count == 1


@pytest.mark.parametrize("case", ["no TV", "no app", "set up already"])
async def test_nothing_new_found_goes_straight_to_the_form(hass, aioclient_mock, heard, case):
    describe(aioclient_mock, installed=404 if case == "no app" else 200)
    if case == "no TV":
        heard.side_effect = lambda *_: {}
    if case == "set up already":
        MockConfigEntry(domain="foyer", version=2, unique_id=SERIAL, data={"settings": SETTINGS, "token_hash": ""}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "user")


async def test_the_search_asks_for_dial_and_believes_only_the_tv_itself(hass):
    """Real sockets are off in tests, so the network here is a stand-in that answers each search."""
    sent, closed = [], []
    good = f"HTTP/1.1 200 OK\r\nLOCATION: http://{HOST}:60000/dd.xml\r\nST: {DIAL_ST}\r\n\r\n".encode()

    class Network:
        def __init__(self, answers):
            self.answers = answers

        def sendto(self, data, to):
            sent.append((data, to))
            if len(sent) == 1:
                return  # The first datagram is lost.
            self.answers.datagram_received(good.replace(HOST.encode(), b"8.8.8.8"), ("8.8.8.8", 1900))
            self.answers.datagram_received(good, (OTHER, 1900))  # Points at a TV other than the one that answers.
            self.answers.datagram_received(good.replace(b"service:dial", b"service:other"), (HOST, 1900))
            self.answers.datagram_received(b"\xff\x00", (HOST, 1900))
            self.answers.datagram_received(good, (HOST, 40000))

        def close(self):
            closed.append(True)

    async def endpoint(factory, sock):
        return Network(factory()), None
    addresses = [ipaddress.ip_address(a) for a in ("192.168.1.2", "127.0.0.1", "fe80::1")]
    begin = time.monotonic()
    with patch("custom_components.foyer.api.socket.socket", MagicMock()), patch.object(hass.loop, "create_datagram_endpoint", endpoint), \
            patch("homeassistant.components.network.async_get_enabled_source_ips", AsyncMock(return_value=addresses)):
        assert await SEARCH(hass, HOST) == {HOST: f"http://{HOST}:60000/dd.xml"}
    assert time.monotonic() - begin < 1.5 and closed == [True]
    assert len(sent) == 2 and sent[0][1] == ("239.255.255.250", 1900) and f"ST: {DIAL_ST}".encode() in sent[0][0]


@pytest.mark.parametrize("opened", [404, 403, 500])
async def test_a_tv_that_does_not_open_the_app_can_be_tried_again(hass, aioclient_mock, heard, opened):
    hass.config.internal_url = "http://192.168.1.2:8123"
    describe(aioclient_mock, opened=opened)
    result = await discover(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    assert (result["step_id"], result["errors"]) == ("link", {"base": "launch_failed_fire_tv"})
    assert not hass.data["foyer"].pending.claim(parse_qs(posts(aioclient_mock)[0][1])["code"][0], "token")


TOKEN = "t" * 43


@pytest.fixture
async def tv(hass, hass_client_no_auth, aioclient_mock):
    """A paired Fire TV. The test client polls from 127.0.0.1, so the TV's own address is put in afterwards."""
    hass.states.async_set("camera.door", "idle", {"friendly_name": "Door"})
    entry = MockConfigEntry(domain="foyer", title="Den", version=2, unique_id=SERIAL, data={
        "settings": {**SETTINGS, "cameras": ["camera.door"]}, "token_hash": digest(TOKEN), "pair_hash": "", "pair_expires": 0,
        "tv_host": HOST, "tv_app": "com.kilotonlabs.Foyer", "tv_platform": "firetv"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    describe(aioclient_mock)
    client = await hass_client_no_auth()

    async def poll(platform="firetv", **query):
        headers = {"Authorization": "Bearer " + TOKEN, "X-Foyer-App": "com.kilotonlabs.Foyer"}
        if platform:
            headers["X-Foyer-Platform"] = platform
        return await client.get("/api/foyer/status", params=query, headers=headers)
    poll.entry, poll.runtime = entry, hass.data["foyer"]
    poll.link = poll.runtime.link(entry.entry_id)
    return poll


SETTINGS = {"title": "Den", "areas": [], "entities": [], "exclude": [], "favorites": [], "scenes": [], "attention_when_on": [],
            "weather": "", "allow_control": True, "allow_guarded": False, "library": True, "convert": False,
            "renderer_url": "", "renderer_secret": ""}


async def test_a_cast_opens_a_closed_app(hass, tv, aioclient_mock, heard):
    await hass.services.async_call("foyer", "show_camera", {"entity_id": "media_player.den", "camera": "camera.door"}, blocking=True)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert posts(aioclient_mock) == [(app(), "contentId=cast&mediaType=special")]
    assert tv.link.wake == "ok" and tv.link.command["back"] is None
    assert not [call for call in aioclient_mock.mock_calls if ":8060" in str(call[1])]  # Nothing Roku is asked of a Fire TV.


@pytest.mark.parametrize(("change", "wake"), [({"opened": 404}, "not_installed"), ({"opened": 500}, "error"), ({}, "unreachable")])
async def test_a_tv_that_does_not_open_is_reported(hass, tv, aioclient_mock, heard, change, wake):
    aioclient_mock.clear_requests()
    describe(aioclient_mock, **change)
    if wake == "unreachable":
        heard.side_effect = lambda *_: {}  # The TV is off.
    await tv.runtime.wake(tv.entry.entry_id)
    assert tv.link.wake == wake


async def test_a_tv_with_a_new_address_is_found_by_its_id(hass, tv, aioclient_mock, heard):
    """The router gave the TV another address, and another Fire TV has the old one now."""
    aioclient_mock.clear_requests()
    describe(aioclient_mock, xml=XML.replace("000000000001", "000000000002"))
    describe(aioclient_mock, OTHER)
    heard.side_effect = lambda *_: {host: f"http://{host}:60000/dd.xml" for host in (HOST, OTHER)}
    await tv.runtime.wake(tv.entry.entry_id)
    assert [url for url, _ in posts(aioclient_mock)] == [app(OTHER)]
    assert tv.link.wake == "ok" and tv.entry.data["tv_host"] == OTHER and tv.runtime.host(tv.entry.entry_id) == OTHER


async def test_a_plain_stop_never_opens_the_app(hass, tv, aioclient_mock, heard):
    await tv.runtime.wake(tv.entry.entry_id, launch=False)
    assert posts(aioclient_mock) == [] and tv.link.wake == "unknown"


async def test_an_open_app_gets_the_cast_at_once_and_is_not_opened_again(hass, tv, aioclient_mock, heard):
    assert (await tv(player="idle")).status == 200
    held = asyncio.ensure_future(tv(player="idle", wait="1"))
    await asyncio.sleep(0.3)
    assert not held.done()
    begin = time.monotonic()
    with patch("custom_components.foyer.api.WAKE_GRACE", 0.4):
        await hass.services.async_call("foyer", "show_camera", {"entity_id": "media_player.den", "camera": "camera.door"}, blocking=True)
        command = (await (await held).json())["command"]
        assert command["kind"] == "camera" and time.monotonic() - begin < 1
        assert (await tv(player="idle", ack=command["id"])).status == 200
        await hass.async_block_till_done(wait_background_tasks=True)
    assert posts(aioclient_mock) == [] and tv.link.wake == "ok" and tv.link.command is None


async def test_an_app_that_just_closed_is_opened(hass, tv, aioclient_mock, heard):
    assert (await tv(player="idle")).status == 200
    tv.link.remote = HOST
    with patch("custom_components.foyer.api.WAKE_GRACE", 0.05):
        await hass.services.async_call("foyer", "show_camera", {"entity_id": "media_player.den", "camera": "camera.door"}, blocking=True)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(posts(aioclient_mock)) == 1


async def test_a_held_poll_ends_by_itself_and_an_old_one_is_not_held(hass, tv):
    with patch("custom_components.foyer.api.POLL_SECONDS", 0.3):
        begin = time.monotonic()
        data = await (await tv(player="idle", wait="1")).json()
        assert 0.25 < time.monotonic() - begin < 2 and data["command"] is None and "home" in data
    begin = time.monotonic()
    assert (await tv(player="idle")).status == 200
    assert time.monotonic() - begin < 1  # The Roku app sends no "wait".


async def test_a_held_poll_sees_a_change_of_the_home_and_a_revoked_tv(hass, tv):
    rev = (await (await tv(player="idle")).json())["rev"]
    held = asyncio.ensure_future(tv(player="idle", wait="1", rev=rev))
    await asyncio.sleep(0.1)
    hass.states.async_set("camera.door", "recording", {"friendly_name": "Front door"})
    assert (await (await held).json())["home"]
    held = asyncio.ensure_future(tv(player="idle", wait="1"))
    await asyncio.sleep(0.1)
    hass.config_entries.async_update_entry(tv.entry, data={**tv.entry.data, "token_hash": ""})
    assert (await held).status == 401


async def test_foyer_reloading_does_not_look_like_a_revoked_tv(hass, tv):
    held = asyncio.ensure_future(tv(player="idle", wait="1"))
    await asyncio.sleep(0.1)
    assert await hass.config_entries.async_unload(tv.entry.entry_id)
    assert (await held).status == 503


async def test_the_platform_follows_the_app_that_polls(hass, tv):
    assert tv.link.platform == "firetv"  # Known after a restart, before the first poll.
    await tv(platform=None, player="idle")
    assert (tv.link.platform, tv.entry.data["tv_platform"]) == ("roku", "roku")
    await tv(player="idle")
    assert tv.entry.data["tv_platform"] == "firetv"


@pytest.mark.learn_tv
async def test_a_fire_tv_paired_by_hand_gets_its_id_so_discovery_knows_it(hass, aioclient_mock, heard):
    describe(aioclient_mock)
    entry = MockConfigEntry(domain="foyer", source="user", title="Den", version=2, data={
        "settings": SETTINGS, "token_hash": digest(TOKEN), "pair_hash": "", "pair_expires": 0, "tv_host": HOST,
        "tv_app": "com.kilotonlabs.Foyer", "tv_platform": "firetv"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.unique_id == SERIAL
    result = await discover(hass)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")


SERIAL_B = SERIAL[:-1] + "2"
XML_B = XML.replace("000000000001", "000000000002")


def everyone(*_):
    return {host: f"http://{host}:60000/dd.xml" for host in (HOST, OTHER)}


def entry_of(hass, title="Den", unique_id=None, **data):
    entry = MockConfigEntry(domain="foyer", source="user", title=title, version=2, unique_id=unique_id, data={
        "settings": SETTINGS, "token_hash": digest(TOKEN), "pair_hash": "", "pair_expires": 0, **data})
    entry.add_to_hass(hass)
    return entry


@pytest.mark.learn_tv
async def test_an_entry_paired_again_with_another_tv_opens_that_tv(hass, hass_client_no_auth, aioclient_mock, heard):
    """Den was TV A. It is paired again with TV B, whose id the entry Bedroom holds, so A's id stays on Den, provisional."""
    describe(aioclient_mock)
    describe(aioclient_mock, OTHER, xml=XML_B)
    firetv = {"tv_app": "com.kilotonlabs.Foyer", "tv_platform": "firetv", "uid_checked": True}
    den = entry_of(hass, unique_id=SERIAL, tv_host=HOST, **firetv)
    entry_of(hass, "Bedroom", SERIAL_B, **{**firetv, "tv_host": OTHER, "token_hash": digest("x" * 43)})
    assert await hass.config_entries.async_setup(den.entry_id)
    await hass.async_block_till_done()
    heard.side_effect = everyone
    code, pairing = new_pairing()
    hass.config_entries.async_update_entry(den, data={**den.data, **activate_pairing(pairing)})
    client = await hass_client_no_auth()
    token = (await (await client.post("/api/foyer/pair", json={"code": code})).json())["token"]
    runtime = hass.data["foyer"]
    with patch("custom_components.foyer.api.lan_host", lambda value, loopback=True: OTHER if value == "127.0.0.1" else (str(value) if value else None)):
        headers = {"Authorization": "Bearer " + token, "X-Foyer-App": "com.kilotonlabs.Foyer", "X-Foyer-Platform": "firetv"}
        assert (await client.get("/api/foyer/status", headers=headers)).status == 200
        await hass.async_block_till_done()
        assert den.unique_id == SERIAL and den.data["uid_provisional"]
        runtime.link(den.entry_id).last_seen = None  # The app is closed.
        await runtime.wake(den.entry_id)
    assert [url for url, _ in posts(aioclient_mock)] == [app(OTHER)]


async def test_a_fire_tv_at_the_old_address_of_a_roku_can_be_added(hass, aioclient_mock, heard):
    describe(aioclient_mock)
    roku = entry_of(hass, "Roku", tv_host=HOST, tv_app="885344")
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"tv": SERIAL})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "user") and roku.unique_id is None


async def test_a_failing_search_still_shows_the_form(hass, answered, caplog):
    answered.side_effect = OSError(24, "Too many open files")
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "user") and "search for Fire TVs failed" in caplog.text


async def test_the_search_goes_on_without_a_socket(hass):
    addresses = AsyncMock(return_value=[ipaddress.ip_address("192.168.1.2")])
    with patch("custom_components.foyer.api.socket.socket", side_effect=OSError(24, "Too many open files")), \
            patch("homeassistant.components.network.async_get_enabled_source_ips", addresses):
        assert await SEARCH(hass) == {}


async def test_a_search_that_ended_at_the_wrong_tv_asks_again(hass, tv, aioclient_mock, heard):
    """The real search ends as soon as the saved address answers, so it has not heard the others."""
    aioclient_mock.clear_requests()
    describe(aioclient_mock, xml=XML_B)
    describe(aioclient_mock, OTHER)
    heard.side_effect = lambda _hass, host=None, *_: {host: everyone()[host]} if host in everyone() else everyone()
    await tv.runtime.wake(tv.entry.entry_id)
    assert [url for url, _ in posts(aioclient_mock)] == [app(OTHER)] and tv.entry.data["tv_host"] == OTHER


async def test_a_tv_revoked_during_the_search_is_not_opened(hass, tv, aioclient_mock, heard):
    def revoke(*_):
        hass.config_entries.async_update_entry(tv.entry, data={**tv.entry.data, "token_hash": ""})
        return {HOST: f"http://{HOST}:60000/dd.xml"}
    heard.side_effect = revoke
    await tv.runtime.wake(tv.entry.entry_id)
    assert posts(aioclient_mock) == []


async def test_a_tv_cannot_send_home_assistant_elsewhere(hass):
    """A redirect is an answer like any other: it is not followed."""
    asked = []

    class Session:
        def request(self, method, url, **how):
            asked.append((method, url, how["allow_redirects"]))
            reply = MagicMock(status=302, headers={"Location": "http://192.168.1.99/"})
            reply.content.iter_chunked = lambda _size: Empty()
            return AsyncMock(__aenter__=AsyncMock(return_value=reply), __aexit__=AsyncMock(return_value=False))

    class Empty:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration
    with patch("homeassistant.helpers.aiohttp_client.async_get_clientsession", lambda _hass: Session()):
        status, _, _ = await lan_request(hass, "GET", app())
    assert status == 302 and asked == [("GET", app(), False)]


async def test_pairing_opens_only_the_tv_that_was_chosen(hass, aioclient_mock, heard):
    """Between the choice and the last click another Fire TV got the address, and the chosen one is off."""
    hass.config.internal_url = "http://192.168.1.2:8123"
    describe(aioclient_mock)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"tv": SERIAL})
    aioclient_mock.clear_requests()
    describe(aioclient_mock, xml=XML_B)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    assert result["errors"] == {"base": "launch_failed_fire_tv"} and posts(aioclient_mock) == []


async def test_two_fire_tvs_of_one_name_are_told_apart(hass, aioclient_mock, heard):
    describe(aioclient_mock)
    describe(aioclient_mock, OTHER, xml=XML_B)
    heard.side_effect = everyone
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    labels = [option["label"] for option in result["data_schema"].schema["tv"].config["options"]]
    assert labels == [f"Den Fire TV ({HOST})", f"Den Fire TV ({OTHER})", "other"]


async def test_a_fire_tv_paired_with_a_code_shows_as_one_after_its_first_poll(hass, hass_client_no_auth):
    entry = entry_of(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device, = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert device.model == "Roku app"
    client = await hass_client_no_auth()
    headers = {"Authorization": "Bearer " + TOKEN, "X-Foyer-App": "com.kilotonlabs.Foyer", "X-Foyer-Platform": "firetv"}
    assert (await client.get("/api/foyer/status", headers=headers)).status == 200
    await hass.async_block_till_done()
    assert dr.async_get(hass).async_get(device.id).model == "Fire TV app"
    assert entry.data["tv_app"] == "com.kilotonlabs.Foyer"  # A cast opens the closed app by this name.
    strange = {**headers, "X-Foyer-App": "com.example.Other"}
    assert (await client.get("/api/foyer/status", headers=strange)).status == 200
    await hass.async_block_till_done()
    assert entry.data["tv_app"] == "com.kilotonlabs.Foyer"


async def test_a_fire_tv_is_never_asked_to_resume_the_roku_way(hass, tv, aioclient_mock):
    hass.config_entries.async_update_entry(tv.entry, data={**tv.entry.data, "resume_key": "a" * 64, "tv_server": "http://192.168.1.2:8123"})
    tv.link.app_id = "com.kilotonlabs.Foyer"
    await tv.runtime.resume_tick()
    assert not [call for call in aioclient_mock.mock_calls if ":8060" in str(call[1])]


async def test_an_address_that_is_none_is_turned_away(hass, aioclient_mock):
    bad = SsdpServiceInfo(ssdp_usn="x", ssdp_st=DIAL_ST, ssdp_location="http://[", upnp={})
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=bad)
    assert result["reason"] == "cannot_connect" and aioclient_mock.call_count == 0


@pytest.mark.parametrize("xml", [XML, XML.replace("Den Fire TV", "Attic Fire TV")])
async def test_one_id_at_two_addresses_shows_both_and_opens_the_chosen_one(hass, aioclient_mock, heard, xml):
    hass.config.internal_url = "http://192.168.1.2:8123"
    describe(aioclient_mock)
    describe(aioclient_mock, OTHER, xml=xml)
    heard.side_effect = everyone
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    options = result["data_schema"].schema["tv"].config["options"]
    assert options[0]["label"] == f"Den Fire TV ({HOST})" and options[1]["label"].endswith(f"Fire TV ({OTHER})") and len(options) == 3
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"tv": options[0]["value"]})
    await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    assert [url for url, _ in posts(aioclient_mock)] == [app()]


async def test_a_replaced_roku_cannot_take_the_entry_back_from_a_fire_tv(hass, hass_client_no_auth):
    key = "0123456789abcdef" * 4
    entry = entry_of(hass, tv_host=HOST, tv_app="885344", resume_key=key, tv_server="http://192.168.1.2:8123")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()

    async def resume():
        nonce = (await (await client.get("/api/foyer/resume")).json())["nonce"]
        server = f"http://{client.server.host}:{client.server.port}"
        return (await client.post("/api/foyer/resume", json={"server": server, "ha_nonce": nonce, "tv_nonce": "ab" * 16,
                                                             "proof": resume_proof(key, server, nonce, "ab" * 16)})).status

    assert await resume() == 200  # The Roku itself, before: its key works.
    code, pairing = new_pairing()
    hass.config_entries.async_update_entry(entry, data={**entry.data, **activate_pairing(pairing)})
    token = (await (await client.post("/api/foyer/pair", json={"code": code})).json())["token"]
    fire = {"Authorization": "Bearer " + token, "X-Foyer-App": "com.kilotonlabs.Foyer", "X-Foyer-Platform": "firetv"}
    assert (await client.get("/api/foyer/status", headers=fire)).status == 200
    assert "resume_key" not in entry.data and "tv_server" not in entry.data
    assert await resume() == 401
    assert (await client.get("/api/foyer/status", headers=fire)).status == 200


def test_no_address_that_leads_back_to_home_assistant():
    for value in ("0.0.0.0", "::", "127.0.0.1", "::1", "::ffff:127.0.0.1", "::ffff:8.8.8.8"):
        assert lan_host(value, loopback=False) is None, value
    assert (lan_host(HOST, loopback=False), lan_host("::ffff:192.168.1.60"), lan_host("127.0.0.1")) == (HOST, "[::ffff:192.168.1.60]", "127.0.0.1")
