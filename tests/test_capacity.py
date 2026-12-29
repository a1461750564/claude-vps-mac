"""Resource advice uses only aggregate facts, never a limit on connecting Macs."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from helpers import load

checks = load('scripts/cvm_checks.py', 'capacity_checks')
launcher = load('scripts/vps/claude-mac.py', 'capacity_launcher')
bridge = load('scripts/vps/mac-project.py', 'capacity_bridge')
cvm = load('scripts/cvm', 'capacity_ui')


class Capacity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.proc = self.root / 'proc'
        self.control = self.root / 'control'
        self.control.mkdir()
        data = dict.fromkeys(['primary', 'secondary', 'mac-3', 'mac-11'], {'user': 'never-display'})
        (self.control / 'mac-connection.json').write_text(json.dumps(data))

    def register(self, peer, pid, peak):
        record = '%d-' % pid + 'a' * 32
        records = launcher.device_control(self.control, peer) / 'session-pids'
        records.mkdir(parents=True, exist_ok=True)
        (records / record).touch()
        process = self.proc / str(pid)
        process.mkdir(parents=True)
        (process / 'environ').write_bytes(b'CVM_SESSION_ID=' + record.encode() + b'\0MAC_PROJECT_DIR=/private/demo')
        (process / 'status').write_text('VmHWM: %d kB\n' % (peak * 1024))
        return process

    def report(self, available=3500, total=4096, cores=4, load=0.3):
        module = {'registered_processes': lambda control: launcher.registered_processes(control, self.proc)}
        with mock.patch.object(checks, 'resource_limits', return_value=(available, total, cores)), \
                mock.patch.object(checks, 'mosh_free', return_value=0), mock.patch('os.getloadavg', return_value=[load]):
            return checks.capacity(module, vars(bridge), self.control, [available, total])

    def test_peak_memory_cpu_and_idle_devices_are_separate(self):
        self.register('a-' + 'a' * 64, 81011, 300)
        self.register('m11-' + 'c' * 64, 81012, 400)
        self.register('m11-' + 'c' * 64, 81013, 600)
        old = self.register('b-' + 'b' * 64, 81014, 4000)
        (old / 'environ').write_bytes(b'CVM_SESSION_ID=reused')
        metrics = self.report()
        self.assertEqual((metrics['registered'], metrics['running'], metrics['sessions']), (4, 2, 3))
        self.assertEqual((metrics['peak'], metrics['extra']), (600, 2))
        self.assertEqual(self.report(cores=1)['extra'], 1)
        self.assertEqual(self.report(load=4)['extra'], 0)
        self.assertEqual(self.report(available=1600)['extra'], 0)
        for private in ('never-display', '/private/demo', '81011', 'm11-', 'control', 'proc/'):
            self.assertNotIn(private, str(metrics))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cvm.show_capacity(metrics)
        for label in ('5 个并发窗口', '4 台同时使用', '0/4', '私网 SSH'):
            self.assertIn(label, out.getvalue())

    def test_no_session_missing_metrics_or_busy_transition_never_extrapolate(self):
        self.assertIsNone(self.report()['extra'])
        self.assertEqual(self.report(available=128)['extra'], 0)
        process = self.register('b-' + 'a' * 64, 81011, 400)
        (process / 'status').unlink()
        self.assertNotIn('extra', self.report())
        (process / 'environ').unlink()
        self.assertNotIn('sessions', self.report())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            report = dict(memory=[3000, 4000], sessions=[dict(pid=123, project='example', state='previous')],
                          mounts=dict(total=1, unmatched=0, missing=0),
                          capacity=dict(mosh_free=4, extra=3, cores=4, load=0, available=3000,
                                        sessions=1, running=1, peak=100, registered=3))
            cvm.show_sessions(report)
        self.assertIn('暂不估算', out.getvalue())
        self.assertNotIn('增至', out.getvalue())

    def test_parent_cgroup_and_affinity_bound_host_resources(self):
        (self.proc / 'self').mkdir(parents=True)
        (self.proc / 'self/cgroup').write_text('0::/pool/user\n')
        group = self.root / 'cgroup'
        (group / 'pool/user').mkdir(parents=True)
        (group / 'cgroup.controllers').touch()
        for path, cpu, total, used in [('pool', '50000 100000', 2048, 1900), ('pool/user', 'max 100000', 1024, 100)]:
            (group / path / 'cpu.max').write_text(cpu)
            (group / path / 'memory.max').write_text(str(total * 1048576))
            (group / path / 'memory.current').write_text(str(used * 1048576))
        with mock.patch.object(os, 'sched_getaffinity', create=True, return_value={1, 2}):
            self.assertEqual(checks.resource_limits([6000, 8000], self.proc, group), (148, 1024, .5))
            (group / 'pool/cpu.max').write_text('800000 100000')
            self.assertEqual(checks.resource_limits([80, 8000], self.proc, group), (80, 1024, 2))

    def test_mosh_ports_count_distinct_numbers_and_fail_closed(self):
        with mock.patch('shutil.which', return_value='server'), mock.patch('subprocess.run') as run:
            run.return_value.stdout = 'UNCONN 0 0 0.0.0.0:60001 *:*\nUNCONN 0 0 [::]:60001 *:*\n'
            self.assertEqual(checks.mosh_free(), 3)
            run.return_value.stdout = 'unknown'
            self.assertIsNone(checks.mosh_free())
            run.side_effect = subprocess.TimeoutExpired('ss', 3)
            self.assertIsNone(checks.mosh_free())

    def test_deep_detects_sshfs_spawn_in_first_terminal(self):
        checks.check_mount_launch(vars(launcher))
        with self.assertRaisesRegex(ValueError, '首个终端'):
            checks.check_mount_launch({'run_mount': lambda argv, env: subprocess.run(
                argv, text=True, capture_output=True, env=env)})

    @unittest.skipUnless(sys.platform.startswith('linux'), 'needs Linux /proc')
    def test_real_session_record_counts_only_until_process_exits(self):
        folder = launcher.device_control(self.control, 'm11-' + 'a' * 64) / 'session-pids'
        folder.mkdir(parents=True)
        code = """import os,sys
marker = str(os.getpid()) + '-' + 'a' * 32
os.execve(sys.executable, [sys.executable, '-I', '-S', '-c',
    'import sys;print("ready",flush=True);sys.stdin.read()'], {'CVM_SESSION_ID': marker})
"""
        with subprocess.Popen([sys.executable, '-I', '-S', '-c', code], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True) as child:
            self.assertEqual(child.stdout.readline(), 'ready\n')
            (folder / (str(child.pid) + '-' + 'a' * 32)).touch()
            with mock.patch.object(checks, 'resource_limits', return_value=(3072, 4096, 4)), \
                    mock.patch.object(checks, 'mosh_free', return_value=4):
                metrics = checks.capacity(vars(launcher), vars(bridge), self.control, [3072, 4096])
                self.assertEqual((metrics['running'], metrics['sessions']), (1, 1))
                self.assertGreater(metrics['peak'], 0)
                child.communicate(timeout=5)
                self.assertEqual(child.returncode, 0)
                metrics = checks.capacity(vars(launcher), vars(bridge), self.control, [3072, 4096])
                self.assertEqual((metrics['running'], metrics['sessions']), (0, 0))

    def test_symlink_or_unreadable_record_blocks_enrollment(self):
        (self.control / 'devices').symlink_to(self.root)
        with self.assertRaises(OSError):
            launcher.registered_processes(self.control, self.proc)
