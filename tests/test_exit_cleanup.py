"""Exercise the exit waiter without mounting, invoking SSH or contacting a VPS."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import ROOT, load

launcher = load('scripts/vps/claude-mac.py', 'exit_launcher')
checks = load('scripts/cvm_checks.py', 'exit_checks')
PEER = 'a-' + 'b' * 64
PROJECT = '/Volumes/Example/sample'
GRANT = 'd' * 64
TICKET = GRANT + '.' + 'a' * 32
KEY = hashlib.sha256(TICKET.encode()).hexdigest()


class ExitCleanup(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.control = Path(temporary.name).resolve()
        self.point = launcher.project_mount(self.control, os.fsencode(PROJECT), PEER)
        self.point.mkdir(parents=True)
        (self.control / 'mounts').mkdir()
        self.lock = self.control / 'mounts' / (self.point.name + '.lock')
        env = mock.patch.dict(os.environ, CVM_GRANT=GRANT)
        env.start()
        self.addCleanup(env.stop)
        self.source = ('fuse.sshfs', launcher.mount_source(self.point.name, PEER))

    def release(self):
        return launcher.release_idle_mount(self.control, self.point, self.source, PEER, on_exit=True)

    def test_deep_two_live_handles_close_only_one_and_check_generation(self):
        # Execute both real file holders. Only the namespace, SSH watch and Linux
        # pidfd transport are replaced on the local test host.
        entry = self.control / 'entry'
        entry.write_text('def enter_project(point):\n    assert point.name == %r\n' % self.point.name)
        watch = self.control / 'watch'
        watch.write_text('#!/bin/sh\necho "live $3"\nread line\n')
        watch.chmod(0o700)
        probe = self.point / 'window-probe'
        marker = self.point / 'close-window'
        handles = {}

        def handle(pid):
            fd = os.open(os.devnull, os.O_RDONLY)
            handles[fd] = pid
            return fd

        def follow(fd, peer, closed, connection, on_live):
            self.assertEqual(probe.read_bytes(), b'first')
            self.assertFalse(marker.exists())
            self.assertEqual((peer, closed, connection), (PEER, 'e' * 64, 'test'))
            on_live()
            self.assertTrue(marker.is_file())
            os.kill(handles.pop(fd), signal.SIGTERM)

        with mock.patch.multiple(checks, LAUNCHER=str(entry), BRIDGE=str(watch)), \
                mock.patch.dict(os.environ, CVM_GRANT=TICKET, SSH_CONNECTION='test'), \
                mock.patch.object(os, 'pidfd_open', create=True, side_effect=handle):
            for current in (True, False):
                table = {self.point: self.source} if current else {}
                module = dict(vars(launcher), mounts=lambda: table, follow_window=follow)
                if current:
                    checks.check_window_cleanup(module, PEER, 'e' * 64, self.point, self.source)
                    self.assertEqual(probe.read_bytes(), b'first-survivor')
                else:
                    with self.assertRaisesRegex(ValueError, '挂载变化'):
                        checks.check_window_cleanup(module, PEER, 'e' * 64, self.point, self.source)
                    self.assertEqual(probe.read_bytes(), b'first')
                probe.unlink()
                marker.unlink()

    def test_only_exact_successful_receipts_can_confirm_close(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        popen = subprocess.Popen
        live, closed = 'live ' + KEY + '\n', 'closed ' + KEY + '\n'
        for output, code, accept in (('', 0, False), (live, 0, False), (closed, 255, False),
                                     (closed[:-1], 0, False), (closed.replace(KEY, GRANT), 0, False),
                                     (closed + live, 0, False), ('banner\n' + closed, 0, False),
                                     (closed, 0, True), (live * 2 + closed, 0, True)):
            def bridge(argv, **kw):
                self.assertEqual(argv, ['/usr/local/bin/mac-project', 'watch', PEER, KEY])
                self.assertEqual(kw['env'], {'PATH': '/usr/bin:/bin', 'SSH_CONNECTION': 'source'})
                program = ('import os,sys,time\nfor byte in %r:\n os.write(1,bytes([byte]))\n'
                           ' time.sleep(.0001)\nsys.exit(%s)' % (output.encode(), code))
                return popen([sys.executable, '-I', '-B', '-c', program], **kw)
            with self.subTest(code=code, output=output), mock.patch('subprocess.Popen', side_effect=bridge):
                self.assertIs(launcher.window_event(reader, PEER, KEY, 'source'), accept)

    def test_live_monitor_retries_disconnect_without_signalling_an_open_window(self):
        child, parent = socket.socketpair()
        calls = []
        def disconnected(fd, peer, key, connection, ready):
            calls.append(key)
            if len(calls) == 1:
                ready()
                return False
            if len(calls) == 2:
                raise OSError('transport unavailable')
            return False

        with child, parent, mock.patch.object(launcher, 'window_event', side_effect=disconnected), \
                mock.patch.object(launcher, 'exited', side_effect=[False] * 5 + [True]) as poll, \
                mock.patch.object(signal, 'pidfd_send_signal', create=True) as send:
            launcher.follow_window(10, PEER, KEY, 'source', child)
            self.assertEqual(parent.recv(1), b'1')
            self.assertEqual(calls, [KEY] * 3)
            self.assertEqual([call.args[1] for call in poll.call_args_list], [0, 1000, 0, 2000, 0, 4000])
            send.assert_not_called()

    def test_renewed_receipt_resets_backoff_without_repeating_startup(self):
        receipts = iter([True, False, True, False])
        first = mock.Mock()
        def disconnect(fd, peer, key, connection, ready):
            if next(receipts):
                ready()
            return False
        with mock.patch.object(launcher, 'window_event', side_effect=disconnect), \
                mock.patch.object(launcher, 'exited', side_effect=[False] * 8 + [True]) as poll:
            launcher.follow_window(10, PEER, KEY, 'source', on_live=first)
        first.assert_called_once_with()
        self.assertEqual([c.args[1] for c in poll.call_args_list if c.args[1]], [1000, 2000, 1000, 2000])

    def test_no_live_receipt_stops_startup_without_signalling(self):
        for event in (True, False, OSError('down')):
            child, parent = socket.socketpair()
            with child, parent, mock.patch.object(launcher, 'window_event', side_effect=[event]), \
                    mock.patch.object(launcher, 'exited', return_value=False), \
                    mock.patch.object(signal, 'pidfd_send_signal', create=True) as send:
                launcher.follow_window(10, PEER, KEY, 'source', child)
                self.assertEqual(parent.recv(1), b'0')
                send.assert_not_called()

    def test_confirmed_close_targets_exact_process_and_escalates_only_if_needed(self):
        # Linux must exercise real pidfd_send_signal. Darwin mirrors pidfd
        # readiness using a pipe held open by this disposable process only.
        for ignore in (False, True):
            read, write = os.pipe()
            with self.subTest(ignore=ignore), os.fdopen(read, 'rb') as pipe, os.fdopen(write, 'wb') as hold:
                program = ('import time,signal\nif %r: signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
                           'print("ready",flush=True)\ntime.sleep(10)' % ignore)
                with subprocess.Popen([sys.executable, '-I', '-B', '-c', program], pass_fds=(write,),
                                      stdout=subprocess.PIPE) as proc:
                    hold.close()
                    try:
                        self.assertEqual(proc.stdout.readline(), b'ready\n')
                        if sys.platform == 'linux':
                            fd = os.pidfd_open(proc.pid)
                            send = signal.pidfd_send_signal
                        else:
                            fd = os.dup(pipe.fileno())
                            def send(target, sig):
                                self.assertEqual(target, fd)
                                proc.send_signal(sig)
                        try:
                            with mock.patch.object(signal, 'pidfd_send_signal', create=True, side_effect=send), \
                                    mock.patch.object(launcher, 'window_event', return_value=True):
                                launcher.follow_window(fd, PEER, KEY, 'source')
                        finally:
                            os.close(fd)
                        self.assertEqual(proc.wait(timeout=3), -signal.SIGKILL if ignore else -signal.SIGTERM)
                    finally:
                        if proc.poll() is None:
                            proc.kill()

    def test_only_same_private_mount_view_is_reaped_even_on_pid_reuse(self):
        proc = self.control / 'proc'
        for name in ('self', '41', '42', '43', '44'):
            (proc / name / 'ns').mkdir(parents=True)
        host, view, other = [proc / name / 'ns/mnt' for name in ('self', '41', '42')]
        for path in (host, view, other):
            path.touch()
        os.link(view, proc / '43/ns/mnt')
        os.link(host, proc / '44/ns/mnt')
        def pin(pid):
            if pid == 43:
                stale = proc / '43/ns/mnt'
                stale.unlink()
                os.link(other, stale)
            self.assertIn(pid, (41, 43))
            return os.open(proc / str(pid) / 'ns/mnt', os.O_RDONLY)
        sent = []
        def send(fd, sig):
            self.assertTrue(os.path.samestat(os.fstat(fd), view.stat()))
            sent.append(sig)
        with view.open('rb') as private, host.open('rb') as shared, \
                mock.patch.object(os, 'pidfd_open', create=True, side_effect=pin), \
                mock.patch.object(signal, 'pidfd_send_signal', create=True, side_effect=send):
            launcher.stop_remaining(shared.fileno(), proc)
            self.assertFalse(sent)
            launcher.stop_remaining(private.fileno(), proc)
            self.assertEqual(sent, [signal.SIGTERM, signal.SIGKILL])

    def test_detached_watcher_survives_reconnect_and_receives_view_before_release(self):
        # Run a real detached waiter. No external SSH, mount or host signalling.
        # A closed pipe on macOS mirrors Linux pidfd readiness after exec.
        path = self.control / 'launcher.py'
        path.write_text((ROOT / 'scripts/vps/claude-mac.py').read_text() + r"""
