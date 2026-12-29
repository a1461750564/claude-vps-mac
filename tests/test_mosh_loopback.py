"""Opt-in smoke test for terminal recovery, entirely on loopback. No SSH or project access."""
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest


WORKER = """
import os, time
from pathlib import Path
with open('progress', 'a') as trace:
    print('FIRST-READY', flush=True)
    for i in range(90):
        if Path('stop').exists():
            break
        print(os.getpid(), i, file=trace, flush=True)
        if i == 8:
            print('TASK-FINISHED-ONCE', flush=True)
        time.sleep(.5)
"""


def udp():
    channel = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    channel.bind(('127.0.0.1', 0))
    return channel


@unittest.skipUnless(os.environ.get('CVM_TEST_MOSH') == '1', 'requires opt-in for local Mosh clients')
class TerminalRecovery(unittest.TestCase):
    def test_same_process_progresses_and_screen_recovers_after_udp_loss(self):
        client, server = (shutil.which(name) for name in ('mosh-client', 'mosh-server'))
        self.assertTrue(client and server, 'Install mosh-client and mosh-server for this check')
        with tempfile.TemporaryDirectory() as home, udp() as relay:
            root = Path(home)
            with udp() as free:
                backend = free.getsockname()
            env = dict(HOME=home, PATH='/usr/bin:/bin', TERM='xterm-256color',
                       LANG='en_US.UTF-8', LC_ALL='en_US.UTF-8', MOSH_SERVER_NETWORK_TMOUT='35')
            # The server forks. Its temporary log contains a transient key, never print it.
            with (root / 'log').open('wb') as log:
                subprocess.run([server, 'new', '-i', backend[0], '-p', str(backend[1]),
                                '-l', 'LANG=en_US.UTF-8', '--', sys.executable, '-I', '-c', WORKER],
                               cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                               timeout=6, check=True)
            try:
                handshake = re.search(rb'MOSH CONNECT (\d+) (\S+)', (root / 'log').read_bytes())
                self.assertIsNotNone(handshake, 'Mosh server did not start')
                self.assertEqual(int(handshake[1]), backend[1])
                env['MOSH_KEY'] = handshake[2].decode()
                self.recover(client, root, env, relay, backend)
            finally:
                (root / 'stop').touch()

    def recover(self, client, root, env, relay, backend):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 110, 0, 0))
            proc = subprocess.Popen([client, *map(str, relay.getsockname())], cwd=root, env=env,
                                    stdin=slave, stdout=slave, stderr=slave)
        finally:
            os.close(slave)
        sender = None
        dropped = 0

        def forward(drop=False):
            nonlocal sender, dropped
            packet, origin = relay.recvfrom(65536)
            if origin != backend and sender is None:
                sender = origin
            if drop:
                dropped += 1
            elif sender and origin in (backend, sender):
                relay.sendto(packet, sender if origin == backend else backend)

        screen = b''
        offline = resumed = None
        deadline = time.monotonic() + 32
        try:
            while time.monotonic() < deadline:
                if offline and not resumed and time.monotonic() - offline >= 13:
                    lines = (root / 'progress').read_text().splitlines()
                    self.assertGreater(len(lines), 20)
                    self.assertEqual(len({line.split()[0] for line in lines}), 1)
                    self.assertEqual([int(line.split()[1]) for line in lines], list(range(len(lines))))
                    self.assertNotIn(b'TASK-FINISHED', screen)
                    self.assertGreater(dropped, 0)
                    resumed = time.monotonic()
                for channel in select.select([relay, master], [], [], .15)[0]:
                    if channel == master:
                        screen += os.read(master, 65536)
                    else:
                        forward(offline is not None and resumed is None)
                if not offline and b'FIRST-READY' in screen:
                    offline = time.monotonic()
                    screen = b''
                if resumed and b'TASK-FINISHED-ONCE' in screen:
                    break
            else:
                self.fail('Missing initial output or recovered terminal screen')
        finally:
            (root / 'stop').touch()
            try:
                until = time.monotonic() + 5
                while proc.poll() is None and time.monotonic() < until:
                    if select.select([relay], [], [], .2)[0]:
                        forward()
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=4)
        self.assertEqual(proc.returncode, 0)
