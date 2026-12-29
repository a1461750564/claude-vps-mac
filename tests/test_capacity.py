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

    def report(self, available=3500, total=4096, cores=4, load=0.3, sample_seconds=0):
        module = {'registered_processes': lambda control: launcher.registered_processes(control, self.proc)}
        with mock.patch.object(checks, 'resource_limits', return_value=(available, total, cores)), \
                mock.patch.object(checks, 'mosh_free', return_value=0), mock.patch('os.getloadavg', return_value=[load]):
            return checks.capacity(module, vars(bridge), self.control, [available, total], sample_seconds=sample_seconds)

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
        self.assertEqual(self.report(available=1000)['extra'], 0)
        self.assertIsNone(self.report(available=1332)['extra'])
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

    def process(self, pid, parent=1, rss=128, ticks=0, birth=21, children=''):
        root = self.proc / str(pid)
        # A worker thread, not the leader, owns this child. comm can contain ") ".
        task = root / 'task' / str(pid + 1)
        task.mkdir(parents=True, exist_ok=True)
        (task / 'children').write_text(children)
        fields = ['S', str(parent)] + ['0'] * 20
        fields[11], fields[19], fields[21] = str(ticks), str(birth), str(rss * 1048576 // os.sysconf('SC_PAGE_SIZE'))
        (root / 'stat').write_text(str(pid) + ' (private ) name) ' + ' '.join(fields))

    def sampled(self, update=None, swap=0):
        with mock.patch('time.monotonic', side_effect=[0, 0, 1, 2]), \
                mock.patch('time.sleep', side_effect=update), \
                mock.patch.object(checks, 'swap_counts', side_effect=[(0, 7), (0, 7 + swap)]):
            return self.report(sample_seconds=2)

    def test_load_tracks_short_jobs_memory_and_cpu_without_exporting_process_details(self):
        for pid in (81011, 81012):
            self.register('a-' + 'a' * 64, pid, 250)
            self.process(pid)
        changes = iter([True, False])

        def advance(_):
            if next(changes):
                self.process(81011, children='81013 81013 81014 81015')
                self.process(81013, parent=81011, rss=512, children='81016')
                self.process(81016, parent=81013, rss=128)
                self.process(81014, parent=1, rss=900)  # reparented
                # 81015 exited before stat
            else:
                self.process(81011, ticks=os.sysconf('SC_CLK_TCK'))

        metrics = self.sampled(advance)
        sample = metrics['sample']
        self.assertEqual((sample['state'], sample['busy'], sample['quiet'], sample['cpu']), ('ok', 1, 1, .5))
        self.assertTrue(sample['transient'])
        self.assertEqual((sample['children'], sample['peak_mib']), (2, 768))
        self.assertEqual((metrics['reserve'], metrics['budget'], metrics['extra']), (820, 1152, 2))
        for private in ('81011', '81016', 'name', 'private', 'never-display', str(self.root)):
            self.assertNotIn(private, json.dumps(metrics))

    def test_sample_preserves_floor_on_idle_and_uses_swap_and_memory_low_watermark(self):
        self.register('a-' + 'a' * 64, 81011, 120)
        self.process(81011, rss=100)
        self.assertEqual(self.sampled()['budget'], 512)
        self.assertEqual(self.sampled(lambda _: self.process(81011, ticks=8 * os.sysconf('SC_CLK_TCK')))['extra'], 0)
        self.assertEqual(self.sampled(swap=4)['extra'], 0)
        with mock.patch.object(checks, 'resource_limits', side_effect=[(m, 4096, 4) for m in (3500, 950, 3300)]), \
                mock.patch('time.monotonic', side_effect=[0, 0, 1, 2]), mock.patch('time.sleep'), \
                mock.patch.object(checks, 'swap_counts', return_value=(8, 3)), mock.patch.object(checks, 'mosh_free'), \
                mock.patch('os.getloadavg', return_value=[.3]):
            def registry(root):
                return launcher.registered_processes(root, self.proc)
            metrics = checks.capacity(dict(registered_processes=registry), vars(bridge), self.control, [], sample_seconds=2)
            self.assertEqual((metrics['sample']['min_available'], metrics['extra']), (950, 0))

    def test_changed_or_incomplete_sample_does_not_keep_a_stale_estimate(self):
        root = self.register('a-' + 'a' * 64, 81011, 120)
        self.process(81011)
        for update, state in ((lambda _: self.process(81011, birth=78), 'changed'),
                              (lambda _: (root / 'task/81012/children').unlink(), 'unavailable'),
                              (lambda _: (root / 'environ').write_bytes(b'changed'), 'changed')):
            self.process(81011)
            metrics = self.sampled(update)
            self.assertEqual(metrics['sample']['state'], state)
            self.assertNotIn('extra', metrics)
        with mock.patch.object(checks, 'sample_load') as sample:
            self.assertNotIn('sample', self.report())
            for seconds in (-1, True, 1, 30.5, 31, '5'):
                with self.assertRaises(ValueError):
                    self.report(sample_seconds=seconds)
            sample.assert_not_called()

    def test_sample_rechecks_mounts_and_returns_latest_view_without_capacity_advice(self):
        point = self.control / 'projects' / ('a' * 64)
        module = dict(mounts=mock.Mock(side_effect=[{}, {point: 'new'}]), belongs_to=lambda *_: True,
                      active_sessions=lambda *a, **k: [])
        client = dict(registration=lambda: ('', '', 'peer'))
        metrics = dict(extra=1, sample=dict(state='ok'))
        with mock.patch.object(checks, 'verified', return_value=True), \
                mock.patch('runpy.run_path', side_effect=[module, client]), \
                mock.patch.object(checks, 'capacity', return_value=metrics) as capacity:
            report = checks.session_report({}, sample_seconds=2)
            self.assertEqual(capacity.call_args.kwargs['sample_seconds'], 2)
            self.assertEqual(report['mounts'], dict(total=1, unmatched=1, missing=0))
            self.assertEqual(report['capacity']['sample']['state'], 'changed')
            self.assertNotIn('extra', report['capacity'])

    def test_health_checks_only_distinct_local_live_points_and_rejects_stale_results(self):
        points = {self.root / str(i): ('fuse.sshfs', str(i)) for i in range(22)}
        active = set(list(points)[:-1])
        failure = self.root / '0'
        probe = mock.Mock(side_effect=lambda p: 'details must remain private' if p == failure else None)
        launcher = dict(probe_mount=probe, mounts=lambda: points)
        self.assertEqual(checks.mount_health(launcher, points, active), dict(state='failed', checked=21, failed=1))
        self.assertEqual({c.args[0] for c in probe.call_args_list}, active)
        launcher['mounts'] = lambda: {}
        self.assertEqual(checks.mount_health(launcher, points, active), {'state': 'changed'})
        with mock.patch('time.monotonic', side_effect=[1, 18]):
            self.assertEqual(checks.mount_health(launcher, points, {failure}), {'state': 'unverified'})
        self.assertFalse(checks.mount_health(launcher, points, set()))

    def test_status_health_failure_withholds_capacity_without_exposing_error_details(self):
        key = self.control / 'project'
        launcher = dict(mounts=lambda: {key: 'mount'}, belongs_to=lambda *_: True, project_mount=lambda *_: key,
                        active_sessions=lambda *a, **kw: [dict(state='current', project='test', pid=42, window='w')],
                        probe_mount=mock.Mock(return_value='private-host'))
        bridge = dict(registration=lambda: ('', '', 'peer'))
        with mock.patch.object(checks, 'verified', return_value=True), \
                mock.patch('runpy.run_path', side_effect=[launcher, bridge] * 2), \
                mock.patch.object(checks, 'capacity', side_effect=lambda *a, **kw: dict(extra=2, mosh_free=3)):
            passive = checks.session_report({})
            launcher['probe_mount'].assert_not_called()
            self.assertEqual(passive['capacity']['extra'], 2)
            report = checks.session_report({}, probe=True)
        launcher['probe_mount'].assert_called_once_with(key)
        self.assertNotIn('extra', report['capacity'])
        self.assertNotIn('private-host', str(report))
        with contextlib.redirect_stdout(io.StringIO()) as output, \
                mock.patch.object(cvm, 'live_windows', return_value={('test', 'w')}):
            self.assertFalse(cvm.show_sessions(report))
        self.assertIn('先核对文件', output.getvalue())

    def test_sample_cli_is_opt_in_and_bounded(self):
        with mock.patch.object(cvm, 'sessions', return_value=0) as lookup, contextlib.redirect_stderr(io.StringIO()):
            for args, expected in (([], ()), (['--sample'], (10,)), (['--sample', '30'], (30,))):
                self.assertEqual(cvm.main(['sessions'] + args), 0)
                self.assertEqual(lookup.call_args.args, expected)
            for bad in ('0', '1', '31', '3.7', '-5', 'bad'):
                self.assertEqual(cvm.main(['sessions', '--sample', bad]), 1)
            self.assertEqual(lookup.call_count, 3)

    def test_swap_counters_are_kib_not_pages(self):
        path = self.root / 'vmstat'
        path.write_text('pageoutrun 10\npswpin 3\npswpout 17\n')
        with mock.patch('os.sysconf', return_value=4096):
            self.assertEqual(checks.swap_counts(path), (12, 68))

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
                observed = checks.capacity(vars(launcher), vars(bridge), self.control, [3072, 4096], sample_seconds=2)
                self.assertEqual(observed['sample']['state'], 'ok')
                self.assertGreater(observed['sample']['peak_mib'], 0)
                child.communicate(timeout=5)
                self.assertEqual(child.returncode, 0)
                metrics = checks.capacity(vars(launcher), vars(bridge), self.control, [3072, 4096])
                self.assertEqual((metrics['running'], metrics['sessions']), (0, 0))

    def test_symlink_or_unreadable_record_blocks_enrollment(self):
        (self.control / 'devices').symlink_to(self.root)
        with self.assertRaises(OSError):
            launcher.registered_processes(self.control, self.proc)
