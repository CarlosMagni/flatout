"""The tests never open a real serial port: a hub plugged into this computer is not theirs."""
import pytest


@pytest.fixture(autouse=True)
def _no_real_radio_ports(monkeypatch):
    monkeypatch.setattr("racelab.radio.espressif_ports", lambda: [])
