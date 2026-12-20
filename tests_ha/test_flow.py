"""Config and options flows through Home Assistant's real flow manager."""
import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

BASE = {"title": "Den", "entities": ["light.lamp"], "scenes": [], "attention_when_on": []}


async def test_create_entry_then_pair_code(hass, hass_client_no_auth):
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**BASE, "renderer_url": "ftp://x"})
    assert result["errors"] == {"base": "invalid_renderer"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**BASE, "renderer_url": "http://192.168.1.20:8099/"})
    assert result["errors"] == {"base": "invalid_renderer"}  # A renderer needs its secret.
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**BASE, "renderer_url": "http://192.168.1.20:8099/",
                                                                                  "renderer_secret": "renderer-secret-0123"})
    assert result["step_id"] == "pair"
    code = result["description_placeholders"]["code"]
    assert len(code) == 8 and code.isdigit()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["settings"]["renderer_url"] == "http://192.168.1.20:8099"
    assert code not in str(result["data"])
    await hass.async_block_till_done()
    assert hass.states.get("media_player.den") is not None
    assert result["result"].version == 2
    # Manual pairing: the code shown in HA, typed on the TV.
    client = await hass_client_no_auth()
    response = await client.post("/api/foyer/pair", json={"code": code})
    assert response.status == 200
    token = (await response.json())["token"]
    status = await client.get("/api/foyer/status", headers={"Authorization": "Bearer " + token})
    assert [device["id"] for device in (await status.json())["home"]["devices"]] == ["light.lamp"]


async def test_renderer_can_be_cleared_and_its_secret_is_never_sent_back(hass):
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {
        **BASE, "renderer_url": "http://192.168.1.20:8099", "renderer_secret": "renderer-secret-0123"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    entry = result["result"]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "settings"})
    assert "renderer-secret-0123" not in str(result["data_schema"].schema)
    for key in result["data_schema"].schema:
        if callable(getattr(key, "default", None)):
            assert key.default() != "renderer-secret-0123"
    # Blank secret, same renderer: the saved secret stays.
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**BASE, "renderer_url": "http://192.168.1.20:8099"})
    assert entry.options["renderer_secret"] == "renderer-secret-0123"
    # The frontend leaves emptied text fields out of the submission: the renderer is removed.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "settings"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], BASE)
    assert (entry.options["renderer_url"], entry.options["renderer_secret"]) == ("", "")


async def test_options_menu_settings_and_revoke(hass):
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    entry = result["result"]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "settings"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {**BASE, "entities": ["sensor.t"]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["entities"] == ["sensor.t"]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"next_step_id": "revoke"})
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert entry.data["token_hash"] == "" and entry.data["pair_hash"] == ""


ADDON_SECRET = "addon-secret-0123456789abcdef"


def addon(**config):
    return HassioServiceInfo(config={"host": "a0d7b954-foyer-renderer", "port": 8099, "secret": ADDON_SECRET, **config},
                             name="Foyer Renderer", slug="a0d7b954_foyer_renderer", uuid="0123456789abcdef0123456789abcdef")


async def paired_tv(hass, title, **settings):
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {**BASE, "title": title, **settings})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    return result["result"]


async def test_renderer_addon_discovery_links_every_tv_once(hass):
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "hassio"}, data=addon())
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "no_tvs")
    den = await paired_tv(hass, "Den")
    loft = await paired_tv(hass, "Loft", renderer_url="http://192.168.1.20:8099", renderer_secret="renderer-secret-0123")
    for bad in ({"secret": "short"}, {"host": "evil/path"}, {"port": "8099"}, {"port": 0}, {"host": None}):
        result = await hass.config_entries.flow.async_init("foyer", context={"source": "hassio"}, data=addon(**bad))
        assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "invalid_discovery"), bad
    assert den.options == {} and loft.data["settings"]["renderer_url"] == "http://192.168.1.20:8099"
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "hassio"}, data=addon())
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "hassio_confirm")
    assert result["description_placeholders"] == {"addon": "Foyer Renderer", "count": "2"}
    assert ADDON_SECRET not in str(result)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "renderer_linked")
    for entry, title in ((den, "Den"), (loft, "Loft")):
        assert entry.options["renderer_url"] == "http://a0d7b954-foyer-renderer:8099"
        assert entry.options["renderer_secret"] == ADDON_SECRET
        assert entry.options["title"] == title and entry.options["entities"] == ["light.lamp"]
    assert len(hass.config_entries.async_entries("foyer")) == 2  # Discovery never adds an entry of its own.
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "hassio"}, data=addon())
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "renderer_already_linked")


