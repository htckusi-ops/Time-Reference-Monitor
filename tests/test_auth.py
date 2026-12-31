import json
import os
import stat
import tempfile
import unittest

from tests import helpers  # noqa: F401
from auth import LOCK_S, MAX_FAILURES, SESSION_IDLE_S, SESSION_MAX_S, AuthStore

PW = "richtig-langes-passwort"


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1000.0
        self.store = AuthStore(self.tmp.name, clock=lambda: self.now)

    def test_no_default_password(self):
        self.assertFalse(self.store.password_set())
        self.assertFalse(self.store.verify("", "1.1.1.1")[0])
        self.assertTrue(self.store.local_exempt())

    def test_password_is_hashed_and_file_private(self):
        self.assertFalse(self.store.set_password("zu-kurz")[0])
        self.assertTrue(self.store.set_password(PW)[0])
        with open(self.store.path) as f:
            text = f.read()
        self.assertNotIn(PW, text)
        self.assertIn("scrypt", text)
        self.assertEqual(stat.S_IMODE(os.stat(self.store.path).st_mode), 0o600)
        self.assertTrue(self.store.verify(PW, "1.1.1.1")[0])
        self.assertFalse(self.store.verify(PW + "x", "1.1.1.1")[0])

    def test_lockout_per_ip_and_expiry(self):
        self.store.set_password(PW)
        for _ in range(MAX_FAILURES):
            self.assertFalse(self.store.verify("falsch", "1.1.1.1")[0])
        self.assertFalse(self.store.verify(PW, "1.1.1.1")[0])
        self.assertTrue(self.store.verify(PW, "2.2.2.2")[0])
        self.now += LOCK_S + 1
        self.assertTrue(self.store.verify(PW, "1.1.1.1")[0])

    def test_session_limits(self):
        self.store.set_password(PW)
        t = self.store.create_session()
        self.assertTrue(self.store.session_valid(t))
        self.assertFalse(self.store.session_valid("x"))
        self.now += SESSION_IDLE_S + 1
        self.assertFalse(self.store.session_valid(t))
        t, start = self.store.create_session(), self.now
        while self.now - start < SESSION_MAX_S - SESSION_IDLE_S:
            self.now += SESSION_IDLE_S - 1
            self.assertTrue(self.store.session_valid(t))
        self.now = start + SESSION_MAX_S
        self.assertFalse(self.store.session_valid(t))

    def test_password_change_and_logout_end_sessions(self):
        self.store.set_password(PW)
        a, b = self.store.create_session(), self.store.create_session()
        self.store.end_session(a)
        self.assertFalse(self.store.session_valid(a))
        AuthStore(self.tmp.name).set_password(PW + "-neu")   # e.g. command line tool
        self.assertFalse(self.store.session_valid(b))

    def test_damaged_file_stays_locked(self):
        for content in ("{kaputt", "[]"):
            with open(self.store.path, "w") as f:
                f.write(content)
            self.assertFalse(self.store.local_exempt())
            self.assertFalse(self.store.verify("", "1.1.1.1")[0])
        with open(self.store.path, "w") as f:
            json.dump({"local_exempt": "false"}, f)
        self.assertFalse(self.store.local_exempt())