if sys.platform != 'linux' and 'CVM_GRANT' in os.environ:
    reader, writer = os.pipe()
    os.set_inheritable(writer, True)
    os.pidfd_open = lambda pid: reader
    signal.pidfd_send_signal = lambda fd, sig: None

def window_event(fd, peer, key, connection, ready=None):
    assert not os.environ.get('CVM_GRANT') and connection == 'source'
    assert key == Path('key').read_text()
    assert ready
    ready()
    if not Path('connected').exists():
        Path('connected').touch()
        return False
    Path('reconnected').touch()
    assert exited(fd, 7000)
    return False

def stop_remaining(handle):
    assert os.path.samestat(os.fstat(handle), Path('view').stat())
    Path('reaped').touch()

def release_idle_mount(control, point, mount, peer, *, on_exit):
    assert on_exit and Path('reaped').exists() and belongs_to(control, point, mount, peer)
    return True
""")
        program = """
import os, runpy, sys, socket, time
from pathlib import Path
mod = runpy.run_path('launcher.py')
channel = mod['watch_exit'](Path.cwd(), Path(sys.argv[1]), sys.argv[2], report=True)
assert isinstance(channel, socket.socket)
with open('view', 'rb') as view:
    socket.send_fds(channel, [b'M'], [view.fileno()])