# Issue 3: a TV paired by hand had no unique ID, so SSDP discovery offered it again.
SERIAL = "YN00AB123456"
INFO = f"<device-info><serial-number>{SERIAL}</serial-number><user-device-name>Den TV</user-device-name></device-info>"
APPS_XML = '<apps><app id="885344" type="appl" version="1.0.4">Foyer</app></apps>'


def ssdp_info(host="192.168.1.50"):
    from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
    return SsdpServiceInfo(ssdp_usn=f"uuid:roku:ecp:{SERIAL}", ssdp_st="roku:ecp", ssdp_location=f"http://{host}:8060/", upnp={})


@pytest.mark.learn_tv
async def test_tv_paired_by_hand_gets_its_serial_and_ends_the_discovery(hass, hass_client_no_auth, aioclient_mock):
    aioclient_mock.clear_requests()
    aioclient_mock.get("http://192.168.1.50:8060/query/device-info", text=INFO)
    aioclient_mock.get("http://192.168.1.50:8060/query/apps", text=APPS_XML)
    aioclient_mock.get("http://127.0.0.1:8060/query/device-info", text=INFO)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], BASE)
    code = result["description_placeholders"]["code"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    entry = result["result"]
    assert entry.unique_id is None  # The TV has not paired yet, so its serial is not known.
    # The discovery card the reporter saw, waiting while the TV pairs by hand.
    card = await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=ssdp_info())
    assert (card["type"], card["step_id"]) == (FlowResultType.FORM, "discovery_confirm")
    client = await hass_client_no_auth()
    token = (await (await client.post("/api/foyer/pair", json={"code": code})).json())["token"]
    status = await client.get("/api/foyer/status", headers={"Authorization": "Bearer " + token})
    assert status.status == 200
    await hass.async_block_till_done()
    assert entry.unique_id == SERIAL and entry.data["uid_checked"] is True
    assert hass.config_entries.flow.async_progress_by_handler("foyer") == []  # The waiting card is dismissed.
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=ssdp_info())
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert len(hass.config_entries.async_entries("foyer")) == 1
    # Polls after that read the serial no more.
    calls = aioclient_mock.call_count
    await client.get("/api/foyer/status", headers={"Authorization": "Bearer " + token})
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == calls


def paired_by_hand(**data):
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    return MockConfigEntry(domain="foyer", title="Home", version=2, source="user", data={
        "settings": BASE, "token_hash": "a" * 64, "pair_hash": "", "pair_expires": 0, **data})


@pytest.mark.learn_tv
async def test_entry_paired_by_hand_before_the_fix_gets_its_serial_on_load(hass, aioclient_mock):
    aioclient_mock.get("http://192.168.1.50:8060/query/device-info", text=INFO)
    entry = paired_by_hand(tv_host="192.168.1.50", tv_app="885344")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.unique_id == SERIAL and entry.data["uid_provisional"] and "uid_checked" not in entry.data  # A poll confirms it.
    # Another entry already holding a serial is never given to a second one.
    other = paired_by_hand(tv_host="192.168.1.51", tv_app="885344")
    aioclient_mock.get("http://192.168.1.51:8060/query/device-info", text=INFO)
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await hass.async_block_till_done()
    assert other.unique_id is None


@pytest.mark.learn_tv
async def test_discovery_at_the_address_of_a_tv_paired_by_hand_aborts(hass, aioclient_mock):
    aioclient_mock.get("http://192.168.1.50:8060/query/device-info", text=INFO)
    aioclient_mock.get("http://192.168.1.50:8060/query/apps", text=APPS_XML)
    entry = paired_by_hand(tv_host="192.168.1.50", tv_app="885344")
    entry.add_to_hass(hass)  # Not loaded: only the discovery step can link it.
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=ssdp_info())
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
    assert entry.unique_id == SERIAL
    # A revoked TV (no token) is a new TV to discovery.
    revoked = paired_by_hand(tv_host="192.168.1.52", token_hash="")
    revoked.add_to_hass(hass)
    aioclient_mock.get("http://192.168.1.52:8060/query/device-info", text=INFO.replace(SERIAL, "YN00AB999999"))
    aioclient_mock.get("http://192.168.1.52:8060/query/apps", text=APPS_XML)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=ssdp_info("192.168.1.52"))
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "discovery_confirm")
    assert revoked.unique_id is None


