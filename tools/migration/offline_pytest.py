"""Guard reviewed pytest runs against Python-level external network and process launches.

Windows CPython implements asyncio's internal self-pipe with a TCP socketpair.
Allow only the real stdlib fallback function connecting to a numeric loopback
address. Direct test/application socket.connect remains denied. This is a
cooperative audit guard, not a native security sandbox.
"""
import asyncio
import socket
import sys
import pytest

_fallback = getattr(socket, "_fallback_socketpair", None)
_fallback_code = getattr(_fallback, "__code__", None)


def deny_external(event, args):
    if event == "socket.connect" and sys.platform == "win32" and _fallback_code is not None:
        address = args[1]
        if (sys._getframe(1).f_code is _fallback_code
                and isinstance(address, tuple) and len(address) >= 2
                and address[0] in ("127.0.0.1", "::1")):
            return
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.sendto", "subprocess.Popen", "os.system", "os.startfile",
                 "os.posix_spawn", "os.exec"}:
        raise PermissionError("offline test guard: " + event)


async def _ping():
    await asyncio.sleep(0)
    return 42


def self_test():
    assert asyncio.run(_ping()) == 42
    # Emit events directly: never make an actual external request.
    for event, args in (
        ("socket.connect", (None, ("127.0.0.1", 1))),
        ("socket.connect", (None, ("192.0.2.1", 443))),
        ("socket.getaddrinfo", ("example.invalid", 443, 0, 0, 0)),
        ("socket.sendto", (None, ("192.0.2.1", 1))),
        ("subprocess.Popen", ("not-executed", [], None, None)),
    ):
        try:
            sys.audit(event, *args)
        except PermissionError:
            pass
        else:
            raise AssertionError("guard failed to block " + event)
    print("FUUL_OFFLINE_GUARD self-test PASS")


sys.addaudithook(deny_external)
if sys.argv[1:] == ["--self-test"]:
    self_test()
else:
    raise SystemExit(pytest.main(sys.argv[1:]))
