"""Offline tests use fresh project-local scratch directories."""
from pathlib import Path
import socket

import pytest


def pytest_sessionstart(session):
    (Path(__file__).resolve().parents[1] / "tmp").mkdir(exist_ok=True)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Unexpected network access during offline test")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
