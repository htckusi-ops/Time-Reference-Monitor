import unittest
from unittest import mock

from tests.helpers import FakeBus, FakeSpectrum
import webapp

HDR = {"X-TRM-Request": "1"}
EVIL = "tee:null,'|id',raw"


class AudioDeviceTest(unittest.TestCase):
    def setUp(self):
        self.spectrum = FakeSpectrum()
        self.client = webapp.create_app(FakeBus(), dict, spectrum=self.spectrum,
                                        ltc_device="studio_ltc").test_client()

    def test_level_rejects_unknown_device_without_starting_a_process(self):
        with mock.patch.object(webapp.LtcLevelPoller, "for_device") as poller:
            for dev in (EVIL, 'SLAVE="tee:null,\'|id\',raw"', "hw:0,0"):
                r = self.client.get("/api/ltc/level", query_string={"device": dev})
                self.assertEqual(r.status_code, 400, dev)
            poller.assert_not_called()

    def test_level_accepts_configured_devices_and_default(self):
        with mock.patch.object(webapp.LtcLevelPoller, "for_device") as poller:
            poller.return_value.get.return_value = {"peak": 0.0}
            for q in ({}, {"device": "ltc_left_mono"}, {"device": "studio_ltc"}):
                self.assertEqual(self.client.get("/api/ltc/level", query_string=q).status_code, 200)

    def test_spectrum_rejects_unknown_device(self):
        r = self.client.post("/api/spectrum/generate", json={"device": EVIL, "duration_s": 5}, headers=HDR)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.spectrum.devices, [])

    def test_spectrum_accepts_configured_device(self):
        r = self.client.post("/api/spectrum/generate", json={"device": "ltc_left_mono", "duration_s": 5}, headers=HDR)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.spectrum.devices, ["ltc_left_mono"])


if __name__ == "__main__":
    unittest.main()
