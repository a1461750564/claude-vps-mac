import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from helpers import ROOT, load

cvm = load('scripts/cvm', 'cvm')
ENV = dict(TZ='America/Los_Angeles', LANG='en_US.UTF-8', LC_ALL='en_US.UTF-8', LANGUAGE='en_US:en')


def entry(path, data=b'v1', mode=0o700):
    return {'path': str(path), 'owner': None, 'mode': mode, 'data': base64.b64encode(data).decode()}


class Apply(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(os.path.realpath(temporary.name))
        self.state = self.root / 'state'
        self.target = self.root / 'home/.local/libexec/claude-mac/git'

    def apply(self, files, dry_run=False, adopt=False):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cvm.apply({'state': str(self.state), 'commit': 'c1', 'dry_run': dry_run,
                              'adopt': adopt, 'files': files})
        return code, output.getvalue()

    def backups(self):
        return [path.read_bytes() for path in sorted((self.state / 'backups').rglob('*')) if path.is_file()]

    def test_fresh_install_creates_parents_and_records_a_manifest(self):
        code, output = self.apply([entry(self.target)])
        self.assertEqual(code, 0)
        self.assertIn('new', output)
        self.assertEqual(self.target.read_bytes(), b'v1')
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.root / 'home/.local/libexec').stat().st_mode), 0o700)
        manifest = json.loads((self.state / 'manifest.json').read_text())
        self.assertEqual(manifest['commit'], 'c1')
        self.assertEqual(manifest['files'][str(self.target)], hashlib.sha256(b'v1').hexdigest())
        self.assertEqual(self.backups(), [])

    def test_rerun_changes_nothing(self):
        self.apply([entry(self.target)])
        code, output = self.apply([entry(self.target)])
        self.assertEqual((code, output.split()[0]), (0, 'same'))
        self.assertEqual(self.backups(), [])

    def test_repository_update_backs_up_the_installed_version(self):
        self.apply([entry(self.target)])
        code, output = self.apply([entry(self.target, b'v2')])
        self.assertEqual((code, output.split()[0]), (0, 'update'))
        self.assertEqual((self.target.read_bytes(), self.backups()), (b'v2', [b'v1']))
        self.apply([entry(self.target, b'v3')])
        self.assertEqual((self.target.read_bytes(), self.backups()), (b'v3', [b'v1', b'v2']))

    def test_local_edits_are_kept_until_adopted(self):
        self.apply([entry(self.target)])
        self.target.write_bytes(b'edited on the server')
        code, output = self.apply([entry(self.target, b'v2')])
        self.assertEqual((code, output.split()[0]), (3, 'modified'))
        self.assertEqual(self.target.read_bytes(), b'edited on the server')
        self.assertEqual(self.apply([entry(self.target, b'v2')], adopt=True)[0], 0)
        self.assertEqual((self.target.read_bytes(), self.backups()), (b'v2', [b'edited on the server']))

    def test_files_cvm_never_installed_need_adopt(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b'original deployment')
        self.assertEqual(self.apply([entry(self.target)])[0], 3)
        self.assertEqual(self.apply([entry(self.target)], dry_run=True, adopt=True)[0], 0)
        self.assertEqual(self.target.read_bytes(), b'original deployment')
        self.assertFalse(self.state.exists())
        self.assertEqual(self.apply([entry(self.target)], adopt=True)[0], 0)
        self.assertEqual((self.target.read_bytes(), self.backups()), (b'v1', [b'original deployment']))

    def test_a_mode_difference_alone_is_fixed_without_adopt(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b'v1')
        self.target.chmod(0o755)
        code, output = self.apply([entry(self.target)])
        self.assertEqual((code, output.split()[0]), (0, 'update'))
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o700)

    def test_links(self):
        link = self.root / 'bin/claude-ssh'
        self.assertEqual(self.apply([{'path': str(link), 'link': 'claude'}])[0], 0)
        self.assertEqual(os.readlink(link), 'claude')
        self.assertEqual(self.apply([{'path': str(link), 'link': 'claude'}])[1].split()[0], 'same')
        link.unlink()
        link.write_text('a copy, not a link')
        # cvm installed the link, so a file in its place is a local change.
        self.assertEqual(self.apply([{'path': str(link), 'link': 'claude'}])[1].split()[0], 'modified')

    def test_dry_run_writes_nothing(self):
        code, output = self.apply([entry(self.target)], dry_run=True)
        self.assertEqual(code, 0)
        self.assertFalse(self.target.exists() or self.state.exists())

    def test_runs_as_python_c_without_its_own_file(self):
        argv = shlex.split(cvm.remote_command('apply'))
        self.assertEqual(argv[1:3] + argv[4:], ['-I', '-c', 'apply'])
        self.assertEqual(argv[3], (ROOT / 'scripts/cvm_files.py').read_text())
        argv[3] = argv[3].replace("Path('/home/claude/claude-vps-mac')", "Path('control')")
        payload = {'state': str(self.state), 'commit': 'c1', 'dry_run': False, 'adopt': False, 'initial_registration': True,
                   'files': [entry(self.target)]}
        result = subprocess.run([sys.executable] + argv[1:], input=json.dumps(payload), capture_output=True,
                                text=True, timeout=30, cwd=str(self.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.target.read_bytes(), b'v1')


class Payload(unittest.TestCase):
    def test_vps_payload_carries_repository_bytes_owners_and_modes(self):
        payload = cvm.payload('vps', True, False)
        self.assertEqual((payload['state'], payload['dry_run'], payload['adopt']), ('/var/lib/claude-vps-mac', True, False))
        for (source, dest, owner, mode), item in zip(cvm.VPS_FILES, payload['files']):
            with self.subTest(dest=dest):
                self.assertEqual((item['path'], item['owner'], item['mode']), (dest, owner, mode))
                self.assertEqual(base64.b64decode(item['data']), (ROOT / source).read_bytes())

    def test_mac_payload_expands_home_and_adds_the_links(self):
        with mock.patch.dict(os.environ, {'HOME': '/Users/example'}):
            payload = cvm.payload('mac', False, False)
        self.assertEqual([item['path'] for item in payload['files']],
                         ['/Users/example/.local/bin/claude', '/Users/example/.local/bin/claude-ssh', '/Users/example/.local/bin/claude-mosh'])
        self.assertEqual(payload['state'], '/Users/example/.local/state/claude-vps-mac')


def healthy(repository):
    routed = json.dumps({'hookSpecificOutput': {'permissionDecision': 'ask',
                         'updatedInput': {'command': "/home/claude/.local/bin/mac-run 'uname -s'"}}})
    return {
        'files': {path: {'sha': sha, 'owner': owner, 'mode': mode} for path, (sha, owner, mode) in repository.items()},
        'manifest': {'commit': 'installed', 'installed_at': '20261212T090000Z',
                     'files': {path: info[0] for path, info in repository.items()}},
        'cli': [0, '2.1.296 (Claude Code)', ''],
        'mac': [0, 'host: m\nsystem: Darwin\nuser: example\nscope: ' + cvm.digest(os.fsencode(ROOT)) +
                '\npeer: ' + 'a' * 64, ''],
        'hook': [[0, routed, ''], [0, '', '']],
        'mac_tools': [0, 'git version 2.39.5\nripgrep 15.2.0', ''],
        'routing': [0, 'Bash|Monitor onFailure=block', ''], 'git': [0, 'git version 2.39.5', ''],
        'rg': [0, 'ripgrep 13.0.0', ''],
        'services': {'tailscaled': 'active', 'ssh': 'active'},
        'mosh_server': True, 'mosh': [0, 'UNCONN 0 0 100.101.1.2:60001 0.0.0.0:*', ''],
    }


class Evaluate(unittest.TestCase):
    repository = {dest: (cvm.digest(dest.encode()), owner, mode) for _, dest, owner, mode in cvm.VPS_FILES}

    def levels(self, report, last=None):
        return {name: level for level, name, _ in cvm.evaluate(report, self.repository, last)}

    def test_a_healthy_deployment_is_all_ok(self):
        levels = self.levels(healthy(self.repository), last='2.1.296 (Claude Code)')
        self.assertEqual(set(levels.values()), {'OK'}, levels)

    def test_mosh_duplicate_addresses_use_one_port_and_unknown_output_warns(self):
        report = healthy(self.repository)
        report['mosh'][1] = '\n'.join([report['mosh'][1]] * 4)
        self.assertIn(('OK', 'Mosh 端口', '1/4 占用'), cvm.evaluate(report, self.repository, None))
        report['mosh'][1] = 'invalid record'
        self.assertEqual(self.levels(report)['Mosh 端口'], 'WARN')

    def test_ambiguous_peer_and_unavailable_mosh_diagnostics(self):
        report = healthy(self.repository)
        report['mac'][1] += '\npeer: ' + 'b' * 64
        self.assertEqual(self.levels(report)['VPS → Mac'], 'FAIL')
        report['mosh_server'] = False
        report['mosh'] = [1, '', 'ss failed']
        self.assertEqual(self.levels(report)['VPS Mosh'], 'WARN')
        self.assertEqual(self.levels(report)['Mosh 端口'], 'WARN')

    def test_vps_rg_does_not_hide_a_missing_mac_rg(self):
        report = healthy(self.repository)
        report['mac_tools'] = [127, 'git version 2.39.5', '/bin/bash: rg: command not found']
        rows = {name: (level, detail) for level, name, detail in cvm.evaluate(report, self.repository, None)}
        self.assertEqual(rows['rg 包装'][0], 'OK')
        self.assertEqual(rows['Mac 回连 Git/rg'], ('FAIL', '/bin/bash: rg: command not found'))

    def test_unprotected_hook_or_invalid_rewrite_fails_doctor(self):
        report = healthy(self.repository)
        report['routing'] = [1, '', 'onFailure must block']
        report['hook'][0][1] = report['hook'][0][1].replace('uname -s', 'true')
        levels = self.levels(report)
        self.assertEqual(levels['hook 注册'], 'FAIL')
        self.assertEqual(levels['Bash 路由 hook'], 'FAIL')

    def test_problems_are_reported(self):
        report = healthy(self.repository)
        report['files']['/usr/local/bin/mac-project']['sha'] = 'old'
        report['files']['/home/claude/.local/bin/mac-run']['mode'] = 0o755
        del report['files']['/home/claude/.local/libexec/claude-mac/git']
        report['files']['/home/claude/.local/libexec/claude-mac/git'] = None
        report['mac'] = [255, '', 'ssh: connect timed out']
        report['hook'][0] = [0, '', '']
        report['mosh'][1] += '\nUNCONN 0 0 0.0.0.0:60002 0.0.0.0:*'
        report['manifest'] = None
        levels = self.levels(report, last='2.1.200 (Claude Code)')
        expected = {'/usr/local/bin/mac-project': 'FAIL', '/home/claude/.local/bin/mac-run': 'WARN',
                    '/home/claude/.local/libexec/claude-mac/git': 'FAIL', 'VPS → Mac': 'FAIL',
                    'Bash 路由 hook': 'FAIL', 'Mosh 端口': 'WARN', 'VPS 安装记录': 'WARN', 'CLI 版本变化': 'WARN'}
        self.assertEqual({name: levels[name] for name in expected}, expected)


class Main(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(cvm, 'project_account', return_value=(mock.Mock(pw_name='example'), ROOT))
        self.account = patch.start()
        self.addCleanup(patch.stop)

    def test_deep_releases_only_the_second_lease_on_vps_request(self):
        live, closed = ['a' * 64 + '.' + c * 32 for c in 'bc']
        held = []
        released = threading.Event()

        @contextlib.contextmanager
        def lease(project, *, temporary, window):
            self.assertTrue(temporary and window)
            held.append(closed if held else live)
            try:
                yield held[-1]
            finally:
                if held.pop() == closed:
                    released.set()

        def send(*args, **kwargs):
            self.assertEqual(held, [live, closed])
            data = json.loads(kwargs['input'])
            self.assertEqual(data['_grant'], live)
            self.assertEqual(data['closed_window'], hashlib.sha256(closed.encode()).hexdigest())
            self.assertNotIn(closed, kwargs['input'])
            (Path(data['project']) / 'close-window').touch()
            self.assertTrue(released.wait(3))
            self.assertEqual(held, [live])

        with tempfile.TemporaryDirectory() as root, mock.patch.object(cvm, 'launcher_module') as module, \
                mock.patch('subprocess.run', side_effect=send):
            module.return_value.lease.side_effect = lease
            cvm.vps(('alias', '100.64.1.2', 'host'), 'deep', {'project': root}, True)
        self.assertEqual(held, [])

    def test_setup_only_grants_an_empty_sample_for_callback_steps(self):
        config = ('alias', '100.64.1.2', 'host')
        granted = []

        @contextlib.contextmanager
        def lease(path, *, temporary):
            self.assertTrue(temporary)
            sample = Path(path)
            self.assertFalse(sample.is_relative_to(ROOT))
            self.assertEqual(stat.S_IMODE(sample.stat().st_mode), 0o700)
            self.assertEqual(list(sample.iterdir()), [])
            granted.append(sample)
            yield 'a' * 64

        with mock.patch.object(cvm, 'launcher_module') as module, mock.patch('subprocess.run') as run:
            module.return_value.lease.side_effect = lease
            for step in ('access', 'peer', 'add-plan', 'add-mac', 'prepare', 'configure', 'auth', 'plan'):
                cvm.vps(config, 'setup', {'action': step}, True)
                sent = json.loads(run.call_args.kwargs['input'])
                if step in ('auth', 'plan'):
                    self.assertNotIn('_grant', sent)
                else:
                    self.assertEqual(sent['_grant'], 'a' * 64)
                    self.assertEqual(sent['project'], str(granted[-1]))
                    self.assertFalse(granted[-1].exists())
        self.assertEqual(len(granted), 6)

    def test_mac_preview_works_before_configuration_and_never_replaces_native_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            config = home / 'missing.json'
            native = home / '.local/bin/claude'
            env = dict(os.environ, HOME=str(home), CLAUDE_MAC_CONFIG=str(config))

            def preview(*options):
                return subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/cvm'),
                                       'install', 'mac', '--dry-run', *options],
                                      capture_output=True, text=True, env=env, cwd=home, timeout=10)

            first = preview()
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertIn('new', first.stdout)
            self.assertFalse(native.parent.exists())
            native.parent.mkdir(parents=True)
            native.symlink_to('local-cli')
            native.with_name('local-cli').write_text('native')
            conflict = preview()
            self.assertEqual(conflict.returncode, 3)
            self.assertIn('unmanaged', conflict.stdout)
            self.assertEqual(preview('--adopt').returncode, 0)
            with mock.patch.dict(os.environ, env), self.assertRaisesRegex(SystemExit, 'missing.json'):
                cvm.main(['install', 'mac', '--adopt'])
            self.assertEqual(os.readlink(native), 'local-cli')
            self.assertEqual(native.read_text(), 'native')
            self.assertFalse((home / '.local/state').exists())
            self.assertFalse(config.exists())

    def test_environment_drift_blocks_entry_and_invalidates_deep_result(self):
        repository = {dest: (cvm.digest((ROOT / src).read_bytes()), owner, mode)
                      for src, dest, owner, mode in cvm.VPS_FILES}
        report = healthy(repository)
        config = ('alias', '100.64.1.2', 'host', True, 'daily')
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, HOME=directory), \
                mock.patch.object(cvm, 'check_directory', return_value=contextlib.nullcontext(directory)), \
                mock.patch.object(cvm, 'launcher_module') as module, contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(out), mock.patch.object(cvm, 'vps') as remote, \
                mock.patch.object(cvm, 'run', return_value=report['cli']) as run, \
                mock.patch.object(cvm, 'deep_check') as deep:
            report['mac'][1] = report['mac'][1].replace(cvm.digest(os.fsencode(ROOT)), cvm.digest(os.fsencode(directory)))
            module.return_value.load_config.return_value = config
            module.return_value.check_login.return_value = ('OK', 'daily')
            module.return_value.route_status.return_value = ('OK', 'utun1')
            deep.return_value = dict(sandbox=True, vps_limits_off=True, symlinks=True, redaction=True,
                                     mixed_output=True, mac_output=True, bypass=True, tools=True, protected_files=True)
            data = cvm.payload('mac', False, False)
            self.assertEqual(cvm.apply(data), 0)
            report['manifest']['commit'] = 'different-docs-label'
            record = Path(data['state']) / 'doctor.json'
            probe = subprocess.CompletedProcess([], 0, json.dumps(report), '')
            ok = subprocess.CompletedProcess([], 0, json.dumps(dict(ENV, pidfd=True)), '')
            unsupported = subprocess.CompletedProcess([], 0, json.dumps(dict(ENV, pidfd=False)), '')
            for incomplete in (unsupported, subprocess.CompletedProcess([], 0, json.dumps(ENV), '')):
                remote.side_effect = [probe, incomplete]
                self.assertEqual(cvm.main(['doctor', '--deep']), 1)
                self.assertIn('退出监听', out.getvalue())
                run.assert_not_called()
                deep.assert_not_called()
            wrong = subprocess.CompletedProcess([], 1, '', 'settings.json 中缺少 TZ')
            remote.side_effect = [probe, wrong]
            self.assertEqual(cvm.main(['doctor']), 1)
            self.assertIn('缺少 TZ', out.getvalue())
            run.assert_not_called()
            deep.assert_not_called()
            self.assertFalse(record.exists())
            remote.side_effect = [probe, unsupported]
            self.assertEqual(cvm.main(['doctor']), 1, out.getvalue())
            self.assertIn('FAIL  VPS 退出监听', out.getvalue())
            run.reset_mock()
            manifest = report['manifest']
            wrong_scope = dict(report, mac=[0, report['mac'][1].replace('scope: ', 'scope: wrong-'), ''])
            remote.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(wrong_scope), ''), ok]
            self.assertEqual(cvm.main(['doctor', '--deep']), 1)
            self.assertIn('受限回连', out.getvalue())
            run.assert_not_called()
            deep.assert_not_called()
            after = dict(manifest, pending=None, files=dict.fromkeys(manifest['files'], '正常'),
                         matches_repository=True, repository_changes=[], unavailable_versions={},
                         manifest_digest=cvm.digest(json.dumps(manifest, sort_keys=True).encode()))
            remote.side_effect = [probe, ok, ok, subprocess.CompletedProcess([], 0, json.dumps(after), '')]
            self.assertEqual(cvm.main(['doctor', '--deep']), 0, out.getvalue())
            self.assertIn('无需重复部署', out.getvalue())
            self.assertEqual(run.call_args.kwargs['cwd'], directory)
            self.assertIn('deep_at', cvm.load_json(record))
            self.assertEqual(cvm.load_json(record)['deep_privacy'], deep.return_value)
            self.assertIn('动态目录沙箱', out.getvalue())
            self.assertIn('bypassPermissions', out.getvalue())
            self.assertNotIn(ENV['TZ'], record.read_text())
            remote.side_effect = [probe, unsupported]
            position = out.tell()
            self.assertEqual(cvm.main(['doctor']), 1, out.getvalue())
            self.assertNotIn('上次深度体检通过', out.getvalue()[position:])
            self.assertIn('FAIL  VPS 退出监听', out.getvalue()[position:])
            changed = subprocess.CompletedProcess([], 0, json.dumps(dict(ENV, TZ='America/New_York')), '')
            remote.side_effect = [probe, ok, changed]
            self.assertEqual(cvm.main(['doctor', '--deep']), 1)
            self.assertIn('体检期间 VPS', out.getvalue())
            self.assertNotIn('deep_at', cvm.load_json(record))
            self.assertNotIn('deep_privacy', cvm.load_json(record))
            after['pending'] = 'upgrade other'
            remote.side_effect = [probe, ok, ok, subprocess.CompletedProcess([], 0, json.dumps(after), '')]
            self.assertEqual(cvm.main(['doctor', '--deep']), 1)
            self.assertIn('体检期间安装文件', out.getvalue())
            self.assertNotIn('deep_at', cvm.load_json(record))

    def test_deep_checks_both_complete_manifests_owners_modes_and_links_before_entry(self):
        repository = {dest: (cvm.digest((ROOT / src).read_bytes()), owner, mode)
                      for src, dest, owner, mode in cvm.VPS_FILES}
        for case in ('missing', 'partial', 'stale', 'no timestamp', 'VPS mode', 'VPS owner',
                     'Mac mode', 'missing link', 'wrong link', 'legacy matcher'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory, \
                    mock.patch.dict(os.environ, HOME=directory), mock.patch.object(cvm, 'launcher_module') as module, \
                    contextlib.redirect_stdout(io.StringIO()) as out, mock.patch.object(cvm, 'vps') as remote, \
                    mock.patch.object(cvm, 'run') as run, mock.patch.object(cvm, 'deep_check') as deep:
                module.return_value.load_config.return_value = ('alias', '100.64.1.2', 'host', False, 'daily')
                module.return_value.check_login.return_value = ('OK', 'daily')
                module.return_value.route_status.return_value = ('OK', 'utun1')
                data = cvm.payload('mac', False, False)
                self.assertEqual(cvm.apply(data), 0)
                report = healthy(repository)
                report['manifest']['commit'] = data['commit']
                state = Path(data['state'])
                path = state / 'manifest.json'
                mac = cvm.load_json(path)
                link = Path(data['files'][1]['path'])
                if case == 'missing':
                    path.unlink()
                    report['manifest'] = None
                elif case == 'partial':
                    report['manifest']['files'].popitem()
                elif case == 'stale':
                    mac['files'][data['files'][0]['path']] = '0' * 64
                    path.write_text(json.dumps(mac))
                elif case == 'no timestamp':
                    del report['manifest']['installed_at']
                elif case.startswith('VPS'):
                    report['files']['/usr/local/bin/mac-project'][case.split()[1]] = 0 if case == 'VPS mode' else 'claude'
                elif case == 'Mac mode':
                    Path(data['files'][0]['path']).chmod(0o600)
                elif case == 'legacy matcher':
                    report['routing'][1] = 'Bash onFailure=block'
                else:
                    link.unlink()
                    if case == 'wrong link':
                        link.symlink_to('other')
                remote.side_effect = [subprocess.CompletedProcess([], 0, json.dumps(item), '')
                                      for item in [report, dict(ENV, pidfd=True)]]
                record = state / 'doctor.json'
                record.write_text('{"deep_at":"previous"}')
                self.assertEqual(cvm.main(['doctor', '--deep']), 1, out.getvalue())
                self.assertNotIn('deep_at', cvm.load_json(record))
                run.assert_not_called()
                deep.assert_not_called()

    def test_label_mismatch_cannot_excuse_file_drift(self):
        repository = {dest: (cvm.digest((ROOT / src).read_bytes()), owner, mode)
                      for src, dest, owner, mode in cvm.VPS_FILES}
        report = healthy(repository)
        report['files'][next(iter(repository))]['mode'] = 0
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, HOME=directory), \
                mock.patch.object(cvm, 'launcher_module') as module, contextlib.redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(cvm, 'vps', side_effect=[subprocess.CompletedProcess([], 0, json.dumps(report), ''),
                                                           subprocess.CompletedProcess([], 0, json.dumps(dict(ENV, pidfd=True)), '')]), \
                mock.patch.object(cvm, 'run') as run, mock.patch.object(cvm, 'deep_check') as check:
            module.return_value.load_config.return_value = ('alias', '100.64.1.2', 'host', True, 'daily')
            module.return_value.check_login.return_value = ('OK', 'daily')
            module.return_value.route_status.return_value = ('OK', 'utun1')
            self.assertEqual(cvm.apply(dict(cvm.payload('mac', False, False), commit='other')), 0)
            self.assertEqual(cvm.doctor(deep=True), 1)
            self.assertIn('两端安装版本不同', out.getvalue())
            run.assert_not_called()
            check.assert_not_called()

    def test_mixed_versions_skip_new_probes_and_the_real_launcher(self):
        response = io.StringIO()
        paths = ['/home/claude/.local/bin/claude-mac', '/usr/local/bin/mac-project']
        with mock.patch.object(cvm, 'describe', return_value={'sha': 'old'}), \
                mock.patch.object(cvm, 'load_json', return_value=None), \
                mock.patch.object(cvm, 'run', return_value=[0, '', '']) as run, contextlib.redirect_stdout(response):
            cvm.probe({'checksums': dict.fromkeys(paths, 'new'), 'project': '/demo'})
        report = json.loads(response.getvalue())
        self.assertNotEqual(report['routing'][0], 0)
        self.assertNotEqual(report['mac'][0], 0)
        for call in run.call_args_list:
            self.assertNotIn('--check-routing', call.args[0])
            self.assertNotIn('/usr/local/bin/mac-project', call.args[0])

    def test_management_failure_does_not_invoke_public_fallback(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, HOME=home), \
                mock.patch.object(cvm, 'launcher_module') as module, \
                mock.patch.object(cvm, 'vps', return_value=subprocess.CompletedProcess([], 255, '', 'auth')), \
                mock.patch.object(cvm, 'run') as run, contextlib.redirect_stdout(io.StringIO()) as output:
            module.return_value.load_config.return_value = ('alias', '100.64.1.2', 'host')
            module.return_value.check_login.return_value = ('WARN', 'legacy')
            module.return_value.route_status.return_value = ('WARN', 'en1')
            module.return_value.ssh_failure.return_value = '认证失败'
            self.assertEqual(cvm.doctor(), 1)
            self.assertIn('认证失败', output.getvalue())
            self.assertIn('en1', output.getvalue())
            run.assert_not_called()

    def test_unknown_usage_is_refused(self):
        for argv in ([], ['install'], ['install', 'both'], ['install', 'vps', '--force'], ['doctor', 'x']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                cvm.main(argv)

    def test_install_does_not_apply_preview_to_another_clean_revision(self):
        with mock.patch.object(cvm, 'require_clean', return_value='second'), \
                mock.patch.object(cvm, 'vps') as remote, mock.patch.object(cvm, 'apply') as local:
            for target in ('mac', 'vps'):
                with self.subTest(target=target), self.assertRaisesRegex(ValueError, '仓库提交已变化'):
                    cvm.install(target, False, False, config=('a', '100.64.0.1', 'h'),
                                prepared={'commit': 'preview'}, revision='first')
            remote.assert_not_called()
            local.assert_not_called()

    def test_install_refuses_uncommitted_sources(self):
        status = mock.Mock(stdout=' M scripts/vps/mac-git.py\n')
        with mock.patch.object(cvm, 'launcher_config', return_value=('a', '100.64.0.1', 'h')), \
                mock.patch.object(cvm.subprocess, 'run', return_value=status) as run:
            with self.assertRaises(SystemExit):
                cvm.install('vps', False, False)
        self.assertIn('scripts/cvm', run.call_args[0][0])

    def test_upgrade_rechecks_runtime_before_first_write(self):
        config = ('alias', '100.64.1.2', 'host')
        account = mock.Mock(pw_name='example', pw_dir='/Users/example')
        plans = {name: {'commit': 'preview'} for name in ('vps', 'mac')}
        checked = []

        def transport(config, action, data, capture):
            if action == 'setup':
                self.assertEqual(data['launcher'], (ROOT / 'scripts/vps/claude-mac.py').read_text())
                checked.append(data['action'])
                if len(checked) > 1:
                    return subprocess.CompletedProcess([], 1, '', '项目隔离预检失败')
                return subprocess.CompletedProcess([], 0, '{"ok": true, "pidfd": true}', '')
            self.assertEqual(action, 'apply')
            self.assertTrue(data['dry_run'])
            return subprocess.CompletedProcess([], 0)

        with mock.patch.object(cvm, 'launcher_config', return_value=config), \
                mock.patch.object(cvm, 'project_account', return_value=(account, ROOT)), \
                mock.patch.object(cvm, 'require_clean', return_value='preview'), \
                mock.patch.object(cvm, 'installation_plans', return_value=plans), \
                mock.patch.object(cvm, 'deployment_snapshot', return_value={'mac': 'm', 'vps': 'v'}), \
                mock.patch.object(cvm, 'apply', side_effect=lambda data: self.assertTrue(data['dry_run'])), \
                mock.patch.object(cvm, 'vps', side_effect=transport), mock.patch('sys.stdin.isatty', return_value=True), \
                mock.patch('builtins.input', return_value='upgrade'), contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(ValueError, '隔离预检失败'):
            cvm.maintain('upgrade', False)
        self.assertEqual(checked, ['access', 'access'])

    def test_standalone_install_and_upgrade_block_unsafe_access(self):
        with mock.patch.object(cvm, 'require_clean'), mock.patch.object(cvm, 'launcher_config', return_value=('a','b','c')), \
                mock.patch.object(cvm, 'project_account', side_effect=ValueError('管理员')), \
                mock.patch.object(cvm, 'apply') as apply, mock.patch.object(cvm, 'vps') as remote, \
                contextlib.redirect_stderr(io.StringIO()):
            for argv in (['install', 'vps'], ['install', 'mac', '--adopt'], ['upgrade', '--dry-run']):
                self.assertEqual(cvm.main(argv), 1)
            apply.assert_not_called()
            remote.assert_not_called()


if __name__ == '__main__':
    unittest.main()