deadline = time.monotonic() + 6
while not Path('reconnected').exists() and time.monotonic() < deadline:
    time.sleep(.01)
assert Path('reconnected').exists()
os.execv(sys.executable, [sys.executable, '-I', '-S', '-c', 'pass'])
"""
        (self.control / 'view').touch()
        (self.control / 'key').write_text(KEY)
        result = subprocess.run([sys.executable, '-I', '-B', '-c', program, self.point, PEER],
                                env=dict(os.environ, CVM_GRANT=TICKET, SSH_CONNECTION='source'),
                                cwd=self.control, capture_output=True, timeout=12)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'released', result.stderr)

    def test_deep_cannot_pass_if_child_is_still_live_or_unknown(self):
        body = ('child=%d\nreleased' % os.getpid()).encode()
        with mock.patch.dict(os.environ, CVM_GRANT=TICKET), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, body)) as run, \
                mock.patch.object(Path, 'read_bytes', return_value=b'12 (sample) S 1 2') as stat:
            def check():
                table = mock.Mock(side_effect=[{self.point: self.source}, {}])
                checks.check_exit_cleanup({'mounts': table}, self.control, self.point, self.source, PEER)
            with self.assertRaisesRegex(ValueError, '未退出'):
                check()
            stat.side_effect = ProcessLookupError
            check()
            run.return_value = subprocess.CompletedProcess([], 0, b'released')
            with self.assertRaisesRegex(ValueError, '子进程标识'):
                check()

    def test_remount_probe_requires_release_same_grant_and_latest_saved_content(self):
        current = {}
        def mount(project, session, peer):
            self.assertEqual((project, session, peer), ('test', self.point, PEER))
            current[session] = self.source
        module = dict(mounts=lambda: current, mount_project=mock.Mock(side_effect=mount),
                      needs_mount_upgrade=lambda *_: False)
        def reopen():
            checks.check_remount(module, 'test', self.point, PEER, self.source, 'saved')
        (self.point / 'reply.txt').write_text('stale')
        (self.point / 'window-probe').write_bytes(b'first-survivor')
        with self.assertRaisesRegex(ValueError, '最新内容'):
            reopen()
        with self.assertRaisesRegex(ValueError, '未释放'):
            reopen()
        module['mount_project'].assert_called_once()
        current.clear()
        (self.point / 'reply.txt').write_text('saved')
        reopen()
        current.clear()
        module['mount_project'] = lambda *args: current.update({self.point: ('fuse.sshfs', 'other')})
        with self.assertRaisesRegex(ValueError, '来源'):
            reopen()

    def test_delayed_exit_cannot_release_replacement_or_unverified_mount(self):
        with mock.patch.dict(os.environ, CVM_GRANT='e' * 64):
            fresh = ('fuse.sshfs', launcher.mount_source(self.point.name, PEER))
        with mock.patch('subprocess.run') as unmount, mock.patch.object(launcher, 'mounts') as table:
            for current in (fresh, ('fuse.sshfs', 'other'), None):
                table.return_value = {self.point: current}
                self.assertFalse(self.release())
            table.return_value = {self.point: self.source}
            with mock.patch.object(launcher, 'active_sessions', side_effect=PermissionError):
                self.assertFalse(self.release())
            table.side_effect = OSError('unavailable')
            self.assertFalse(self.release())
            unmount.assert_not_called()

    def test_busy_or_still_present_after_unmount_never_forces_or_reports_success(self):
        with mock.patch.object(launcher, 'mounts', return_value={self.point: self.source}), \
                mock.patch('subprocess.run') as unmount:
            unmount.side_effect = [subprocess.CompletedProcess([], 1), subprocess.CompletedProcess([], 0),
                                   subprocess.TimeoutExpired('unmount', 10)]
            for _ in range(3):
                self.assertFalse(self.release())
            self.assertEqual([call.args[0] for call in unmount.call_args_list],
                             [['/usr/bin/fusermount3', '-u', str(self.point)]] * 3)

    def test_exit_retries_short_maintenance_then_busy_without_holding_locks(self):
        fd = os.open(self.control, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        def paused(delay):
            if delay == .1:
                fcntl.flock(fd, fcntl.LOCK_UN)
            else:
                # Both the global directory and mount lock must be available.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
                with self.lock.open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        table = {self.point: self.source}
        with mock.patch('signal.alarm'), mock.patch('time.sleep', side_effect=paused) as sleep, \
                mock.patch.object(launcher, 'exited', return_value=True), \
                mock.patch.object(launcher, 'mounts', side_effect=[table, table, {}]), \
                mock.patch('subprocess.run', side_effect=[subprocess.CompletedProcess([], 1, stderr=b'target is busy'),
                                                         subprocess.CompletedProcess([], 0)]) as unmount:
            self.assertTrue(launcher.wait_for_exit(4, self.control, self.point, self.source, PEER))
            self.assertEqual(sleep.call_args_list, [mock.call(.1), mock.call(.2)])
            self.assertEqual([c.args[0] for c in unmount.call_args_list],
                             [['/usr/bin/fusermount3', '-u', str(self.point)]] * 2)

    def test_retry_rechecks_new_generation_sibling_and_unknown_status(self):
        original = {self.point: self.source}
        replacement = {self.point: ('fuse.sshfs', launcher.grant_source(self.point.name, PEER, b'f' * 64))}
        for busy, table in ((False, replacement), (True, original), (PermissionError(), original)):
            with self.subTest(busy=busy), mock.patch('signal.alarm'), mock.patch('time.sleep'), \
                    mock.patch.object(launcher, 'exited', return_value=True), \
                    mock.patch.object(launcher, 'mounts', side_effect=[original, table]), \
                    mock.patch.object(launcher, 'project_busy', side_effect=[False, busy]), \
                    mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1, stderr=b'busy')) as unmount:
                self.assertFalse(launcher.wait_for_exit(4, self.control, self.point, self.source, PEER))
                unmount.assert_called_once()

    def test_permanent_maintenance_contention_is_bounded_and_does_not_change_startup(self):
        with mock.patch('signal.alarm'), mock.patch('time.sleep'), \
                mock.patch.object(launcher, 'exited', return_value=True), \
                mock.patch.object(launcher, 'lock_startup', side_effect=BlockingIOError) as lock, \
                mock.patch.object(launcher, 'release_idle_mount') as release:
            self.assertFalse(launcher.wait_for_exit(4, self.control, self.point, self.source, PEER))
            self.assertEqual(lock.call_count, 6)
            release.assert_not_called()

    def test_no_pidfd_warns_without_changing_mount_or_cli(self):
        with mock.patch.object(os, 'pidfd_open', create=True, side_effect=PermissionError), \
                mock.patch('subprocess.run') as run, mock.patch('sys.stderr', new_callable=io.StringIO) as stderr:
            self.assertFalse(launcher.watch_exit(self.control, self.point, PEER))
            self.assertIn('sessions', stderr.getvalue())
            run.assert_not_called()

    def test_listener_carries_no_plain_grant_or_mac_directory_and_releases_fd(self):
        fd = os.open(os.devnull, os.O_RDONLY)
        with mock.patch.object(os, 'pidfd_open', create=True, return_value=fd), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertTrue(launcher.watch_exit(self.control, self.point, PEER))
            call = run.call_args
            self.assertNotIn(GRANT, str(call))
            self.assertNotIn(PROJECT, str(call))
            self.assertEqual(call.kwargs['pass_fds'], (fd,))
            self.assertTrue(call.kwargs['start_new_session'])
            self.assertEqual(set(call.kwargs['env']), {'PATH'})
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_empty_or_invalid_mountinfo_never_means_zero(self):
        for text in ('', 'invalid', '1 2 3:4 / / rw - fuse.sshfs'):
            with mock.patch.object(Path, 'read_text', return_value=text), self.assertRaises(OSError):
                launcher.mounts()

    def test_incomplete_live_registration_never_authorizes_unmount(self):
        proc = self.control / 'proc'
        folder = proc / '14'
        folder.mkdir(parents=True)
        records = self.control / 'session-pids'
        records.mkdir()
        marker = '14-' + '1' * 32
        (records / marker).touch()
        for extra in (None, '', 'MAC_PROJECT_DIR=/example/test/project'):
            if extra is not None:
                (folder / 'environ').write_bytes(('CVM_SESSION_ID=' + marker + chr(0) + extra).encode())
            with self.subTest(extra=extra), self.assertRaises(OSError):
                launcher.active_sessions(self.control, proc, peer=PEER, source=self.source[1])
        (folder / 'environ').unlink()
        (folder / 'stat').write_text('14 (cli (test)) Z 1 2')
        self.assertEqual(launcher.active_sessions(self.control, proc, peer=PEER, source=self.source[1]), [])

    def test_stale_mosh_session_remains_registered_but_does_not_block_new_generation(self):
        proc = self.control / 'proc'
        folder = proc / '19'
        folder.mkdir(parents=True)
        records = self.control / 'session-pids'
        records.mkdir()
        marker = '19-' + '1' * 32
        (records / marker).touch()
        for grants, busy in (([], True), ([GRANT], True), ([TICKET], True), ([launcher.tool_ticket(TICKET)], True),
                             ([launcher.tool_ticket('1' * 64 + '.' + 'a' * 32)], False), (['invalid'], True),
                             (['1' * 64, GRANT], True), (['1' * 64], False)):
            fields = ['CVM_SESSION_ID=' + marker, 'MAC_PROJECT_DIR=' + PROJECT,
                      'MAC_PROJECT_MOUNT=' + str(self.point)] + ['CVM_GRANT=' + grant for grant in grants]
            (folder / 'environ').write_bytes(chr(0).join(fields).encode())
            with self.subTest(busy=busy):
                self.assertEqual(launcher.active_sessions(self.control, proc, peer=PEER),
                                 [dict(pid=19, project=PROJECT)])
                self.assertEqual(bool(launcher.active_sessions(self.control, proc, peer=PEER,
                                                              source=self.source[1])), busy)
                row, = launcher.active_sessions(self.control, proc, peer=PEER, observed={self.point: self.source})
                expected = 'previous' if not busy else 'current' if grants == [launcher.tool_ticket(TICKET)] else 'unknown'
                self.assertEqual(row['state'], expected)
                row, = launcher.active_sessions(self.control, proc, peer=PEER, observed={})
                self.assertEqual(row['state'], 'missing')

    def test_denied_environ_only_allows_release_after_confirmed_exit(self):
        proc = self.control / 'proc'
        process = proc / '14'
        process.mkdir(parents=True)
        records = self.control / 'session-pids'
        records.mkdir()
        record = records / ('14-' + '1' * 32)
        record.touch()
        read = Path.read_bytes

        def denied(path):
            if path == process / 'environ':
                raise PermissionError('exiting process')
            return read(path)

        with mock.patch.object(Path, 'read_bytes', denied):
            for source in (None, self.source[1]):
                for state in ('S', 'R', 'D', 'T', '', 'Z', 'X'):
                    with self.subTest(state=state, checking_mount=bool(source)):
                        (process / 'stat').write_text('14 (test) Z ) ' + state + ' 1 2')
                        if state in ('Z', 'X'):
                            self.assertEqual(launcher.active_sessions(self.control, proc, peer=PEER, source=source), [])
                        else:
                            with self.assertRaises(OSError):
                                launcher.active_sessions(self.control, proc, peer=PEER, source=source)
                        self.assertTrue(record.exists())
            (process / 'stat').unlink()
            with self.assertRaises(OSError):
                launcher.active_sessions(self.control, proc, peer=PEER, source=self.source[1])
            process.rmdir()
            self.assertEqual(launcher.active_sessions(self.control, proc, peer=PEER, source=self.source[1]), [])

    def test_deep_receipt_comes_from_detached_waiter_after_unlock(self):
        path = self.control / 'probe.py'
        path.write_text((ROOT / 'scripts/vps/claude-mac.py').read_text() + r"""
