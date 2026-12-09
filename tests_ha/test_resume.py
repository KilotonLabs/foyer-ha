"""Power-loss resume through a real Home Assistant runtime: register, challenge, proof, the watcher and discovery."""
import hashlib
import hmac
import re
import time

import pytest
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.foyer.core import digest

CODE = "00123456"
KEY = "ab" * 32
TV_NONCE = "fedcba9876543210fedcba9876543210"
SETTINGS = {"title": "Den", "entities": [], "scenes": [], "attention_when_on": []}
ACTIVE = '<active-app><app id="dev" type="appl" version="1.0">Foyer</app></active-app>'
OTHER = '<active-app><app id="12" type="appl" version="5">Netflix</app></active-app>'
ECP = "http://127.0.0.1:8060"
INPUT = re.compile(r"^http://127\.0\.0\.1:8060/input\?")


def mac(message):
    return hmac.new(KEY.encode("ascii"), message.encode("utf-8"), hashlib.sha256).hexdigest()


@pytest.fixture
async def setup(hass):
    entry = MockConfigEntry(domain="foyer", title="Den", version=2, unique_id="X00400ABCDEF", data={
        "settings": SETTINGS, "token_hash": "", "pair_hash": digest(CODE), "pair_expires": time.time() + 600})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def tv(hass, hass_client_no_auth, setup):
    client = await hass_client_no_auth()
    response = await client.post("/api/foyer/pair", json={"code": CODE})
    assert response.status == 200
    headers = {"Authorization": "Bearer " + (await response.json())["token"], "X-Foyer-App": "dev"}
    assert (await client.get("/api/foyer/status", headers=headers, params={"player": "idle"})).status == 200
    origin = str(client.make_url("/")).rstrip("/")
    response = await client.post("/api/foyer/register", headers=headers, json={"resume_key": KEY, "server": origin})
    assert (response.status, await response.json()) == (200, {"protocol": 2})
    return client, headers, origin


async def resume(client, origin, **overrides):
    response = await client.get("/api/foyer/resume")
    assert response.status == 200
    ha_nonce = (await response.json())["nonce"]
    body = {"server": origin, "ha_nonce": ha_nonce, "tv_nonce": TV_NONCE,
            "proof": mac(f"tv|{origin}|{ha_nonce}|{TV_NONCE}"), **overrides}
    return ha_nonce, await client.post("/api/foyer/resume", json=body)


async def test_register_is_stored_and_a_valid_proof_replaces_the_token(hass, setup, tv):
    client, headers, origin = tv
    assert (setup.data["resume_key"], setup.data["tv_server"]) == (KEY, origin)
    ha_nonce, response = await resume(client, origin)
    assert response.status == 200
    data = await response.json()
    assert data["proof"] == mac(f"ha|{origin}|{TV_NONCE}|{ha_nonce}|{data['token']}")
    assert setup.data["token_hash"] == digest(data["token"]) and data["token"] not in str(setup.data)
    assert (await client.get("/api/foyer/status", headers=headers)).status == 401
    assert (await client.get("/api/foyer/status", headers={"Authorization": "Bearer " + data["token"]})).status == 200
    again = await client.post("/api/foyer/resume", json={"server": origin, "ha_nonce": ha_nonce, "tv_nonce": TV_NONCE, "proof": "0" * 64})
    assert again.status == 401


async def test_a_wrong_proof_or_a_relayed_host_changes_nothing(hass, setup, tv):
    client, headers, origin = tv
    before = dict(setup.data)
    _, response = await resume(client, origin, proof="1" * 64)
    assert response.status == 401
    _, response = await resume(client, "http://192.168.1.2:8123", proof=mac(f"tv|http://192.168.1.2:8123|{'0' * 32}|{TV_NONCE}"))
    assert response.status == 401
    assert dict(setup.data) == before
    assert (await client.get("/api/foyer/status", headers=headers)).status == 200


async def test_watcher_nudges_a_silent_tv_that_shows_foyer(hass, setup, tv, aioclient_mock):
    client, headers, origin = tv
    runtime = hass.data["foyer"]
    link = runtime.link(setup.entry_id)
    assert (link.remote, link.app_id) == ("127.0.0.1", "dev")
    aioclient_mock.get(f"{ECP}/query/active-app", text=ACTIVE)
    aioclient_mock.post(INPUT, status=200)
    await runtime.resume_tick()  # Still polling: nothing is sent.
    assert aioclient_mock.mock_calls == []
    link.last_seen -= 30
    await runtime.resume_tick()
    pushes = [call for call in aioclient_mock.mock_calls if call[0] == "post"]
    assert len(pushes) == 1
    url = pushes[0][1]
    assert url.path == "/input"
    assert dict(url.query) | {"nonce": "x"} == {"contentId": "resume", "mediaType": "special", "server": origin, "nonce": "x"}
    assert re.fullmatch(r"[0-9a-f]{16}", url.query["nonce"])
    assert f"server={origin.replace(':', '%3A').replace('/', '%2F')}" in url.raw_query_string  # Sent encoded, as the TV needs it.
    await runtime.resume_tick()
    assert len([call for call in aioclient_mock.mock_calls if call[0] == "post"]) == 1  # Not again within a minute.


