import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from helpers import ROOT, load

cvm = load('scripts/cvm', 'setup_cvm')
wizard = load('scripts/cvm_setup.py', 'wizard')
server = load('scripts/setup_vps.py', 'setup_vps')
launcher = cvm.launcher_module()
EXAMPLES = ROOT / 'examples'
SETTINGS = json.loads((EXAMPLES / 'claude-settings.json').read_text())
HOOKS = SETTINGS['hooks']
BLOCKS = {'blockReadsOutsideWorkingDirectories': True, 'blockWritesOutsideWorkingDirectories': True}
GROUP = HOOKS['PreToolUse'][0]
POST = HOOKS['PostToolUse'][0]
CLOCK = {'Timezone': 'America/Los_Angeles', 'NTPSynchronized': 'yes'}
DEFAULTS = {'LANG': 'en_US.UTF-8', 'LANGUAGE': 'en_US:en'}
ENV = dict(DEFAULTS, LC_ALL=DEFAULTS['LANG'], TZ=CLOCK['Timezone'])
PEER = {'user': 'example', 'home': '/Users/example', 'transport': 'tailscale', 'tailscale_ip': '100.64.1.2'}
CONFIG = {'ssh_alias': 'CLAUDE-VPS', 'tailscale_host': '100.64.1.3', 'host_key_alias': 'vps.example.net'}


