"""An entry that is paired again with another TV: a cast opens that TV, wherever the router puts it, and never the old one."""
import re
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from test_fire_tv import HOST, OTHER, SERIAL, SETTINGS, TOKEN, XML, XML_B, describe, heard, posts  # noqa: F401
from test_flow import APPS_XML, INFO, ssdp_info

from custom_components.foyer.core import TvLink, activate_pairing, digest, new_pairing

NEW = "192.168.1.62"
ROKU_SERIAL = "YN00AB123456"
FIRE_TV = {"tv_app": "com.kilotonlabs.Foyer", "tv_platform": "firetv"}


def entry_of(hass, source, uid, **data):
    entry = MockConfigEntry(domain="foyer", version=2, source=source, title="Den", unique_id=uid, data={
        "settings": SETTINGS, "token_hash": digest(TOKEN), "pair_hash": "", "pair_expires": 0, "tv_host": HOST, **data})
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def lan(aioclient_mock, heard):  # noqa: F811
    """The Fire TVs at home, {address: description}. Calling it again gives them new addresses, as a router does."""
    class Lan:
        tvs = {}

        def __call__(self, tvs):
            aioclient_mock.clear_requests()
            self.tvs = tvs
            for host, xml in tvs.items():
                describe(aioclient_mock, host, xml=xml)

        def search(self, _hass, host=None, *_):
            every = {tv: f"http://{tv}:60000/dd.xml" for tv in self.tvs}
            return {host: every[host]} if host in every else every

        @property
        def opened(self):
            return [url.split("/")[2].split(":")[0] for url, _ in posts(aioclient_mock)]
    network = Lan()
    heard.side_effect = network.search
    return network


async def set_up(hass, entry):
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def pair_again_and_poll(hass, client, entry, host):
    """Configure > Pair, the code typed on the Fire TV at this address, and that TV's first status request."""
    code, pairing = new_pairing()
    hass.config_entries.async_update_entry(entry, data={**entry.data, **activate_pairing(pairing)})
    token = (await (await client.post("/api/foyer/pair", json={"code": code})).json())["token"]
    report = TvLink.report
    with patch.object(TvLink, "report", lambda self, query, _remote, *args, **more: report(self, query, host, *args, **more)):
        answer = await client.get("/api/foyer/status", headers={
            "Authorization": "Bearer " + token, "X-Foyer-App": "com.kilotonlabs.Foyer", "X-Foyer-Platform": "firetv"})
        assert answer.status == 200
        await hass.async_block_till_done()


async def close_and_cast(hass, entry):
    runtime = hass.data["foyer"]
    runtime.link(entry.entry_id).last_seen = None
    await runtime.wake(entry.entry_id)


@pytest.mark.learn_tv
async def test_a_discovered_fire_tv_entry_paired_again_opens_the_new_tv(hass, hass_client_no_auth, lan):
    lan({HOST: XML, OTHER: XML_B})
    entry = entry_of(hass, "ssdp", SERIAL, **FIRE_TV)
    await set_up(hass, entry)
    await pair_again_and_poll(hass, await hass_client_no_auth(), entry, OTHER)
    await close_and_cast(hass, entry)
    assert lan.opened == [OTHER] and entry.data["tv_host"] == OTHER


@pytest.mark.learn_tv
async def test_a_discovered_roku_entry_paired_again_with_a_fire_tv_follows_it(hass, hass_client_no_auth, lan):
    lan({OTHER: XML_B})
    entry = entry_of(hass, "ssdp", ROKU_SERIAL, tv_app="885344")
    await set_up(hass, entry)
    await pair_again_and_poll(hass, await hass_client_no_auth(), entry, OTHER)
    lan({NEW: XML_B})
    await close_and_cast(hass, entry)
    assert lan.opened == [NEW]


@pytest.mark.learn_tv
async def test_the_roku_that_was_replaced_does_not_take_the_entry_back(hass, hass_client_no_auth, lan, aioclient_mock):
    lan({OTHER: XML_B})
    info = ssdp_info()
    roku = urlsplit(info.ssdp_location).hostname
    serial = re.search(r"<serial-number>(.*?)<", INFO).group(1)
    entry = entry_of(hass, "ssdp", serial, tv_app="885344")
    await set_up(hass, entry)
    await pair_again_and_poll(hass, await hass_client_no_auth(), entry, OTHER)
    aioclient_mock.get(f"http://{roku}:8060/query/device-info", text=INFO)
    aioclient_mock.get(f"http://{roku}:8060/query/apps", text=APPS_XML)
    await hass.config_entries.flow.async_init("foyer", context={"source": "ssdp"}, data=info)
    await hass.async_block_till_done()
    await close_and_cast(hass, entry)
    assert lan.opened == [OTHER]


async def test_a_pairing_during_the_search_keeps_its_own_address(hass, lan, heard):  # noqa: F811
    """The search for the old TV, which has moved, is under way when the entry is paired with another one."""
    lan({NEW: XML, OTHER: XML_B})
    entry = entry_of(hass, "user", SERIAL, uid_checked=True, **FIRE_TV)
    await set_up(hass, entry)

    def paired_meanwhile(_hass, host=None, *_):
        data = {key: value for key, value in entry.data.items() if key != "uid_checked"}
        hass.config_entries.async_update_entry(entry, data={
            **data, "uid_provisional": True, "token_hash": digest("n" * 43), "tv_host": OTHER})
        hass.data["foyer"].link(entry.entry_id).remote = OTHER
        return lan.search(_hass, host)
    heard.side_effect = paired_meanwhile
    await close_and_cast(hass, entry)
    assert NEW not in lan.opened and entry.data["tv_host"] == OTHER