if sys.platform != 'linux' and 'CVM_GRANT' in os.environ:
    reader, writer = os.pipe()
    os.pidfd_open = lambda pid: reader

def release_idle_mount(control, point, mount, peer, *, on_exit):
    assert on_exit and belongs_to(control, point, mount, peer)
    assert 'CVM_GRANT' not in os.environ
    (control / 'receipt').touch()
    return True
""")
        def mounts():
            return {} if (self.control / 'receipt').exists() else {self.point: self.source}

        with mock.patch.object(checks, 'LAUNCHER', str(path)):
            checks.check_exit_cleanup({'mounts': mounts}, self.control, self.point, self.source, PEER)
        self.assertTrue((self.control / 'receipt').is_file())

    def test_deep_must_observe_release_before_fallback(self):
        def check(table):
            checks.check_exit_cleanup({'mounts': table}, self.control, self.point, self.source, PEER)

        own = {self.point: self.source}
        with mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'released')) as run:
            check(mock.Mock(side_effect=[own, {}]))
            with self.assertRaisesRegex(ValueError, '未自动释放'):
                check(lambda: own)
            run.return_value = subprocess.CompletedProcess([], 0, b'')
            with self.assertRaisesRegex(ValueError, '未自动释放'):
                check(mock.Mock(side_effect=[own, {}]))
            with self.assertRaisesRegex(ValueError, '来源变化'):
                check(mock.Mock(side_effect=[own, {self.point: ('fuse.sshfs', 'other')}]))
            with self.assertRaisesRegex(ValueError, '已变化'):
                check(lambda: {})
            run.return_value = subprocess.CompletedProcess([], 1)
            with self.assertRaisesRegex(ValueError, '监听'):
                check(lambda: own)

    def test_two_exec_processes_release_only_after_last_exit(self):
        # Two real foreground processes exec a local CLI fixture. On macOS a
        # pipe closing at process exit stands in for Linux pidfd readiness.
        # Only the host mount table and fusermount are files in this fixture.
        path = self.control / 'launcher.py'
        path.write_text((ROOT / 'scripts/vps/claude-mac.py').read_text() + r"""