class Preflight(unittest.TestCase):
    def test_probe_requires_an_isolated_child_and_leaves_no_sample(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(server, 'HOME', Path(tmp)), \
                mock.patch.dict(os.environ, CVM_GRANT='not-for-probe'):
            for source in ('def private_projects(project): pass', 'raise SystemExit(0)'):
                with self.subTest(source=source), self.assertRaisesRegex(ValueError, '命名空间'):
                    server.check_namespace(source)
            # Stand in for a private view and restore the sibling at child exit.
            server.check_namespace("""
import atexit, os
def private_projects(project):
    assert 'CVM_GRANT' not in os.environ
    sibling = project.parent / 'two'
    moved = sibling.rename(project.parent.parent / 'held')
    atexit.register(moved.rename, sibling)
""")
            with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('probe', 8)), \
                    self.assertRaisesRegex(ValueError, '超时'):
                server.check_namespace('unused')
            self.assertEqual(list(Path(tmp).iterdir()), [])

    @unittest.skipUnless(sys.platform == 'linux' and os.environ.get('CVM_TEST_NAMESPACE') == '1',
                         'requires unprivileged Linux namespaces')
    def test_real_runtime_isolation_probe(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(server, 'HOME', Path(tmp)):
            server.check_namespace((ROOT / 'scripts/vps/claude-mac.py').read_text())
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_runtime_requires_ordinary_user_and_open_device_and_closes_descriptors(self):
        with mock.patch.object(os, 'geteuid', return_value=0) as uid, \
                mock.patch.object(os, 'open', side_effect=PermissionError) as device, \
                mock.patch.object(server, 'check_namespace') as isolate:
            with self.assertRaisesRegex(ValueError, '普通账号'):
                server.check_runtime('source')
            device.assert_not_called()
            uid.return_value = 1000
            with self.assertRaisesRegex(ValueError, '/dev/fuse'):
                server.check_runtime('source')
            isolate.assert_not_called()
            device.side_effect = None
            device.return_value = 100
            with mock.patch.object(os, 'fstat', return_value=mock.Mock(st_mode=stat.S_IFREG)) as info, \
                    mock.patch.object(os, 'close') as close, \
                    mock.patch.object(os, 'pidfd_open', create=True, return_value=101) as pidfd, \
                    mock.patch.object(server.signal, 'pidfd_send_signal', create=True) as send:
                with self.assertRaisesRegex(ValueError, '字符设备'):
                    server.check_runtime('source')
                close.assert_called_once_with(100)
                isolate.assert_not_called()
                info.return_value.st_mode = stat.S_IFCHR
                self.assertTrue(server.check_runtime('source'))
                pidfd.assert_called_once_with(os.getpid())
                isolate.assert_called_once_with('source')
                self.assertEqual(close.call_args_list[-2:], [mock.call(100), mock.call(101)])
                send.assert_called_once_with(101, 0)
                send.side_effect = PermissionError
                self.assertFalse(server.check_runtime('source'))
                self.assertEqual(close.call_args_list[-1], mock.call(101))
                pidfd.side_effect = PermissionError
                self.assertFalse(server.check_runtime('source'))

    def test_vps_rechecks_runtime_before_writing_or_registering(self):
        with mock.patch.object(server, 'as_claude', return_value=PEER['tailscale_ip']), \
                mock.patch.object(server, 'system_check', return_value=dict(env=ENV, installed=True)), \
                mock.patch.object(server, 'check_runtime', side_effect=ValueError('命名空间')) as check, \
                mock.patch.object(server, 'settings_step') as write, mock.patch.object(server, 'add_mac') as add, \
                mock.patch.object(server, 'verify_peer') as connect:
            for action in ('inspect', 'prepare', 'add-mac'):
                with self.subTest(action=action), self.assertRaisesRegex(ValueError, '命名空间'):
                    server.remote(dict(action=action, address='test', peer=PEER, env=ENV, launcher='candidate'))
            self.assertEqual(check.call_args_list, [mock.call('candidate')] * 3)
            write.assert_not_called()
            add.assert_not_called()
            connect.assert_not_called()

    def test_only_doctor_checks_runtime_when_reading_environment(self):
        with mock.patch.object(server, 'as_claude'), mock.patch.object(server, 'check_environment', return_value=ENV), \
                mock.patch.object(server, 'check_sshfs') as sshfs, \
                mock.patch.object(server, 'check_runtime', return_value=True) as check, \
                mock.patch.object(cvm, 'query', side_effect=lambda config, action, req: server.remote(req)):
            config = ('alias', CONFIG['tailscale_host'])
            self.assertEqual(cvm.verified_environment(config), ENV)
            check.assert_not_called()
            self.assertEqual(cvm.verified_environment(config, runtime=True), (ENV, True))
            check.assert_called_once_with((ROOT / 'scripts/vps/claude-mac.py').read_text())
            sshfs.assert_called_once_with()

    def test_sshfs_requires_explicit_containment_support_before_setup(self):
        for code, output in [(0, '  -o contain_symlinks    reject absolute symlinks\n'),
                             (0, '  -o no_contain_symlinks   allow symlinks\n'),
                             (0, '  -o follow_symlinks\n'), (1, '-o contain_symlinks')]:
            with self.subTest(code=code, output=output), mock.patch('subprocess.run',
                    return_value=subprocess.CompletedProcess([], code, output)) as run:
                if not code and '-o contain_symlinks' in output:
                    server.check_sshfs()
                else:
                    with self.assertRaisesRegex(ValueError, 'contain_symlinks'):
                        server.check_sshfs()
                self.assertEqual(run.call_args.args[0], ['/usr/bin/sshfs', '-h'])

    def test_setup_defaults_to_the_initiating_account(self):
        preflight = mock.Mock()
        with mock.patch.object(wizard.runpy, 'run_path', return_value={'preflight': preflight}):
            self.assertEqual(wizard.project_account(ROOT, None), (preflight.return_value, ROOT))
            preflight.assert_called_once_with(None)

    def test_standalone_install_checks_source_and_existing_mounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = Path(tmp) / 'mac-connection.json'
            reg.write_text(json.dumps(PEER))
            mounts = Path(tmp) / 'mountinfo'
            path = str(reg.parent.resolve()).replace(' ', r'\040')
            mounts.write_text('1 2 3:4 / %s/projects/old rw - fuse.sshfs x rw\n' % path)
            req = dict(action='access', address=CONFIG['tailscale_host'], peer=dict(PEER),
                       bridge='sample', launcher='sample', project='/example', shared=True)
            with mock.patch.multiple(server, REGISTRATION=reg, MOUNTINFO=mounts), \
                    mock.patch.object(server, 'as_claude', return_value=PEER['tailscale_ip']), \
                    mock.patch.object(server, 'check_sshfs') as sshfs, \
                    mock.patch.object(server, 'check_runtime', return_value=True) as runtime, \
                    mock.patch.object(server, 'check_access') as access:
                with self.assertRaisesRegex(ValueError, '挂载'):
                    server.remote(req)
                mounts.write_text('1 1 0:1 / / rw - ext4 root rw\n')
                self.assertEqual(server.remote(req), {'ok': True, 'pidfd': True})
                with self.assertRaisesRegex(ValueError, '登记'):
                    server.remote(dict(req, peer=dict(PEER, user='other')))
                self.assertEqual(access.call_count, 2)
                self.assertEqual(sshfs.call_count, 2)
                sshfs.side_effect = ValueError('contain_symlinks')
                with self.assertRaisesRegex(ValueError, 'contain_symlinks'):
                    server.remote(req)
                self.assertEqual(server.remote(dict(req, shared=False)), {'ok': True})
                runtime.assert_called_once_with('sample')

    def test_vps_checks_as_ordinary_user_before_program_calls(self):
        request = dict(action='prepare', address=CONFIG['tailscale_host'], peer=PEER, env=ENV)
        with mock.patch.object(server, 'as_claude', return_value=PEER['tailscale_ip']) as identity, \
                mock.patch.object(server, 'system_check', return_value={'env': dict(ENV, TZ='Asia/Tokyo')}), \
                mock.patch.object(server, 'settings_step') as write, self.assertRaisesRegex(ValueError, '环境'):
            server.remote(request)
        identity.assert_called_once_with(CONFIG['tailscale_host'])
        write.assert_not_called()

    def test_cli_status_returns_only_exit_state(self):
        request = dict(action='auth', address=CONFIG['tailscale_host'], peer=PEER, env=ENV)
        with mock.patch.object(server, 'as_claude', return_value=PEER['tailscale_ip']), \
                mock.patch.object(server, 'system_check', return_value={'env': ENV}), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1, 'private')) as status:
            self.assertEqual(server.remote(request), {'logged_in': False})
        self.assertEqual(status.call_args.args[0][1:], ['auth', 'status'])
        self.assertEqual(status.call_args.kwargs['stdout'], subprocess.DEVNULL)

    def test_system_clock_and_locale(self):
        self.assertEqual(server.environment(CLOCK, DEFAULTS), ENV)
        local = server.environment(dict(CLOCK, Timezone='Asia/Tokyo'), {'LANG': 'ja_JP.UTF-8'})
        self.assertEqual((local['LANGUAGE'], local['TZ']), ('ja_JP:ja', 'Asia/Tokyo'))
        for clock, locale in [(dict(CLOCK, NTPSynchronized='no'), DEFAULTS), (dict(CLOCK, Timezone=''), DEFAULTS),
                              (CLOCK, {'LANG': 'C'}), (CLOCK, dict(DEFAULTS, LANGUAGE='fr_FR:fr')),
                              (CLOCK, dict(DEFAULTS, LC_TIME='fr_FR.UTF-8'))]:
            with self.subTest(clock=clock, locale=locale), self.assertRaises(ValueError):
                server.environment(clock, locale)

    def test_ssh_source_must_be_private_and_destination_must_match(self):
        for connection in ('', '192.0.2.1 123 100.64.1.3 22', '100.64.1.2 123 100.64.1.4 22'):
            with mock.patch.dict(os.environ, SSH_CONNECTION=connection), mock.patch('os.geteuid', return_value=0), \
                    mock.patch('os.setuid') as change, self.assertRaisesRegex(ValueError, 'Tailscale'):
                server.as_claude(CONFIG['tailscale_host'])
            change.assert_not_called()

    def test_management_channel_transports_setup_from_repository_without_ssh(self):
        argv = shlex.split(cvm.remote_command('setup'))
        self.assertEqual(argv[1:3], ['-I', '-c'])
        self.assertEqual(argv[3], (ROOT / 'scripts/setup_vps.py').read_text())
        result = subprocess.run([sys.executable, *argv[1:]], input=json.dumps({'address': '100.64.1.3'}),
                                env={'SSH_CONNECTION': ''}, text=True, capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SSH', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_mac_check_proposal_uses_pinned_ssh_without_registration(self):
        # Run the exact Python sent to the VPS, substituting only the network transport.
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'ssh.config'
            config.write_text((EXAMPLES / 'vps-ssh.config').read_text()
                              .replace('__MAC_TAILSCALE_IPV4__', PEER['tailscale_ip'])
                              .replace('__MAC_USERNAME__', PEER['user']))
            source = (ROOT / 'scripts/vps/mac-project.py').read_text() + '''
SSH_CONFIG = pathlib.Path(%r)
def fake_ssh(path, argv):
    assert argv[-2] == 'mac-project' and 'Darwin' in argv[-1]
    if 'test -r .' in argv[-1]:
        project, command = shlex.split(argv[-1])[-2:]
        raise SystemExit(1 if not os.path.isdir(project) else subprocess.run(['/bin/bash', '-c', command], cwd=project).returncode)
    print('system: Darwin\\nuser: example\\nhome: /Users/example\\ngit: git\\nrg: rg')
    print('scope:', hashlib.sha256(os.fsencode(%r)).hexdigest())
os.execv = fake_ssh
''' % (str(config), str(Path(tmp) / 'Example Project'))
            with mock.patch.object(server, 'REGISTRATION', Path(tmp) / 'mac-connection.json'), \
                    mock.patch.dict(os.environ, clear=True, HOME=tmp, PATH=os.environ['PATH'],
                                    CVM_GRANT='a' * 64, SSH_CONNECTION='100.64.1.2 123 100.64.1.3 22'):
                project = Path(tmp) / 'Example Project'
                with self.assertRaisesRegex(ValueError, '访问授权项目'):
                    server.verify_peer(source, PEER, str(project))
                project.mkdir()
                self.assertTrue(server.verify_peer(source, PEER, str(project)))
                self.assertFalse(server.REGISTRATION.exists())
                with self.assertRaisesRegex(ValueError, 'ssh -G'):
                    server.verify_peer(source, dict(PEER, user='other'), str(ROOT))
                server.REGISTRATION.write_text(json.dumps(dict(PEER, home='/Users/other')))
                with self.assertRaisesRegex(ValueError, '已有'):
                    server.verify_peer(source, PEER, str(ROOT))


class Settings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        paths = mock.patch.multiple(server, SETTINGS=folder / '.claude/settings.json',
                                    CLI=folder / '.local/bin/claude', REGISTRATION=folder / 'state/mac.json')
        paths.start()
        self.addCleanup(paths.stop)
        self.choices = wizard.preferences(EXAMPLES, False)
        self.request = {'choices': self.choices, 'group': GROUP, 'post': POST, 'peer': PEER, 'new_peer': True, 'installed': False}
        self.facts = {'env': ENV, 'installed': False}

    def step(self, action):
        return server.settings_step(action, self.request, self.facts)

    def test_environment_recheck_reads_only_and_returns_no_personal_settings(self):
        server.SETTINGS.parent.mkdir()
        raw = json.dumps({'env': dict(ENV, OTHER='private'), 'model': 'personal'})
        server.SETTINGS.write_text(raw)
        request = {'action': 'environment', 'address': CONFIG['tailscale_host']}
        with mock.patch.object(server, 'as_claude', return_value=PEER['tailscale_ip']), \
                mock.patch.object(server, 'system_environment', return_value=ENV), \
                mock.patch.object(server, 'system_check') as inspect, mock.patch.object(server, 'save') as save:
            self.assertEqual(server.remote(request), ENV)
            inspect.assert_not_called()
            save.assert_not_called()
        self.assertEqual(server.SETTINGS.read_text(), raw)
        self.assertEqual(list(server.SETTINGS.parent.iterdir()), [server.SETTINGS])

    def test_environment_recheck_rejects_missing_conflicting_and_ambiguous_settings(self):
        server.SETTINGS.parent.mkdir()
        with mock.patch.object(server, 'system_environment', return_value=ENV):
            with self.assertRaisesRegex(ValueError, 'settings.json'):
                server.check_environment()
            for key in ENV:
                for value in (None, 'private'):
                    env = ENV.copy()
                    if value is None:
                        del env[key]
                    else:
                        env[key] = value
                    server.SETTINGS.write_text(json.dumps({'env': env}))
                    with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key) as exc:
                        server.check_environment()
                    self.assertNotIn('private', str(exc.exception))
            server.SETTINGS.write_text('{"env":{},"env":{}}')
            with self.assertRaisesRegex(ValueError, '重复键'):
                server.check_environment()

    def fake_install(self):
        self.assertEqual(json.loads(server.SETTINGS.read_text()), {'env': {**ENV, **self.choices['env']}})
        self.assertFalse(server.REGISTRATION.exists())
        server.CLI.parent.mkdir(parents=True)
        server.CLI.write_text('#!/bin/sh\necho "2.1.314 (Claude Code)"\n')
        server.CLI.chmod(0o700)

    def test_install_stages_and_repeated_merge(self):
        plan = self.step('plan')
        self.assertTrue(plan['changed'])
        self.assertFalse(server.SETTINGS.exists())
        self.request['digest'] = plan['digest']
        with mock.patch.object(server, 'install_cli', side_effect=self.fake_install) as install:
            prepared = self.step('prepare')
            self.assertEqual(prepared['version'], '2.1.314')
            self.facts['installed'] = self.request['installed'] = True
            self.request.update(digest=prepared['digest'])
            before = server.SETTINGS.read_bytes()
            result = self.step('configure')
            self.assertEqual(Path(result['backup']).read_bytes(), before)
            self.assertEqual(json.loads(server.REGISTRATION.read_text()), PEER)
            for path in [server.SETTINGS, server.REGISTRATION, Path(result['backup'])]:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            current = json.loads(server.SETTINGS.read_text())
            self.assertIn('statusLine', current)
            self.assertEqual(current['env']['DISABLE_TELEMETRY'], '1')
            self.assertEqual(current['hooks']['PreToolUse'], [GROUP])
            self.assertEqual(current['hooks']['PostToolUse'], [POST])
            self.assertNotIn('permissions', current)
            self.assertNotIn('CLAUDE_CODE_AUTO_COMPACT_WINDOW', current['env'])
            self.assertNotIn('CLAUDE_CODE_PROMPT_CACHE_TTL', current['env'])
            repeat = self.step('plan')
            self.assertFalse(repeat['changed'])
            self.request.update(digest=repeat['digest'], new_peer=False)
            self.step('prepare')
            self.assertIsNone(self.step('configure')['backup'])
            install.assert_called_once()

    def test_settings_preserve_other_hooks_and_existing_choices(self):
        other = {'matcher': 'Edit', 'hooks': [{'type': 'command', 'command': 'custom'}]}
        old = json.loads(json.dumps(GROUP))
        del old['hooks'][0]['onFailure']
        current = {'hooks': {'PreToolUse': [other, old]}, 'preferences': [1], 'model': 'personal',
                   'permissions': {'defaultMode': 'default'}, 'env': {'EXISTING': 'custom'}}
        merged = server.merged_settings(current, ENV, self.choices, GROUP, POST)
        self.assertEqual(merged['hooks']['PreToolUse'], [other, GROUP])
        self.assertEqual(merged['env']['EXISTING'], 'custom')
        self.assertEqual(merged['permissions'], {'defaultMode': 'default'})
        for key in ('model', 'preferences'):
            self.assertEqual(merged[key], current[key])
        self.assertNotIn('onFailure', old['hooks'][0])

    def test_file_tool_limits_preserve_bypass_and_personal_rules(self):
        original = {'defaultMode': 'bypassPermissions', 'deny': ['Read(./.env)'], 'additionalDirectories': []}
        server.SETTINGS.parent.mkdir()
        server.SETTINGS.write_text(json.dumps({'permissions': original, 'model': 'personal'}))
        plan = self.step('plan')
        self.assertTrue(plan['changed'])
        self.assertTrue(plan['bypass'])
        self.request.update(digest=plan['digest'], new_peer=False)
        self.facts['installed'] = True
        before = server.SETTINGS.read_bytes()
        with mock.patch.object(server, 'version'):
            result = self.step('configure')
        self.assertEqual(Path(result['backup']).read_bytes(), before)
        updated = json.loads(server.SETTINGS.read_text())
        self.assertEqual(updated['permissions'], original)
        self.assertEqual(updated['model'], 'personal')

    def test_setup_reports_existing_limits_without_rewriting_them(self):
        server.SETTINGS.parent.mkdir()
        for value in (True, False):
            current = {'permissions': dict.fromkeys(BLOCKS, value)}
            server.SETTINGS.write_text(json.dumps(current))
            self.assertIs(self.step('plan')['global_limits'], value)
            updated = server.merged_settings(current, ENV, self.choices, GROUP, POST)
            self.assertEqual(updated['permissions'], current['permissions'])
        with self.assertRaisesRegex(ValueError, '更新向导'):
            server.merged_settings({}, ENV, dict(self.choices, permissions=BLOCKS), GROUP, POST)

    def test_model_example_is_optional_and_preserves_personal_effort(self):
        template = json.loads((EXAMPLES / 'claude-preferences.json').read_text())
        self.assertEqual(template['model'], 'opus')
        self.assertEqual(template['modelSettings']['claude-opus-5-6']['effortLevel'], 'medium')
        personal = {'model': 'sonnet', 'modelSettings': {'claude-opus-5-6': {'effortLevel': 'high'}}}
        for current in ({}, personal):
            with self.subTest(current=current):
                merged = server.merged_settings(current, ENV, self.choices, GROUP, POST)
                self.assertEqual({k: merged[k] for k in ('model', 'modelSettings') if k in merged}, current)

    def test_migration_moves_only_our_legacy_bash_hook_and_is_idempotent(self):
        personal = {'type': 'command', 'command': 'my-bash-only-hook'}
        old = dict(GROUP['hooks'][0], timeout=15)
        del old['onFailure']
        original = {'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [personal, old]}]}}
        result = server.merged_settings(original, ENV, self.choices, GROUP, POST)
        self.assertEqual(result['hooks']['PreToolUse'], [
            {'matcher': 'Bash', 'hooks': [personal]},
            {'matcher': 'Bash|Monitor', 'hooks': [dict(old, onFailure='block')]},
        ])
        self.assertEqual(server.merged_settings(result, ENV, self.choices, GROUP, POST), result)
        self.assertEqual(len(original['hooks']['PreToolUse'][0]['hooks']), 2)
        # After taking out our hook, the remaining group may equal an earlier one.
        original['hooks']['PreToolUse'].insert(0, {'matcher': 'Bash', 'hooks': [personal]})
        migrated = server.merged_settings(original, ENV, self.choices, GROUP, POST)
        self.assertEqual([entry['matcher'] for entry in migrated['hooks']['PreToolUse']],
                         ['Bash', 'Bash', 'Bash|Monitor'])
        original['hooks']['PreToolUse'].append(GROUP)
        with self.assertRaisesRegex(ValueError, '重复'):
            server.merged_settings(original, ENV, self.choices, GROUP, POST)

    def test_result_registration_preserves_personal_hooks_and_rejects_conflicts(self):
        personal = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'personal'}]}
        current = {'hooks': {'PostToolUse': [personal]}}
        merged = server.merged_settings(current, ENV, self.choices, GROUP, POST)
        self.assertEqual(current['hooks']['PostToolUse'], [personal])
        self.assertEqual(merged['hooks']['PostToolUse'], [personal, POST])
        self.assertEqual(server.merged_settings(merged, ENV, self.choices, GROUP, POST), merged)
        for groups in ([POST, POST], [dict(POST, matcher='.*')], {},
                       [dict(POST, hooks=[dict(POST['hooks'][0], **{'async': True})])]):
            with self.subTest(groups=groups), self.assertRaises(ValueError):
                server.merged_settings({'hooks': {'PostToolUse': groups}}, ENV, self.choices, GROUP, POST)

    def test_shell_to_direct_migration_preserves_personal_python_hooks(self):
        old = json.loads(json.dumps(HOOKS))
        personal = dict(type='command', command='/usr/bin/python3', args=['/tmp/other.py'])
        for stage, extra in [('PreToolUse', ''), ('PostToolUse', '-I -S ')]:
            entries = old[stage][0]['hooks']
            item = entries[0]
            item['command'] += ' ' + extra + item.pop('args')[-1]
            entries.append(personal)
        result = server.merged_settings({'hooks': old}, ENV, self.choices, GROUP, POST)
        for stage in old:
            self.assertEqual(result['hooks'][stage][0]['hooks'], HOOKS[stage][0]['hooks'] + [personal])
        self.assertNotIn('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS', result['env'])
        self.assertEqual(server.merged_settings(result, ENV, self.choices, GROUP, POST), result)
        for stage in old:
            for item in (old[stage][0]['hooks'][0], dict(HOOKS[stage][0]['hooks'][0], args=['-c', 'route-bash-to-mac.py'])):
                mixed = json.loads(json.dumps(HOOKS))
                mixed[stage][0]['hooks'].append(item)
                with self.assertRaisesRegex(ValueError, '冲突'):
                    server.merged_settings({'hooks': mixed}, ENV, self.choices, GROUP, POST)

    def test_conflicts_never_return_contents_or_replace_files(self):
        cases = [{'env': {'TZ': 'sensitive'}}, {'statusLine': {'command': 'sensitive'}},
                 {'hooks': {'PreToolUse': [GROUP, GROUP]}}, {'hooks': {'PreToolUse': {}}},
                 {'env': {'CLAUDE_CODE_SIMPLE': '1'}}, {'allowManagedHooksOnly': True},
                 {'env': {'CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS': '0'}},
                 {'disableAllHooks': True}, {'env': {'DISABLE_TELEMETRY': '0'}}]
        cases.extend({'permissions': {k: v}} for k in BLOCKS for v in (None, 1, 'true'))
        cases.append({'permissions': {'additionalDirectories': ['/sensitive']}})
        server.SETTINGS.parent.mkdir()
        for case in cases:
            with self.subTest(case=case):
                server.SETTINGS.write_text(json.dumps(case))
                with self.assertRaises(ValueError) as exc:
                    self.step('plan')
                self.assertNotIn('sensitive', str(exc.exception))
                self.assertEqual(json.loads(server.SETTINGS.read_text()), case)
        self.assertEqual(list(server.SETTINGS.parent.iterdir()), [server.SETTINGS])

    def test_stale_plan_or_symlink_never_runs_installer(self):
        self.request['digest'] = self.step('plan')['digest']
        server.SETTINGS.parent.mkdir()
        server.SETTINGS.write_text('{"model":"changed"}')
        with mock.patch.object(server, 'install_cli') as install, self.assertRaisesRegex(ValueError, '已变化'):
            self.step('prepare')
        install.assert_not_called()
        server.REGISTRATION.parent.mkdir()
        server.REGISTRATION.symlink_to(server.SETTINGS)
        with self.assertRaises(ValueError):
            server.read_file(server.REGISTRATION)
        with self.assertRaises(FileExistsError):
            server.save(server.REGISTRATION, None, PEER)
        self.assertEqual(server.SETTINGS.read_text(), '{"model":"changed"}')

    def test_failure_does_not_install_hook_or_mac_registration(self):
        self.request['digest'] = None
        with mock.patch.object(server, 'install_cli', side_effect=ValueError('安装失败')), self.assertRaises(ValueError):
            self.step('prepare')
        self.assertEqual(json.loads(server.SETTINGS.read_text()), {'env': {**ENV, **self.choices['env']}})
        self.assertFalse(server.REGISTRATION.exists())

    def test_duplicate_keys_in_settings_block_changes(self):
        server.SETTINGS.parent.mkdir()
        server.SETTINGS.write_text('{"env":{"TZ":"A","TZ":"B"}}')
        with self.assertRaisesRegex(ValueError, '重复键'):
            self.step('plan')

    def test_existing_old_cli_is_not_replaced_or_configured(self):
        self.request.update(digest=None, installed=True)
        self.facts['installed'] = True
        server.CLI.parent.mkdir(parents=True)
        server.CLI.write_text('#!/bin/sh\necho "2.1.313 (Claude Code)"\n')
        server.CLI.chmod(0o700)
        with mock.patch.object(server, 'install_cli') as install, self.assertRaisesRegex(ValueError, '2.1.314'):
            self.step('prepare')
        install.assert_not_called()
        self.assertFalse(server.SETTINGS.exists())

    def test_failed_download_cannot_execute_partial_script(self):
        with mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 22, b'partial')) as run, \
                self.assertRaisesRegex(ValueError, '下载失败'):
            server.install_cli()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], '/usr/bin/curl')

    def test_explicit_personal_options(self):
        with mock.patch('builtins.input', side_effect=['n', 'n', 'y', 'y', 'y']):
            choices = wizard.preferences(EXAMPLES, True)
        self.assertEqual(choices, {'env': {'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '272000',
                                           'CLAUDE_CODE_PROMPT_CACHE_TTL': '1h'},
                                   'permissions': {'defaultMode': 'bypassPermissions'}})
        self.assertNotIn('permissions', SETTINGS)


