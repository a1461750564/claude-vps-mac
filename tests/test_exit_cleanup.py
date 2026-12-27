"""Exercise the exit waiter without mounting, invoking SSH or contacting a VPS."""
import fcntl
import io
import json
import os
from pathlib import Path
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

    def test_stale_mosh_session_counts_for_status_but_not_for_new_generation(self):
        proc = self.control / 'proc'
        folder = proc / '19'
        folder.mkdir(parents=True)
        records = self.control / 'session-pids'
        records.mkdir()
        marker = '19-' + '1' * 32
        (records / marker).touch()
        for grants, busy in (([], True), ([GRANT], True), (['invalid'], True),
                             (['1' * 64, GRANT], True), (['1' * 64], False)):
            fields = ['CVM_SESSION_ID=' + marker, 'MAC_PROJECT_DIR=' + PROJECT,
                      'MAC_PROJECT_MOUNT=' + str(self.point)] + ['CVM_GRANT=' + grant for grant in grants]
            (folder / 'environ').write_bytes(chr(0).join(fields).encode())
            with self.subTest(busy=busy):
                self.assertEqual(launcher.active_sessions(self.control, proc, peer=PEER),
                                 [dict(pid=19, project=PROJECT)])
                self.assertEqual(bool(launcher.active_sessions(self.control, proc, peer=PEER,
                                                              source=self.source[1])), busy)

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
