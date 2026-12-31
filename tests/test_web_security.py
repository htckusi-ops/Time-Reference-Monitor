import tempfile
import unittest
from unittest import mock

from tests.helpers import FakeBus, FakeSpectrum
import web_security
import webapp
from auth import AuthStore

PW = "richtig-langes-passwort"
HDR = {"X-TRM-Request": "1"}
LAN = {"REMOTE_ADDR": "192.0.2.50"}
LAN_URL = "http://monitor.example:8088"
LAN_TLS = "https://monitor.example:8443"
LOCAL_URL = "http://localhost:8088"

PUBLIC_ROUTES = {
    "/", "/spectrum", "/ltc-clock", "/ltc-raw", "/settings", "/font/<path:filename>", "/login", "/trm.js",
    "/api/status", "/api/events", "/api/domain/current", "/api/ltc/level", "/api/ltc/raw-lines",
    "/api/spectrum/status", "/api/spectrum/generate", "/api/spectrum/image", "/api/spectrum/audio",
    "/api/settings/location", "/api/reset-summaries",
    "/api/auth/status", "/api/auth/login", "/api/auth/logout",
}


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.auth = AuthStore(tmp.name)
        self.auth.set_password(PW)
        self.bus = FakeBus()
        self.updates = []

        def update(changes):
            self.updates.append(changes)
            return True, "ok", {}
        self.app = webapp.create_app(self.bus, dict, spectrum=FakeSpectrum(), auth=self.auth,
                                     https_port=8443, update_ptp_config=update)
        self.client = self.app.test_client()
        p = mock.patch.object(webapp, "get_api_allowlist", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def lan(self, method, path, base=LAN_URL, headers=HDR, **kw):
        return self.client.open(path, method=method, base_url=base, environ_base=LAN, headers=headers, **kw)

    def login(self):
        r = self.lan("POST", "/api/auth/login", base=LAN_TLS, json={"password": PW})
        self.assertEqual(r.status_code, 200, r.json)
        return r

    def test_every_other_route_needs_a_login(self):
        checked = 0
        for rule in self.app.url_map.iter_rules():
            if rule.rule in PUBLIC_ROUTES:
                continue
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                for base in (LAN_URL, LAN_TLS):
                    r = self.lan(method, rule.rule.replace("<path:filename>", "x"), base=base)
                    self.assertIn(r.status_code, (401, 302), f"{method} {rule.rule}")
                    checked += 1
        self.assertGreater(checked, 50)
        self.assertFalse(self.bus.paused)
        self.assertEqual(self.updates, [])

    def test_public_list_matches(self):
        rules = {r.rule for r in self.app.url_map.iter_rules() if r.endpoint in web_security.PUBLIC_ENDPOINTS}
        self.assertEqual(rules, PUBLIC_ROUTES)

    def test_display_works_over_http_without_login(self):
        for path in ("/", "/settings", "/ltc-clock", "/api/status", "/api/events", "/trm.js"):
            self.assertEqual(self.lan("GET", path).status_code, 200, path)
        self.assertEqual(self.lan("POST", "/api/reset-summaries").status_code, 200)

    def test_login_only_over_https(self):
        r = self.lan("POST", "/api/auth/login", json={"password": PW})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("Set-Cookie", r.headers)
        r = self.lan("GET", "/login?next=/tcpdump")
        self.assertEqual(r.headers["Location"], "https://monitor.example:8443/login?next=/tcpdump")

    def test_session_cookie_and_use(self):
        cookie = self.login().headers["Set-Cookie"]
        for part in ("__Host-", "Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(part, cookie)
        self.assertEqual(self.lan("POST", "/api/pause", base=LAN_TLS).status_code, 200)
        self.lan("POST", "/api/auth/logout", base=LAN_TLS)
        self.assertEqual(self.lan("POST", "/api/pause", base=LAN_TLS).status_code, 401)

    def test_session_token_is_useless_over_http(self):
        token = self.auth.create_session()
        r = self.lan("POST", "/api/pause", headers={**HDR, "Cookie": f"{web_security.COOKIE}={token}"})
        self.assertEqual(r.status_code, 401)

    def test_localhost_exemption(self):
        self.assertEqual(self.client.post("/api/pause", base_url=LOCAL_URL, headers=HDR).status_code, 200)
        for base in ("http://127.0.0.1:8088", "http://[::1]:8088"):
            self.assertEqual(self.client.get("/api/debug/logs", base_url=base).status_code, 200, base)
        self.auth.set_local_exempt(False)
        self.assertEqual(self.client.post("/api/pause", base_url=LOCAL_URL, headers=HDR).status_code, 401)

    def test_localhost_exemption_cannot_be_faked(self):
        get = lambda **kw: self.client.get("/api/debug/logs", **kw).status_code
        self.assertEqual(get(base_url="http://evil.example:8088"), 401)              # DNS rebinding
        self.assertEqual(get(base_url="http://localhost.evil.example"), 401)
        self.assertEqual(get(base_url=LOCAL_URL, environ_base=LAN), 401)             # Host header from the LAN
        for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP"):
            self.assertEqual(get(base_url=LOCAL_URL, headers={h: "127.0.0.1"}), 401)  # proxy on the device
            self.assertEqual(get(base_url=LOCAL_URL, headers={h: "127.0.0.1"}, environ_base=LAN), 401)

    def test_cross_site_requests_are_rejected_even_on_localhost(self):
        def post(path="/api/system/reboot", **headers):
            with mock.patch.object(webapp.subprocess, "Popen") as popen:
                r = self.client.post(path, base_url=LOCAL_URL,
                                     headers={k.replace("_", "-"): v for k, v in headers.items()})
                return r.status_code, popen.called
        self.assertEqual(post(), (403, False))
        self.assertEqual(post(X_TRM_Request="1", Origin="http://evil.example"), (403, False))
        self.assertEqual(post(X_TRM_Request="1", Origin="null"), (403, False))
        self.assertEqual(post(X_TRM_Request="1", Origin="http://localhost:9999"), (403, False))
        self.assertEqual(post(X_TRM_Request="1", Sec_Fetch_Site="cross-site"), (403, False))
        self.assertEqual(post(X_TRM_Request="1", Origin=LOCAL_URL, Sec_Fetch_Site="same-origin"), (200, True))
        self.assertEqual(self.client.post("/api/reset-summaries", base_url=LOCAL_URL).status_code, 403)

    def test_body_must_be_a_json_object(self):
        for kw in ({"data": "domain=0"}, {"data": "{}", "content_type": "text/plain"}, {"json": [1]}):
            r = self.client.post("/api/domain/apply", base_url=LOCAL_URL, headers=HDR, **kw)
            self.assertEqual(r.status_code, 415, kw)

    def test_domain_apply_needs_a_domain(self):
        for kw in ({}, {"json": {}}, {"json": {"domain": None}}, {"json": {"domain": 128}}):
            r = self.client.post("/api/domain/apply", base_url=LOCAL_URL, headers=HDR, **kw)
            self.assertEqual(r.status_code, 400, kw)
        self.assertEqual(self.updates, [])
        self.client.post("/api/domain/apply", base_url=LOCAL_URL, headers=HDR, json={"domain": 0})
        self.assertEqual(self.updates, [{"domain": 0}])

    def test_empty_requests_change_nothing(self):
        for path in ("network", "wifi", "ntp", "timezone", "api-access"):
            r = self.client.post(f"/api/settings/{path}", base_url=LOCAL_URL, headers=HDR)
            self.assertEqual(r.status_code, 400, path)

    def test_injection_into_system_config(self):
        with mock.patch("network_mgr.subprocess.run") as run:
            for server in ("a b", "x\nallow all", "-x", "", "a;b"):
                r = self.client.post("/api/settings/ntp", base_url=LOCAL_URL, headers=HDR, json={"server": server})
                self.assertFalse(r.json["ok"], server)
            for tz in ("--help", "a b"):
                r = self.client.post("/api/settings/timezone", base_url=LOCAL_URL, headers=HDR, json={"timezone": tz})
                self.assertFalse(r.json["ok"], tz)
            run.assert_not_called()

    def test_password_and_exemption_need_the_current_password_on_localhost(self):
        def post(path, body):
            return self.client.post(path, base_url=LOCAL_URL, headers=HDR, json=body).status_code
        new = PW + "-neu"
        self.assertEqual(post("/api/auth/local-exempt", {"enabled": False, "current": "falsch"}), 403)
        self.assertEqual(post("/api/auth/local-exempt", {"enabled": "false", "current": PW}), 400)
        self.assertEqual(post("/api/auth/password", {"new": new}), 403)
        self.assertTrue(self.auth.local_exempt())
        self.assertEqual(post("/api/auth/password", {"new": new, "current": PW}), 200)
        self.assertEqual(post("/api/auth/local-exempt", {"enabled": False, "current": new}), 200)
        self.assertFalse(self.auth.local_exempt())

    def test_password_change_keeps_own_session_only(self):
        self.login()
        other = self.auth.create_session()
        r = self.lan("POST", "/api/auth/password", base=LAN_TLS, json={"current": PW, "new": PW + "2"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.lan("POST", "/api/pause", base=LAN_TLS).status_code, 200)
        self.assertFalse(self.auth.session_valid(other))

    def test_next_stays_on_this_device(self):
        for target in ("//evil.example", "https://evil.example", "/\\evil.example", "javascript:alert(1)"):
            r = self.lan("GET", "/login", query_string={"next": target})
            self.assertEqual(r.headers["Location"], "https://monitor.example:8443/login?next=/settings", target)
        page = self.lan("GET", "/login", base=LAN_TLS, query_string={"next": "/</script><script>alert(1)"})
        self.assertNotIn("<script>alert(1)", page.text)

    def test_mock_mode_never_touches_the_system(self):
        app = webapp.create_app(self.bus, dict, auth=self.auth, system_changes=False)
        rules = {r.endpoint: r.rule for r in app.url_map.iter_rules()}
        with mock.patch("subprocess.run") as run, mock.patch("subprocess.Popen") as popen:
            for endpoint in webapp.SYSTEM_ENDPOINTS:
                r = app.test_client().post(rules[endpoint], base_url=LOCAL_URL, headers=HDR, json={})
                self.assertEqual(r.status_code, 409, endpoint)
            run.assert_not_called()
            popen.assert_not_called()

    def test_ip_list_comes_first(self):
        with mock.patch.object(webapp, "get_api_allowlist", return_value=["198.51.100.0/24"]):
            self.assertEqual(self.lan("GET", "/login", base=LAN_TLS).status_code, 403)
            self.assertEqual(self.lan("GET", "/").status_code, 403)
