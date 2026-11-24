"""Prove the proposed no-network sandbox profile denies without sending any packet.

UDP connect() on a reserved documentation address (RFC 5737) emits nothing; under
the profile it must fail with EPERM, outside it succeeds. Loopback must stay allowed.
"""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

PROFILE = Path(__file__).resolve().parents[1] / 'tools' / 'bm_item8_no_network.sb'
PROBE = r'''
import socket
def udp(addr):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(addr); return "allowed"
    except OSError as e:
        return "denied"
    finally:
        s.close()
def unix(path):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(path); return "allowed"
    except OSError:
        return "denied"
    finally:
        s.close()
print(udp(("192.0.2.1", 9)), udp(("127.0.0.1", 9)), unix("/var/run/mDNSResponder"))
'''


@unittest.skipUnless(shutil.which('sandbox-exec') and sys.platform == 'darwin', 'macOS sandbox-exec required')
class NetworkIsolationProfileTests(unittest.TestCase):
    def run_probe(self, sandboxed):
        cmd = [sys.executable, '-I', '-c', PROBE]
        if sandboxed:
            cmd = ['sandbox-exec', '-f', str(PROFILE)] + cmd
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout.split()

    def test_profile_denies_remote_and_resolver_but_allows_loopback(self):
        self.assertEqual(self.run_probe(True), ['denied', 'allowed', 'denied'])

    def test_probe_is_meaningful_without_the_profile(self):
        if not os.path.exists('/var/run/mDNSResponder'):
            self.skipTest('no resolver socket')
        self.assertEqual(self.run_probe(False), ['allowed', 'allowed', 'allowed'])


if __name__ == '__main__':
    unittest.main()
