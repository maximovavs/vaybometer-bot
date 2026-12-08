"""Run only the isolated probe suite; fail if any socket access is attempted."""
import pathlib
import sys
import unittest

attempts = []


def guard(event, _args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyaddr", "socket.sendto", "socket.sendmsg"):
        attempts.append(event)
        raise RuntimeError("OFFLINE_NETWORK_BLOCKED")


def main():
    sys.addaudithook(guard)
    root = pathlib.Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    suite = unittest.defaultTestLoader.discover(str(root / "tests"), pattern="test_provider_capability_probe.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("Network attempts:", len(attempts))
    return 0 if result.wasSuccessful() and not attempts else 1


if __name__ == "__main__":
    sys.exit(main())
