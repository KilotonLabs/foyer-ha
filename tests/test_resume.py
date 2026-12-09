"""Power-loss resume: register, challenge, proof, token replacement and the watcher that nudges a silent TV."""
import hashlib
import hmac
import re
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from support import load_modules, fake_hass, state

core, api = load_modules()
KEY = "ab" * 32
OTHER_KEY = "cd" * 32
TV_NONCE = "0123456789abcdef0123456789abcdef"
EMPTY_REGISTRY = {"areas": {}, "entities": {}}
ACTIVE = '<active-app><app id="{}" type="appl" version="1.0">{}</app></active-app>'


def mac(key, message):
    return hmac.new(key.encode("ascii"), message.encode("utf-8"), hashlib.sha256).hexdigest()


class ResumeBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = fake_hass({"light.lounge": state("on")})
        self.updates = []
        original = self.hass.config_entries.async_update_entry
        def record(entry, **changes):
            self.updates.append(changes)
            original(entry, **changes)
        self.hass.config_entries.async_update_entry = record
        self.runtime = api.Runtime(self.hass)
        self.runtime.registry_view = lambda: EMPTY_REGISTRY
        self.entry = SimpleNamespace(entry_id="room", options={}, data={
            "settings": {"title": "Home", "entities": ["light.lounge"]}, "token_hash": core.digest("old-token"),
            "pair_hash": "", "pair_expires": 0})
        self.runtime.entries["room"] = self.entry
        view = api.FoyerView(self.runtime)
        async def get(request):
            return await view.get(request, request.match_info["operation"])
        async def post(request):
            return await view.post(request, request.match_info["operation"])
        app = web.Application()
        app.router.add_get(view.url, get)
        app.router.add_post(view.url, post)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.origin = f"http://127.0.0.1:{self.client.server.port}"
        self.old = {"Authorization": "Bearer old-token"}

    async def asyncTearDown(self):
        await self.client.close()

    async def register(self, headers=None, **overrides):
        body = {"resume_key": KEY, "server": self.origin, **overrides}
        return await self.client.post("/api/foyer/register", headers=self.old if headers is None else headers, json=body)

    async def challenge(self):
        response = await self.client.get("/api/foyer/resume")
        self.assertEqual(response.status, 200)
        return (await response.json())["nonce"]

    def proof(self, ha_nonce, server=None, key=KEY, tv_nonce=TV_NONCE):
        return mac(key, f"tv|{server or self.origin}|{ha_nonce}|{tv_nonce}")

    async def resume(self, ha_nonce, proof=None, server=None, headers=None, **overrides):
        body = {"server": server or self.origin, "ha_nonce": ha_nonce, "tv_nonce": TV_NONCE,
                "proof": proof or self.proof(ha_nonce, server), **overrides}
        return await self.client.post("/api/foyer/resume", headers=headers, json=body)

    def registered(self):
        self.entry.data = {**self.entry.data, "resume_key": KEY, "tv_server": self.origin}