async def test_watcher_leaves_a_tv_alone_when_another_app_is_in_front(hass, setup, tv, aioclient_mock):
    runtime = hass.data["foyer"]
    runtime.link(setup.entry_id).last_seen -= 30
    aioclient_mock.get(f"{ECP}/query/active-app", text=OTHER)
    aioclient_mock.post(INPUT, status=200)
    await runtime.resume_tick()
    assert [call for call in aioclient_mock.mock_calls if call[0] == "post"] == []


async def test_watcher_uses_the_local_url_when_the_tv_saved_no_server(hass, setup, tv, aioclient_mock):
    hass.config.internal_url = "http://192.168.1.2:8123"
    hass.config_entries.async_update_entry(setup, data={k: v for k, v in setup.data.items() if k != "tv_server"})
    runtime = hass.data["foyer"]
    runtime.link(setup.entry_id).last_seen -= 30
    aioclient_mock.get(f"{ECP}/query/active-app", text=ACTIVE)
    aioclient_mock.post(INPUT, status=200)
    await runtime.resume_tick()
    url = [call for call in aioclient_mock.mock_calls if call[0] == "post"][0][1]
    assert url.query["server"] == "http://192.168.1.2:8123"


async def test_an_entry_without_a_resume_key_is_never_nudged(hass, setup, hass_client_no_auth, aioclient_mock):
    client = await hass_client_no_auth()
    token = (await (await client.post("/api/foyer/pair", json={"code": CODE})).json())["token"]
    headers = {"Authorization": "Bearer " + token, "X-Foyer-App": "dev"}
    assert (await client.get("/api/foyer/status", headers=headers)).status == 200
    runtime = hass.data["foyer"]
    runtime.link(setup.entry_id).last_seen -= 30
    aioclient_mock.get(f"{ECP}/query/active-app", text=ACTIVE)
    aioclient_mock.post(INPUT, status=200)
    await runtime.resume_tick()
    assert aioclient_mock.mock_calls == []
    assert (await client.get("/api/foyer/status", headers=headers)).status == 200  # A TV from before this version keeps working.


async def test_revoking_forgets_the_resume_key(hass, setup, tv):
    client, headers, origin = tv
    flow = await hass.config_entries.options.async_init(setup.entry_id)
    flow = await hass.config_entries.options.async_configure(flow["flow_id"], {"next_step_id": "revoke"})
    await hass.config_entries.options.async_configure(flow["flow_id"], {})
    await hass.async_block_till_done()
    assert not {"resume_key", "tv_server", "tv_host", "tv_app"} & set(setup.data)
    _, response = await resume(client, origin)
    assert response.status == 401


DEVICE_INFO = ("<device-info><serial-number>X00400ABCDEF</serial-number><friendly-model-name>Roku Ultra</friendly-model-name>"
               "<user-device-name>Den TV</user-device-name></device-info>")
APPS = '<apps><app id="dev" type="appl" version="1.0">Foyer</app></apps>'
NEW_TV = "http://192.168.1.50:8060"
DISCOVERY = SsdpServiceInfo(ssdp_usn="uuid:roku:ecp:X00400ABCDEF", ssdp_st="roku:ecp", upnp={}, ssdp_location=f"{NEW_TV}/")


@pytest.mark.parametrize("paired, expected", [(True, "192.168.1.50"), (False, None)])
async def test_discovery_refreshes_the_address_of_a_paired_tv(hass, aioclient_mock, paired, expected):
    aioclient_mock.get(f"{NEW_TV}/query/device-info", text=DEVICE_INFO)
    aioclient_mock.get(f"{NEW_TV}/query/apps", text=APPS)
    data = {"settings": SETTINGS, "token_hash": digest("t") if paired else "", "pair_hash": "", "pair_expires": 0}
    if paired:
        data |= {"tv_host": "192.168.1.40", "tv_app": "dev"}
    entry = MockConfigEntry(domain="foyer", title="Den TV", version=2, unique_id="X00400ABCDEF", data=data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init("foyer", context={"source": config_entries.SOURCE_SSDP}, data=DISCOVERY)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    await hass.async_block_till_done()
    assert entry.data.get("tv_host") == expected
    if paired:
        assert entry.data["token_hash"] == digest("t") and entry.data["tv_app"] == "dev"
