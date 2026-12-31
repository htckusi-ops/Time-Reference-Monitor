"""Loss of the grandmaster: ptp4l stays up in LISTENING and keeps the last offset and grandmaster in its data sets."""
import tests.helpers  # noqa: F401  (sets sys.path)
import unittest
from unittest import mock

import sources_ptp
from status_bus import StatusBus

GM = "001122.fffe.334455"


def poll(state):
    answers = {
        "GET CURRENT_DATA_SET": "stepsRemoved 1\noffsetFromMaster 1455663.0\nmeanPathDelay 37958.0",
        "GET PARENT_DATA_SET": f"parentPortIdentity {GM}-1\ngrandmasterPriority1 250\ngm.ClockClass 13\n"
                               f"gm.ClockAccuracy 0x29\ngrandmasterIdentity {GM}",
        "GET PORT_DATA_SET": f"portState {state}",
        "GET TIME_PROPERTIES_DATA_SET": "currentUtcOffset 37\nptpTimescale 1\ntimeSource 0x50",
    }
    with mock.patch.object(sources_ptp, "_run_pmc", lambda domain, cmd, *a, **k: answers[cmd]):
        return sources_ptp.poll_ptp_real(127)[0]


class PtpLost(unittest.TestCase):
    def test_validity_by_port_state(self):
        for state in ("SLAVE", "UNCALIBRATED"):
            st = poll(state)
            self.assertTrue(st.ptp_valid and st.gm_present, state)
        st = poll("LISTENING")
        self.assertFalse(st.ptp_valid)
        self.assertFalse(st.gm_present)

    def test_alarm_and_recovery(self):
        bus = StatusBus(gm_window_s=60, error_window_s=60, startup_grace_s=0, db_writer=None)
        for state in ("UNCALIBRATED", "LISTENING", "LISTENING", "UNCALIBRATED"):
            bus.update_ptp(poll(state))
        ev = [(e["severity"], e["type"]) for e in reversed(bus.snapshot({})["events"])]
        self.assertEqual([e for e in ev if e[1] in ("PTP_LOST", "PTP_RECOVERED")],
                         [("ALARM", "PTP_LOST"), ("INFO", "PTP_RECOVERED")])


if __name__ == "__main__":
    unittest.main()
