"""Guard reviewed pytest runs against Python-level network and process launches."""
import sys
import pytest


def deny_external(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.sendto", "subprocess.Popen", "os.system", "os.startfile",
                 "os.posix_spawn", "os.exec"}:
        raise PermissionError("offline test guard: " + event)


sys.addaudithook(deny_external)
raise SystemExit(pytest.main(sys.argv[1:]))
