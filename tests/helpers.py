"""Shared test helpers: an app with a fake bus, no hardware needed."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class FakeBus:
    def __init__(self):
        self.paused = False
        self.resets = 0

    def snapshot(self, meta):
        return {"meta": meta, "status": {}, "ntp": {}, "ltc": {}, "events": []}

    def reset_summaries(self):
        self.resets += 1

    def set_paused(self, value):
        self.paused = value


class FakeSpectrum:
    max_duration_s = 60

    def __init__(self):
        self.devices = []

    def generate(self, *, duration_s, device):
        self.devices.append(device)
        return {"state": "generating"}

    def status(self):
        return {"state": "idle"}