@pytest.mark.learn_tv
async def test_discovery_of_another_roku_leaves_a_tv_paired_by_hand_alone(hass, aioclient_mock):
    aioclient_mock.get("http://192.168.1.53:8060/query/device-info", text=INFO.replace(SERIAL, "YN00AB777777"))
    aioclient_mock.get("http://192.168.1.53:8060/query/apps", text=APPS_XML)
    entry = paired_by_hand(tv_host="192.168.1.50", tv_app="885344")
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=ssdp_info("192.168.1.53"))
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "discovery_confirm")
    assert entry.unique_id is None


@pytest.mark.learn_tv
async def test_a_poll_corrects_a_serial_read_at_a_saved_address(hass, hass_client_no_auth, aioclient_mock):
    from custom_components.foyer.core import digest
    # The saved address of entry A now answers as the TV that entry B is paired with.
    aioclient_mock.get("http://192.168.1.50:8060/query/device-info", text=INFO)
    aioclient_mock.get("http://127.0.0.1:8060/query/device-info", text=INFO)
    first = paired_by_hand(tv_host="192.168.1.50", tv_app="885344")
    first.add_to_hass(hass)
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    assert first.unique_id == SERIAL and first.data["uid_provisional"] and "uid_checked" not in first.data
    # Discovery does not move an unconfirmed serial's entry to the address it was seen at.
    aioclient_mock.get("http://192.168.1.55:8060/query/device-info", text=INFO)
    aioclient_mock.get("http://192.168.1.55:8060/query/apps", text=APPS_XML)
    result = await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=ssdp_info("192.168.1.55"))
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")
    await hass.async_block_till_done()
    assert first.data["tv_host"] == "192.168.1.50"
    second = paired_by_hand(token_hash=digest("second-token"))
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()
    status = await client.get("/api/foyer/status", headers={"Authorization": "Bearer second-token"})
    assert status.status == 200
    await hass.async_block_till_done()
    # The polling TV is B's own: B takes the serial, and A reads its own again at its next poll.
    assert (second.unique_id, second.data.get("uid_checked"), first.unique_id) == (SERIAL, True, None)
    assert "uid_provisional" not in second.data and "uid_provisional" not in first.data
    # A read at a saved address that ends after a poll's read never overwrites it.
    aioclient_mock.get("http://192.168.1.54:8060/query/device-info", text=INFO.replace(SERIAL, "YN00AB555555"))
    await hass.data["foyer"]._learn_tv(second.entry_id, "192.168.1.54", False)
    assert second.unique_id == SERIAL
    # A confirmed serial is not taken by another entry's poll.
    await hass.data["foyer"]._learn_tv(first.entry_id, "127.0.0.1", True)
    assert (first.unique_id, second.unique_id) == (None, SERIAL)


@pytest.mark.learn_tv
async def test_pairing_again_reads_the_serial_again(hass, hass_client_no_auth, aioclient_mock):
    import time
    from custom_components.foyer.core import digest
    aioclient_mock.get("http://127.0.0.1:8060/query/device-info", text=INFO.replace(SERIAL, "YN00AB666666"))
    entry = paired_by_hand(tv_host="192.168.1.50", tv_app="885344", uid_checked=True, pair_hash=digest("12345678"),
                           pair_expires=time.time() + 300)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, unique_id=SERIAL)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_client_no_auth()
    token = (await (await client.post("/api/foyer/pair", json={"code": "12345678"})).json())["token"]
    assert entry.data["uid_provisional"] and "uid_checked" not in entry.data
    status = await client.get("/api/foyer/status", headers={"Authorization": "Bearer " + token})
    assert status.status == 200
    await hass.async_block_till_done()
    assert (entry.unique_id, entry.data["uid_checked"]) == ("YN00AB666666", True)