class RegisterTests(ResumeBase):
    async def test_register_stores_key_and_server_and_updates_only_on_change(self):
        response = await self.register()
        self.assertEqual((response.status, await response.json()), (200, {"protocol": 2}))
        self.assertEqual((self.entry.data["resume_key"], self.entry.data["tv_server"]), (KEY, self.origin))
        self.assertEqual(self.entry.data["token_hash"], core.digest("old-token"))  # The token is untouched.
        self.assertEqual(len(self.updates), 1)
        await self.register()
        self.assertEqual(len(self.updates), 1)  # Same values: no write.
        await self.register(server="http://192.168.1.5:8123")
        self.assertEqual((len(self.updates), self.entry.data["tv_server"]), (2, "http://192.168.1.5:8123"))

    async def test_register_needs_the_tv_token(self):
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            self.assertEqual((await self.register(headers=headers)).status, 401)
        self.assertNotIn("resume_key", self.entry.data)

    async def test_register_rejects_bad_values(self):
        for overrides in ({"resume_key": "AB" * 32}, {"resume_key": "ab" * 31}, {"resume_key": "g" * 64}, {"resume_key": 5},
                          {"server": "http://192.168.1.5:8123/path"}, {"server": "http://192.168.1.5:8123/"},
                          {"server": "http://user:pw@192.168.1.5:8123"}, {"server": "http://192.168.1.5:8123?x=1"},
                          {"server": "ftp://192.168.1.5"}, {"server": "192.168.1.5:8123"}, {"server": "http://h:99999"},
                          {"server": "http://"}, {"server": None}, {"server": ["http://a"]}):
            response = await self.register(**overrides)
            self.assertEqual(response.status, 400, overrides)
        self.assertNotIn("resume_key", self.entry.data)
        self.assertEqual(self.updates, [])

    async def test_register_refuses_a_shared_key_and_moves_a_key_from_an_older_entry(self):
        zero = hashlib.sha256(b"foyer-resume-v1|000000000000").hexdigest()
        uuid_zero = hashlib.sha256(b"foyer-resume-v1|00000000-0000-0000-0000-000000000000").hexdigest()
        for key in (zero, uuid_zero):
            response = await self.register(resume_key=key)
            self.assertEqual((response.status, await response.json()), (409, {"error": "resume_key_taken"}))
        self.assertNotIn("resume_key", self.entry.data)
        self.assertEqual(self.updates, [])
        # The same TV paired again by hand while its older entry still exists: register succeeds, the key moves.
        older = SimpleNamespace(entry_id="den", options={}, data={**self.entry.data, "token_hash": core.digest("older"),
                                                                 "resume_key": KEY, "tv_server": self.origin})
        self.runtime.entries["den"] = older
        self.assertEqual((await self.register()).status, 200)
        self.assertEqual((self.entry.data["resume_key"], self.entry.data["tv_server"]), (KEY, self.origin))
        self.assertNotIn("resume_key", older.data)
        self.assertNotIn("tv_server", older.data)
        self.assertEqual(older.data["token_hash"], core.digest("older"))  # Nothing else on the older entry changes.
        self.assertEqual((await self.register()).status, 200)  # Re-sending the key it holds is fine.

    async def test_register_refuses_a_browser_origin(self):
        response = await self.client.post("/api/foyer/register", headers={**self.old, "Origin": "https://x.example"},
                                          json={"resume_key": KEY, "server": self.origin})
        self.assertEqual(response.status, 403)


class ChallengeTests(ResumeBase):
    async def test_challenge_is_random_and_not_cached(self):
        response = await self.client.get("/api/foyer/resume")
        data = await response.json()
        self.assertEqual((response.status, data["protocol"]), (200, 2))
        self.assertRegex(data["nonce"], r"^[0-9a-f]{32}$")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotEqual(await self.challenge(), data["nonce"])

    async def test_challenge_is_rate_limited_per_address(self):
        statuses = [(await self.client.get("/api/foyer/resume")).status for _ in range(11)]
        self.assertEqual(statuses, [200] * 10 + [429])
        response = await self.resume("0" * 32)
        self.assertEqual(response.status, 429)  # Posts share the same budget.

    async def test_nonce_store_is_bounded_and_expires(self):
        nonces = core.ResumeNonces()
        first = nonces.new(now=0)
        for number in range(core.RESUME_NONCE_LIMIT):
            nonces.new(now=1 + number * 0.01)
        self.assertEqual(len(nonces.items), 64)
        self.assertFalse(nonces.take(first, now=2))  # The oldest was dropped.
        fresh = nonces.new(now=100)
        self.assertTrue(nonces.take(fresh, now=159.9))
        self.assertFalse(nonces.take(fresh, now=159.9))  # Single use.
        late = nonces.new(now=200)
        self.assertFalse(nonces.take(late, now=260))  # 60 s is the end.
        self.assertFalse(nonces.take(None))
        self.assertFalse(nonces.take(5))