def mounts():
    return {Path(p): tuple(s) for p, s in json.loads(Path('table').read_text()).items()}

def unmount(argv, **kw):
    assert argv == ['/usr/bin/fusermount3', '-u', next(iter(map(str, mounts())))]
    assert not os.environ.get('CVM_GRANT')
    Path('table').write_text('{}')
    return subprocess.CompletedProcess(argv, 0)

if 'CVM_GRANT' not in os.environ:
    subprocess.run = unmount
    if sys.platform != 'linux':
        active_sessions.__defaults__ = (Path.cwd() / 'proc',)
    original = wait_for_exit
    def wait_for_exit(*args):
        original(*args)
        Path('done-' + str(os.getpid())).touch()
""")
        table = self.control / 'table'
        table.write_text(json.dumps({str(self.point): self.source}))
        program = """
import os, runpy, sys
from pathlib import Path
mod = runpy.run_path('launcher.py')
control = Path.cwd()
if sys.platform != 'linux':
    reader, writer = os.pipe()
    os.set_inheritable(writer, True)
    os.pidfd_open = lambda pid: reader
    mod['active_sessions'].__defaults__ = (control / 'proc',)
fd = mod['lock_startup'](control)
assert mod['watch_exit'](control, Path(sys.argv[1]), sys.argv[2])
env = mod['session_env']({}, '/empty', sys.argv[3], sys.argv[1])
mod['launch_session'].__globals__['private_projects'] = lambda _: None
mod['launch_session'](control, [sys.executable, '-c', sys.argv[4]], env, peer=sys.argv[2])
"""
        cli = """
