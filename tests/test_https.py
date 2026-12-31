import http.client
import json
import os
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import unittest

from tests.helpers import FakeBus
import webapp
from auth import AuthStore
from https_server import HttpsServer
from tls_mgr import TlsManager

PW = "richtig-langes-passwort"


def make_cert(directory, name, *extra, days="30", key_args=("-nodes",)):
    key, cert = os.path.join(directory, name + ".key"), os.path.join(directory, name + ".crt")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    *key_args, "-subj", f"/CN={name}", "-keyout", key, "-out", cert,
                    *(extra or ("-days", days))], check=True, capture_output=True)
    with open(cert) as c, open(key) as k:
        return c.read(), k.read()


class HttpsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.certs = tempfile.TemporaryDirectory()
        cls.a = make_cert(cls.certs.name, "eigenes-a")
        cls.b = make_cert(cls.certs.name, "eigenes-b")
        cls.expired = make_cert(cls.certs.name, "abgelaufen", "-not_before", "20200101000000Z",
                                "-not_after", "20200201000000Z")
        cls.encrypted = make_cert(cls.certs.name, "verschluesselt", key_args=("-passout", "pass:geheim"))

    @classmethod
    def tearDownClass(cls):
        cls.certs.cleanup()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.auth = AuthStore(self.tmp.name)
        self.auth.set_password(PW)
        self.auth.set_local_exempt(False)
        self.tls = TlsManager(self.tmp.name)
        self.tls.load()
        app = webapp.create_app(FakeBus(), dict, auth=self.auth, tls=self.tls)
        self.server = HttpsServer("127.0.0.1", 0, app, self.tls)
        self.port = self.server.socket.getsockname()[1]
        app.config["TRM_HTTPS_PORT"] = self.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method, path, body=None, cookie=None):
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, timeout=10,
                                           context=ssl._create_unverified_context())
        headers = {"X-TRM-Request": "1", "Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        fingerprint_cn = conn.sock.getpeercert(binary_form=True)
        r = conn.getresponse()
        data = json.loads(r.read())
        conn.close()
        return r.status, data, r.getheader("Set-Cookie"), fingerprint_cn

    @staticmethod
    def read(path):
        with open(path) as f:
            return f.read()

    def login(self):
        status, _, cookie, _ = self.call("POST", "/api/auth/login", {"password": PW})
        self.assertEqual(status, 200)
        return cookie.split(";")[0]

    def test_login_upload_and_live_switch(self):
        self.assertEqual(self.tls.source, "self-signed")
        status, *_ = self.call("POST", "/api/tls/certificate", {"certificate": self.a[0], "key": self.a[1]})
        self.assertEqual(status, 401)
        cookie = self.login()
        for (cert, key) in (self.a, self.b):
            status, data, *_ = self.call("POST", "/api/tls/certificate", {"certificate": cert, "key": key}, cookie)
            self.assertEqual(status, 200, data)
            _, info, _, served = self.call("GET", "/api/tls", cookie=cookie)
            self.assertEqual(served, ssl.PEM_cert_to_DER_cert(cert))
            self.assertEqual(info["source"], "custom")
            self.assertNotIn("PRIVATE", json.dumps(info))
        self.assertEqual(stat.S_IMODE(os.stat(self.tls.custom_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.tls.dir).st_mode), 0o700)
        status, *_ = self.call("POST", "/api/tls/self-signed", {}, cookie)
        self.assertEqual((status, self.tls.source), (200, "self-signed"))
        self.assertFalse(os.path.exists(self.tls.custom_path))

    def test_bad_uploads_keep_the_active_certificate(self):
        self.assertTrue(self.tls.install_custom(*self.a)[0])
        before = self.read(self.tls.custom_path)
        bad = {
            "vertauscht": (self.a[1], self.a[0]), "fremder Schlüssel": (self.a[0], self.b[1]),
            "leer": ("", ""), "abgelaufen": self.expired, "verschlüsselt": self.encrypted,
            "Müll": ("-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----", self.a[1]),
        }
        for name, (cert, key) in bad.items():
            ok, msg = self.tls.install_custom(cert, key)
            self.assertFalse(ok, name)
            self.assertTrue(msg)
        self.assertEqual(self.read(self.tls.custom_path), before)
        self.assertEqual(sorted(os.listdir(self.tls.dir)), ["custom.pem", "self-signed.pem"])

    def test_restart_keeps_certificates_and_survives_a_damaged_one(self):
        self_signed = self.read(self.tls.self_signed_path)
        self.tls.install_custom(*self.a)
        again = TlsManager(self.tmp.name)
        again.load()
        self.assertEqual(again.source, "custom")
        with open(self.tls.custom_path, "w") as f:
            f.write("kaputt")
        again.load()
        self.assertEqual(again.source, "self-signed")
        self.assertTrue(again.warning)
        self.assertEqual(self.read(self.tls.self_signed_path), self_signed)

    def test_silent_and_plain_http_clients_do_not_block(self):
        silent = [socket.create_connection(("127.0.0.1", self.port)) for _ in range(5)]
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"GET / HTTP/1.0\r\n\r\n")
            try:
                s.recv(100)
            except OSError:
                pass
        self.assertEqual(self.call("GET", "/api/status")[0], 200)
        for s in silent:
            s.close()