class Wizard(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'launcher.json'
        self.actions = []
        self.facts = dict(env=ENV, memory=7900, arch='x86_64', free=[10000, 10000], source_ip=PEER['tailscale_ip'],
                          installed=False, mosh=False, pidfd=True)
        self.report = {'inspect': self.facts, 'peer': {'new_peer': True},
                       'plan': {'digest': None, 'changed': True, 'bypass': False},
                       'prepare': {'version': '2.1.314', 'digest': 'updated', 'backup': None},
                       'configure': {'backup': None}, 'auth': {'logged_in': True}}
        self.answers = ['', '', CONFIG['tailscale_host'], CONFIG['host_key_alias'], ENV['TZ'], ENV['LANG'],
                        '', '', '', '', '', 'setup']
        self.install = mock.Mock(return_value=0)
        self.doctor = mock.Mock(return_value=0)
        self.snapshot = mock.Mock(return_value={'mac': 'mac1', 'vps': 'vps1'})
        self.require_clean = mock.Mock(return_value='first')
        self.dev = mock.Mock(pw_name='developer', pw_dir='/Volumes/Home/dev', pw_uid=503)
        patch = mock.patch.object(wizard, 'project_account', return_value=(self.dev, ROOT))
        self.account = patch.start()
        self.addCleanup(patch.stop)

    def transport(self, config, action, data, capture):
        self.assertEqual(config, launcher.load_config(CONFIG))
        if action == 'status':
            self.actions.append(action)
            return subprocess.CompletedProcess([], 0, json.dumps(dict(
                commit='docs-only', installed_at='now', pending=None,
                files={entry['path']: '正常' for entry in data['files']},
                matches_repository=self.report.get('matches', True))), '')
        self.assertEqual(action, 'setup')
        if data['action'] in ('inspect', 'prepare', 'add-mac'):
            self.assertEqual(data['launcher'], (ROOT / 'scripts/vps/claude-mac.py').read_text())
        else:
            self.assertNotIn('launcher', data)
        self.actions.append(data['action'])
        if data['action'] == 'peer':
            self.peer = data['peer']
            self.project = data.get('project')
        return subprocess.CompletedProcess([], 0, json.dumps(self.report[data['action']]), '')

    def run_setup(self, dry=False, tty=True, extra=()):
        output = io.StringIO()
        with mock.patch.dict(os.environ, CLAUDE_MAC_CONFIG=str(self.path)), mock.patch('sys.platform', 'darwin'), \
                mock.patch('os.getuid', return_value=501), mock.patch('pwd.getpwuid', return_value=mock.Mock(
                    pw_name=PEER['user'], pw_dir=PEER['home'], pw_uid=501)), mock.patch('sys.stdin.isatty', return_value=tty), \
                mock.patch.object(launcher, 'route_status', return_value=('OK', 'utun4')), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'claude\n', '')), \
                mock.patch('builtins.input', side_effect=self.answers), contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(output):
            result = wizard.setup((['--dry-run'] if dry else []) + list(extra), ROOT, lambda: launcher,
                                  self.transport, self.install, self.require_clean, self.doctor, self.snapshot,
                                  cvm.installation_plans)
        self.output = output.getvalue()
        return result

    def test_no_exit_monitor_or_missing_evidence_stops_setup(self):
        self.facts['pidfd'] = False
        self.assertEqual(self.run_setup(dry=True), 1)
        self.assertIn('无法打开 pidfd', self.output)
        self.actions.clear()
        del self.facts['pidfd']
        self.assertEqual(self.run_setup(), 1)
        self.assertEqual(self.actions, ['inspect'])
        self.assertFalse(self.path.exists())
        self.assertIn('缺少退出监听', self.output)

    def test_dry_run_and_cancel_stop_before_any_write(self):
        self.answers[-1] = 'cancel'
        for dry in (True, False):
            self.actions.clear()
            self.assertEqual(self.run_setup(dry), 0 if dry else 1, self.output)
            if dry:
                self.snapshot.assert_not_called()
            self.assertEqual(self.actions, ['inspect', 'peer', 'plan'])
            self.assertFalse(self.path.exists())
            self.assertTrue(all(call.kwargs['dry_run'] for call in self.install.call_args_list))
            self.doctor.assert_not_called()

    def test_plan_reports_existing_file_limits_without_scheduling_removal(self):
        self.report['plan']['global_limits'] = True
        self.assertEqual(self.run_setup(dry=True), 0, self.output)
        self.assertIn('项目外的用户文件', self.output)
        self.assertIn('CLAUDE.md', self.output)
        self.assertIn('不会删除', self.output)
        self.assertEqual(self.actions, ['inspect', 'peer', 'plan'])

    def test_exit_mismatch_stops_before_deployment(self):
        self.answers[5] = 'ja_JP.UTF-8'
        self.assertEqual(self.run_setup(), 1)
        self.assertEqual(self.actions, ['inspect'])
        self.install.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_wizard_never_selects_checkout_as_grant(self):
        self.assertEqual(self.run_setup(dry=True), 0, self.output)
        self.assertIsNone(self.project)

    def test_small_server_requires_confirmation_for_fresh_install(self):
        self.facts['memory'] = 3800
        self.answers = self.answers[:4] + ['n']
        self.assertEqual(self.run_setup(), 1)
        self.assertIn('内存规格', self.output)
        self.assertEqual(self.actions, ['inspect'])
        self.install.assert_not_called()

    def test_unmanaged_mac_entry_blocks_all_writes(self):
        self.install.return_value = 3
        self.assertEqual(self.run_setup(), 1)
        self.assertEqual(self.actions, ['inspect', 'peer'])
        self.assertFalse(self.path.exists())

    def test_launcher_created_during_confirmation_blocks_remote_writes(self):
        answers = iter(self.answers)

        def reply(prompt):
            answer = next(answers)
            if answer == 'setup':
                self.path.write_text('personal')
            return answer

        self.answers = reply
        self.assertEqual(self.run_setup(), 1)
        self.assertEqual(self.actions, ['inspect', 'peer', 'plan'])
        self.assertEqual(self.path.read_text(), 'personal')
        self.assertTrue(all(call.kwargs['dry_run'] for call in self.install.call_args_list))

    def test_changed_installation_during_confirmation_stops_before_prepare(self):
        for target in ('mac', 'vps'):
            with self.subTest(target=target):
                self.actions.clear()
                before = self.snapshot.return_value
                self.snapshot.side_effect = [before, {**before, target: 'changed'}]
                self.assertEqual(self.run_setup(), 1, self.output)
                self.assertIn('部署文件或安装记录已变化', self.output)
                self.assertEqual(self.actions, ['inspect', 'peer', 'plan'])
                self.assertTrue(all(call.kwargs['dry_run'] for call in self.install.call_args_list))
                self.assertFalse(self.path.exists())

    def test_clean_checkout_changed_during_confirmation_stops_setup(self):
        self.require_clean.side_effect = ['first', 'second']
        self.assertEqual(self.run_setup(), 1)
        self.assertIn('仓库提交已变化', self.output)
        self.assertEqual(self.actions, ['inspect', 'peer', 'plan'])
        self.assertFalse(self.path.exists())

    def test_source_change_while_waiting_for_cli_or_configuration_stops_next_write(self):
        transport = self.transport
        for stage in ('prepare', 'configure'):
            self.actions.clear()
            self.install.reset_mock()
            self.require_clean.return_value = 'first'

            def change(config, action, data, capture):
                if data['action'] == stage:
                    self.require_clean.return_value = 'second'
                return transport(config, action, data, capture)

            with self.subTest(stage=stage), mock.patch.object(self, 'transport', side_effect=change):
                self.assertEqual(self.run_setup(), 1, self.output)
                self.assertIn('仓库提交已变化', self.output)
                self.assertEqual(self.actions[-1], stage)
                actual = [call.args[0] for call in self.install.call_args_list if not call.kwargs['dry_run']]
                self.assertEqual(actual, [] if stage == 'prepare' else ['vps'])
                self.assertFalse(self.path.exists())
                self.doctor.assert_not_called()

    def test_changed_launcher_during_login_cannot_redirect_doctor(self):
        self.report['auth']['logged_in'] = False
        answers = iter(self.answers + ['y'])

        def answer(prompt):
            if '已完成登录' in prompt:
                config = json.loads(self.path.read_text())
                config['tailscale_host'] = '100.64.93.27'
                self.path.write_text(json.dumps(config))
                self.report['auth']['logged_in'] = True
            return next(answers)

        self.answers = answer
        self.assertEqual(self.run_setup(), 1, self.output)
        self.assertIn('启动器配置已变化', self.output)
        self.assertEqual(self.actions.count('auth'), 1)
        self.doctor.assert_not_called()

    def test_noninteractive_never_writes(self):
        self.assertEqual(self.run_setup(tty=False), 1)
        self.assertFalse(self.actions)
        self.path.write_text(json.dumps(CONFIG))
        self.assertEqual(self.run_setup(dry=True, tty=False), 0, self.output)
        self.assertEqual(self.actions, ['inspect', 'peer', 'plan'])
        self.assertEqual(json.loads(self.path.read_text()), CONFIG)

    def test_success_and_login_pending(self):
        self.assertEqual(self.run_setup(), 0, self.output)
        self.assertIn('本机启动账号', self.output)
        self.assertEqual(self.actions, ['inspect', 'peer', 'plan', 'prepare', 'configure', 'auth'])
        self.assertEqual([(call.args[0], call.kwargs['dry_run']) for call in self.install.call_args_list],
                         [('mac', True), ('vps', True), ('vps', False), ('mac', False)])
        self.assertTrue(all(not call.kwargs['adopt'] for call in self.install.call_args_list))
        self.assertTrue(all(call.kwargs['revision'] == 'first' for call in self.install.call_args_list))
        mac, vps, vps_write, mac_write = self.install.call_args_list
        self.assertIs(mac.kwargs['prepared'], mac_write.kwargs['prepared'])
        self.assertIs(vps.kwargs['prepared'], vps_write.kwargs['prepared'])
        self.assertIs(vps.kwargs['prepared']['initial_registration'], True)
        self.assertNotIn('initial_registration', mac.kwargs['prepared'])
        self.assertEqual([call.kwargs['snapshot'] for call in self.install.call_args_list],
                         ['mac1', 'vps1', 'vps1', 'mac1'])
        self.assertEqual(json.loads(self.path.read_text()), dict(CONFIG, mosh=False, session_ssh_alias='CLAUDE-SESSION'))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.doctor.assert_called_once()
        self.report['auth']['logged_in'] = False
        self.answers = self.answers[4:] + ['n']
        self.assertEqual(self.run_setup(), 1)
        self.assertIn('未确认 Claude 登录', self.output)
        self.doctor.assert_called_once()

    def test_add_mac_preview_and_confirmation_do_not_install_shared_files_or_settings(self):
        self.facts['installed'] = True
        self.report.update({'add-plan': {'new_peer': True}, 'add-mac': {'backup': 'backup'}})
        self.answers = self.answers[:6] + ['setup']
        self.assertEqual(self.run_setup(True, extra=['--add-mac']), 0, self.output)
        self.assertEqual(self.actions, ['inspect', 'add-plan', 'status'])
        self.assertFalse(self.path.exists())
        self.actions.clear()
        self.assertEqual(self.run_setup(extra=['--add-mac']), 0, self.output)
        self.assertEqual(self.actions, ['inspect', 'add-plan', 'status', 'add-mac', 'auth'])
        self.assertEqual([(call.args[0], call.kwargs['dry_run']) for call in self.install.call_args_list],
                         [('mac', True), ('mac', True), ('mac', False)])
        self.doctor.assert_called_once()

    def test_add_mac_stops_before_writes_for_older_vps_or_no_daily_entry(self):
        self.facts['installed'] = True
        self.report.update({'add-plan': {'new_peer': True}, 'matches': False})
        self.assertEqual(self.run_setup(extra=['--add-mac']), 1, self.output)
        self.assertIn('升级', self.output)
        self.assertFalse(self.path.exists())
        self.path.write_text(json.dumps(CONFIG))
        self.assertEqual(self.run_setup(extra=['--add-mac']), 1, self.output)
        self.assertIn('session_ssh_alias', self.output)
        self.install.assert_not_called()
        self.doctor.assert_not_called()

    def test_rejected_login_stops_before_ssh_and_any_write(self):
        self.account.side_effect = ValueError('回连入口版本')
        for options in ([], ['--add-mac']):
            self.assertEqual(self.run_setup(extra=options), 1)
            self.assertIn('回连入口版本', self.output)
        self.assertFalse(self.actions)
        self.install.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_account_change_during_confirmation_blocks_writes(self):
        self.account.side_effect = [(self.dev, ROOT), ValueError('管理员')]
        self.assertEqual(self.run_setup(), 1)
        self.assertIn('管理员', self.output)
        self.assertEqual(self.peer, dict(PEER, user='developer', home='/Volumes/Home/dev'))
        self.assertTrue(all(call.kwargs['dry_run'] for call in self.install.call_args_list))


if __name__ == '__main__':
    unittest.main()