import os, sys
from pathlib import Path
if sys.platform != 'linux':
    proc = Path('proc') / str(os.getpid())
    proc.mkdir(parents=True)
    fields = [key + '=' + os.environ[key] for key in ('CVM_SESSION_ID','MAC_PROJECT_DIR','MAC_PROJECT_MOUNT')]
    (proc / 'environ').write_bytes(chr(0).join(fields).encode())
print('ready', flush=True)
sys.stdin.read()
if sys.platform != 'linux':
    (proc / 'environ').unlink()
    proc.rmdir()
sys.exit(17)
"""

        def start():
            proc = subprocess.Popen([sys.executable, '-B', '-c', program, str(self.point), PEER, PROJECT, cli],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=self.control)
            self.addCleanup(stop, proc)
            self.assertEqual(proc.stdout.readline(), b'ready\n')
            return proc

        def stop(proc):
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)

        def completed(count):
            deadline = time.monotonic() + 5
            while len(list(self.control.glob('done-*'))) != count:
                if time.monotonic() > deadline:
                    self.fail('exit listener did not finish')
                time.sleep(0.02)

        first, second = start(), start()
        directory = os.open(self.control, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(directory)
        self.assertTrue(json.loads(table.read_text()))
        first.communicate(timeout=5)
        self.assertEqual(first.returncode, 17)
        completed(1)
        self.assertTrue(json.loads(table.read_text()))
        # A concurrent startup must finish registration before the last exit
        # can decide to release anything.
        with self.lock.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            second.kill()
            second.communicate(timeout=5)
            if sys.platform != 'linux':
                # Linux removes /proc/<pid> when the killed process is reaped.
                folder = self.control / 'proc' / str(second.pid)
                (folder / 'environ').unlink()
                folder.rmdir()
            self.assertTrue(json.loads(table.read_text()))
        completed(2)
        self.assertEqual(json.loads(table.read_text()), {})