class ResumeTests(ResumeBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.registered()

    async def test_good_proof_gives_a_new_token_and_the_answer_proof(self):
        ha_nonce = await self.challenge()
        response = await self.resume(ha_nonce)
        data = await response.json()
        self.assertEqual((response.status, data["protocol"]), (200, 2))
        token = data["token"]
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(data["proof"], mac(KEY, f"ha|{self.origin}|{TV_NONCE}|{ha_nonce}|{token}"))
        self.assertEqual(self.entry.data["token_hash"], core.digest(token))
        self.assertNotIn(token, str(self.entry.data))
        self.assertEqual((self.entry.data["pair_hash"], self.entry.data["pair_expires"]), ("", 0))
        self.assertEqual(self.entry.data["resume_key"], KEY)
        self.assertEqual((await self.client.get("/api/foyer/status", headers=self.old)).status, 401)  # The old token is dead.
        self.assertEqual((await self.client.get("/api/foyer/status", headers={"Authorization": "Bearer " + token})).status, 200)

    async def test_resume_clears_an_open_pairing_code_and_the_action_gate(self):
        self.entry.data = {**self.entry.data, "pair_hash": core.digest("00123456"), "pair_expires": time.time() + 60}
        self.runtime.gates["room"] = object()
        response = await self.resume(await self.challenge())
        self.assertEqual(response.status, 200)
        self.assertEqual((self.entry.data["pair_hash"], self.entry.data["pair_expires"]), ("", 0))
        self.assertNotIn("room", self.runtime.gates)

    async def test_wrong_proof_is_refused_and_burns_the_nonce(self):
        ha_nonce = await self.challenge()
        before = dict(self.entry.data)
        for bad in (self.proof(ha_nonce, key=OTHER_KEY), "0" * 64):
            response = await self.resume(ha_nonce, proof=bad)
            self.assertEqual((response.status, await response.json()), (401, {"error": "resume_failed"}))
        self.assertEqual(self.entry.data, before)
        again = await self.resume(ha_nonce)  # The right proof now: the nonce is spent.
        self.assertEqual(again.status, 401)
        self.assertEqual((await self.client.get("/api/foyer/status", headers=self.old)).status, 200)

    async def test_proof_over_other_fields_is_refused(self):
        ha_nonce = await self.challenge()
        other_tv_nonce = "f" * 32
        response = await self.resume(ha_nonce, proof=self.proof(ha_nonce), tv_nonce=other_tv_nonce)
        self.assertEqual(response.status, 401)
        ha_nonce = await self.challenge()
        response = await self.resume(ha_nonce, proof=self.proof(ha_nonce, "http://192.168.1.5:8123"))
        self.assertEqual(response.status, 401)
        self.assertEqual(self.entry.data["token_hash"], core.digest("old-token"))

    async def test_reused_unknown_and_expired_nonces_are_refused(self):
        ha_nonce = await self.challenge()
        self.assertEqual((await self.resume(ha_nonce)).status, 200)
        self.assertEqual((await self.resume(ha_nonce)).status, 401)  # Single use.
        self.assertEqual((await self.resume("1" * 32)).status, 401)  # Never issued.
        stale = await self.challenge()
        self.runtime.resume_nonces.items[stale] -= 61
        self.assertEqual((await self.resume(stale)).status, 401)
        self.assertEqual(self.runtime.resume_nonces.items, {})

    async def test_relayed_request_with_another_host_is_refused(self):
        far = "http://192.168.1.5:8123"
        ha_nonce = await self.challenge()
        response = await self.resume(ha_nonce, server=far)  # The proof is valid for `far`, the Host is this server.
        self.assertEqual(response.status, 401)
        ha_nonce = await self.challenge()
        self.assertEqual((await self.resume(ha_nonce, server=far, headers={"Host": "192.168.1.5:8124"})).status, 401)
        ha_nonce = await self.challenge()
        self.assertEqual((await self.resume(ha_nonce, server=far, headers={"Host": "192.168.1.5:8123"})).status, 200)

    async def test_host_matches_case_insensitively_and_with_default_ports(self):
        for server, host, expected in [("http://HA.local:8123", "ha.LOCAL:8123", 200), ("http://ha.local", "ha.local", 200),
                                       ("http://ha.local:80", "ha.local", 200), ("http://ha.local", "ha.local:80", 200),
                                       ("https://ha.local", "ha.local", 200), ("https://ha.local", "ha.local:443", 200),
                                       ("http://ha.local:8123", "ha.local", 401), ("https://ha.local", "ha.local:80", 401),
                                       ("http://ha.local", "other.local", 401), ("http://[fd00::5]:8123", "[fd00::5]:8123", 200)]:
            self.entry.data = {**self.entry.data, "resume_key": KEY}
            self.runtime.resume_limit = core.AddressRateLimit(10, 60, 60)
            ha_nonce = await self.challenge()
            response = await self.resume(ha_nonce, server=server, headers={"Host": host})
            self.assertEqual(response.status, expected, (server, host))

    async def test_malformed_requests_are_400_and_spend_the_nonce(self):
        ha_nonce = await self.challenge()
        response = await self.resume(ha_nonce, tv_nonce="short")
        self.assertEqual((response.status, (await response.json())["error"]), (400, "invalid_request"))
        self.assertEqual((await self.resume(ha_nonce)).status, 401)
        self.runtime.resume_limit = core.AddressRateLimit(10, 60, 60)
        for overrides in ({"proof": "xyz"}, {"proof": 5}, {"server": "http://h/x"}, {"server": 7}):
            self.runtime.resume_limit = core.AddressRateLimit(10, 60, 60)
            ha_nonce = await self.challenge()
            self.assertEqual((await self.resume(ha_nonce, **overrides)).status, 400, overrides)
        for ha_nonce in (None, 5, ["x"]):
            self.runtime.resume_limit = core.AddressRateLimit(10, 60, 60)
            body = {"server": self.origin, "ha_nonce": ha_nonce, "tv_nonce": TV_NONCE, "proof": self.proof("x")}
            self.assertEqual((await self.client.post("/api/foyer/resume", json=body)).status, 400, ha_nonce)
        self.assertEqual(self.entry.data["token_hash"], core.digest("old-token"))

    async def test_origin_header_is_refused(self):
        ha_nonce = await self.challenge()
        response = await self.resume(ha_nonce, headers={"Origin": "https://x.example"})
        self.assertEqual(response.status, 403)

    async def test_a_revoked_tv_cannot_resume(self):
        self.entry.data = {**self.entry.data, "token_hash": ""}
        self.assertEqual((await self.resume(await self.challenge())).status, 401)
        self.assertEqual(self.entry.data["token_hash"], "")

    async def test_the_matching_tv_is_the_one_that_gets_the_token(self):
        other = SimpleNamespace(entry_id="other", options={}, data={
            "settings": {}, "token_hash": core.digest("other-token"), "resume_key": OTHER_KEY, "tv_server": self.origin})
        self.runtime.entries["other"] = other
        response = await self.resume(await self.challenge())
        self.assertEqual(response.status, 200)
        self.assertEqual(other.data["token_hash"], core.digest("other-token"))
        self.assertNotEqual(self.entry.data["token_hash"], core.digest("old-token"))

    async def test_a_tv_paired_before_this_version_keeps_working_and_cannot_resume(self):
        self.entry.data = {key: value for key, value in self.entry.data.items() if key not in {"resume_key", "tv_server"}}
        self.assertEqual((await self.client.get("/api/foyer/status", headers=self.old)).status, 200)
        response = await self.resume(await self.challenge())
        self.assertEqual(response.status, 401)
        self.assertEqual((await self.client.get("/api/foyer/status", headers=self.old)).status, 200)


class WatcherTests(unittest.IsolatedAsyncioTestCase):
    SERVER = "http://192.168.1.5:8123"

    async def asyncSetUp(self):
        self.hass = fake_hass({})
        self.runtime = api.Runtime(self.hass)
        self.entry = SimpleNamespace(entry_id="room", options={}, data={
            "settings": {}, "token_hash": core.digest("t"), "resume_key": KEY, "tv_server": self.SERVER})
        self.runtime.entries["room"] = self.entry
        self.link = self.runtime.link("room")
        self.link.remote, self.link.app_id = "192.168.1.30", "dev"
        self.front = ("dev", "Foyer")
        self.calls = []
        self.query_status = 200

        async def fake_ecp(hass, host, path, method="post"):
            self.calls.append((host, path, method))
            if path == "/query/active-app":
                return self.query_status, ACTIVE.format(*self.front).encode()
            return 204, b""
        patcher = patch.object(api, "ecp", fake_ecp)
        patcher.start()
        self.addCleanup(patcher.stop)

    def pushes(self):
        return [call for call in self.calls if call[1].startswith("/input")]

    async def test_pushes_resume_when_foyer_is_in_front_and_the_tv_is_silent(self):
        await self.runtime.resume_tick()
        self.assertEqual(len(self.pushes()), 1)
        host, path, method = self.pushes()[0]
        self.assertEqual((host, method), ("192.168.1.30", "post"))
        self.assertRegex(path, r"^/input\?contentId=resume&mediaType=special&server=http%3A%2F%2F192\.168\.1\.5%3A8123&nonce=[0-9a-f]{16}$")
        self.assertEqual(self.calls[0], ("192.168.1.30", "/query/active-app", "get"))

    async def test_at_most_once_a_minute(self):
        await self.runtime.resume_tick()
        nonce = re.search(r"nonce=([0-9a-f]+)", self.pushes()[0][1]).group(1)
        await self.runtime.resume_tick()
        self.assertEqual(len(self.pushes()), 1)
        self.assertEqual(len(self.calls), 2)  # The second tick did not even ask the TV.
        self.runtime.resume_pushed["room"] -= 61
        await self.runtime.resume_tick()
        self.assertEqual(len(self.pushes()), 2)
        self.assertNotEqual(re.search(r"nonce=([0-9a-f]+)", self.pushes()[1][1]).group(1), nonce)

    async def test_never_while_the_tv_is_polling(self):
        self.link.last_seen = time.monotonic()
        await self.runtime.resume_tick()
        self.assertEqual(self.calls, [])

    async def test_never_for_an_entry_without_a_resume_key(self):
        del self.entry.data["resume_key"]
        await self.runtime.resume_tick()
        self.assertEqual(self.calls, [])
        self.entry.data["resume_key"] = "not a key"
        await self.runtime.resume_tick()
        self.assertEqual(self.calls, [])

    async def test_only_when_foyer_is_the_app_in_front(self):
        for front in (("12", "Netflix"), ("562859", "Roku Dynamic Menu")):
            self.front = front
            await self.runtime.resume_tick()
        self.assertEqual(self.pushes(), [])
        self.query_status = None
        await self.runtime.resume_tick()
        self.assertEqual(self.pushes(), [])

    async def test_needs_a_paired_tv_with_a_lan_address_and_app_id(self):
        self.link.remote = "8.8.8.8"
        await self.runtime.resume_tick()
        self.link.remote, self.link.app_id = "192.168.1.30", None
        await self.runtime.resume_tick()
        self.link.app_id = "dev"
        self.entry.data["token_hash"] = ""
        await self.runtime.resume_tick()
        self.assertEqual(self.calls, [])

    async def test_a_tv_that_starts_polling_during_the_check_is_left_alone(self):
        async def polls_meanwhile(hass, host, path, method="post"):
            self.calls.append((host, path, method))
            self.link.last_seen = time.monotonic()
            return 200, ACTIVE.format(*self.front).encode()
        with patch.object(api, "ecp", polls_meanwhile):
            await self.runtime.resume_tick()
        self.assertEqual(self.pushes(), [])

    async def test_the_saved_server_is_used_else_the_local_url(self):
        del self.entry.data["tv_server"]
        with patch.object(api.Runtime, "_local_url", return_value="http://homeassistant.local:8123"):
            await self.runtime.resume_tick()
        self.assertIn("server=http%3A%2F%2Fhomeassistant.local%3A8123", self.pushes()[0][1])
        self.runtime.resume_pushed.clear()
        self.calls.clear()
        with patch.object(api.Runtime, "_local_url", return_value=None):
            await self.runtime.resume_tick()
        self.assertEqual(self.pushes(), [])


class OriginTests(unittest.TestCase):
    def test_origins(self):
        for good in ("http://192.168.1.5:8123", "https://ha.example", "http://[fd00::5]:8123", "http://homeassistant.local"):
            self.assertEqual(core.server_origin(good), good)
        for bad in ("http://a/b", "http://a/", "http://u@a", "http://a?x", "http://a#x", "ws://a", "a", "", None, "http://a:0x",
                    "http://" + "a" * 300):
            self.assertIsNone(core.server_origin(bad), bad)

    def test_host_header(self):
        self.assertTrue(core.host_header_is("http://[fd00::5]:8123", "[FD00::5]:8123"))
        self.assertFalse(core.host_header_is("http://a:8123", None))
        self.assertFalse(core.host_header_is("http://a:8123", "a:notaport"))
        self.assertFalse(core.host_header_is("http://a:8123", ""))


if __name__ == "__main__":
    unittest.main()
