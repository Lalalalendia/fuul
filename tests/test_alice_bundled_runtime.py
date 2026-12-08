from __future__ import annotations

import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
VENDORED = SRC / "full_cycle_app" / "_vendor" / "websockets"


def test_websockets_16_is_bundled_inside_application_package():
    assert (VENDORED / "__init__.py").is_file()
    assert (VENDORED / "asyncio" / "client.py").is_file()
    assert (VENDORED / "LICENSE").is_file()
    assert not list(VENDORED.rglob("*.so"))
    assert not list(VENDORED.rglob("*.pyd"))


def test_bundled_websockets_imports_without_site_packages():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    proc = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            (
                "from full_cycle_app._vendor import websockets; "
                "print(websockets.__version__); "
                "print(websockets.__file__); "
                "print(websockets.connect.__module__)"
            ),
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    assert lines[0] == "16.0"
    assert "/full_cycle_app/_vendor/websockets/__init__.py" in lines[1].replace("\\", "/")
    assert lines[2].endswith("websockets.asyncio.client")



def test_alice_connector_falls_back_to_bundled_websockets_without_site_packages():
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    code = r'''
import asyncio
from full_cycle_app._vendor import websockets as bundled

async def fake_connect(*args, **kwargs):
    print("BUNDLED_CONNECT")
    return object()

bundled.connect = fake_connect
from full_cycle_app.integrations.alice_provider.config import AliceConfig
from full_cycle_app.integrations.alice_provider.session import _default_connector
asyncio.run(_default_connector(AliceConfig(endpoint="ws://example.invalid")))
'''
    proc = subprocess.run(
        [sys.executable, "-S", "-c", code],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "BUNDLED_CONNECT" in proc.stdout

def test_default_moscow_timezone_falls_back_without_tzdata(monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError
    from full_cycle_app.integrations.alice_provider import protocol

    def missing(_name: str):
        raise ZoneInfoNotFoundError("missing test tzdata")

    monkeypatch.setattr(protocol, "ZoneInfo", missing)
    tz = protocol._client_timezone("Europe/Moscow")
    assert tz.utcoffset(None) == timedelta(hours=3)


def test_unknown_timezone_remains_fail_closed_without_tzdata(monkeypatch):
    from zoneinfo import ZoneInfoNotFoundError
    from full_cycle_app.integrations.alice_provider import protocol

    def missing(_name: str):
        raise ZoneInfoNotFoundError("missing test tzdata")

    monkeypatch.setattr(protocol, "ZoneInfo", missing)
    with pytest.raises(RuntimeError, match="IANA timezone"):
        protocol._client_timezone("America/New_York")
