"""Run only the diagnostic suite, with an in-process network audit guard."""
import pathlib
import sys
import unittest

attempts = []

def guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname',
                 'socket.gethostbyaddr', 'socket.sendto', 'socket.sendmsg'):
        attempts.append(event)
        raise RuntimeError('OFFLINE_NETWORK_BLOCKED')

def main():
    sys.addaudithook(guard)
    root = pathlib.Path(__file__).resolve().parents[2]
    suite = unittest.defaultTestLoader.discover(str(root/'tests'), pattern='test_night_minimum_probe.py')
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print('Network attempts:', len(attempts))
    return 0 if result.wasSuccessful() and not attempts else 1

if __name__ == '__main__':
    sys.exit(main())
