import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from helpers import Exec, ROOT, load

claude_mac = load('scripts/vps/claude-mac.py', 'claude_mac')
PEER = 'a' * 64
LIMITS = {'blockReadsOutsideWorkingDirectories': True, 'blockWritesOutsideWorkingDirectories': True}
HINT = ['--append-system-prompt', '当前项目命令运行于 macOS，使用 Bash 3.2 和 BSD 命令行工具。']


class TooBroad(unittest.TestCase):
    def test_roots_homes_and_whole_disks_are_refused(self):
        for path in ('/', '/Users', '/Users/example', '/Users/example/', '/Volumes', '/Volumes/ExampleDisk', '/tmp'):
            with self.subTest(path=path):
                self.assertTrue(claude_mac.too_broad(path))

    def test_project_directories_are_allowed(self):
        for path in ('/Users/example/code', '/Volumes/ExampleDisk/projects', '/Volumes/示例盘/示例项目/demo app'):
            with self.subTest(path=path):
                self.assertFalse(claude_mac.too_broad(path))


class StateDirectory(unittest.TestCase):
    def run_project_session(self, linked, *cli_args, hint=True):
        project = '/Volumes/示例盘/示例项目/demo app'
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary, 'home')
            home.mkdir()
            control = home / 'claude-vps-mac'
            actual = Path(temporary, 'existing-state') if linked else control
            actual.mkdir()
            if linked:
                control.symlink_to(actual, target_is_directory=True)
            session = actual / 'projects' / hashlib.sha256(project.encode()).hexdigest()
            session.mkdir(parents=True)
            try:
                with mock.patch.object(claude_mac.Path, 'home', return_value=home), \
                        mock.patch.object(claude_mac.os, 'geteuid', return_value=1000), \
                        mock.patch('sys.argv', ['claude-mac', '--mac-project', project, '--grant', 'e' * 64 + '.' + 'f' * 32, '--', *cli_args]), \
                        mock.patch.object(claude_mac, 'check_routing', return_value='Bash|Monitor'), \
                        mock.patch.object(claude_mac, 'watch_exit') as watch, \
                        mock.patch.object(claude_mac, 'register_view') as register, \
                        mock.patch.object(claude_mac, 'active_sessions', return_value=[]), \
                        mock.patch.object(claude_mac.subprocess, 'run',
                                          return_value=subprocess.CompletedProcess([], 0, PEER, '')), \
                        mock.patch.object(claude_mac, 'private_projects') as isolate, \
                        mock.patch.object(claude_mac, 'release_idle_mounts') as release, \
                        mock.patch.object(claude_mac, 'mount_project',
                                          side_effect=lambda _, path, peer: os.chdir(path)) as mount, \
                        mock.patch.object(claude_mac.os, 'execve', side_effect=Exec) as execute:
                    with self.assertRaises(Exec):
                        claude_mac.main()
                    expected = session.resolve()
                    self.assertEqual(Path.cwd(), expected)
                    isolate.assert_called_once_with(expected)
                    release.assert_called_once_with(actual.resolve(), expected, PEER)
                    mount.assert_called_once_with(project, expected, PEER)
                    watch.assert_called_once_with(actual.resolve(), expected, PEER)
                    register.assert_called_once_with(watch.return_value)
                    env = execute.call_args[0][2]
                    self.assertIn('CVM_SESSION_ID', env)
                    self.assertNotIn('e' * 64, env['CVM_GRANT'])
                    self.assertEqual(env['CVM_GRANT'], claude_mac.tool_ticket('e' * 64 + '.' + 'f' * 32))
                    self.assertEqual(env['MAC_PROJECT_MOUNT'], str(expected))
                    self.assertEqual(env['MAC_PROJECT_DIR'], project)
                    self.assertEqual(env['MAC_PROJECT_PEER'], PEER)
                    self.assertEqual(env['CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS'], '1')
                    args = execute.call_args[0][1]
                    self.assertEqual(args[1:], (HINT if hint else []) + list(cli_args))
                    for path in (project, str(expected), '示例盘', 'demo app'):
                        self.assertNotIn(path, ' '.join(args))
            finally:
                os.chdir(previous)

    def test_new_deployment_uses_the_project_state_directory(self):
        self.run_project_session(linked=False)

    def test_version_only_still_verifies_mac_but_never_changes_any_mount(self):
        for flag in ('--version', '-v'):
            project = '/Volumes/Example/Test'
            with self.subTest(flag=flag), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.dict(os.environ, HOME=tmp, SSH_CONNECTION='sample'), \
                    mock.patch('sys.argv', ['claude-mac', '--mac-project', project, '--grant', 'e' * 64 + '.' + 'f' * 32, '--', flag]), \
                    mock.patch('os.geteuid', return_value=1000), mock.patch('os.chdir'), \
                    mock.patch.object(claude_mac, 'check_routing') as routing, \
                    mock.patch.object(claude_mac, 'mount_project') as mount, \
                    mock.patch.object(claude_mac, 'release_idle_mounts') as release, \
                    mock.patch.object(claude_mac, 'watch_exit') as watch, \
                    mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, PEER)) as check, \
                    mock.patch('os.execve', side_effect=Exec) as execute:
                (Path(tmp) / 'claude-vps-mac').mkdir()
                with self.assertRaises(Exec):
                    claude_mac.main()
                routing.assert_called_once()
                self.assertEqual(check.call_args.args[0], ['/usr/local/bin/mac-project', 'check', project])
                mount.assert_not_called()
                release.assert_not_called()
                watch.assert_not_called()
                cli, args, env = execute.call_args.args
                self.assertEqual(args, [cli, flag])
                self.assertTrue({'MAC_PROJECT_DIR', 'CVM_GRANT', 'SSH_CONNECTION'}.isdisjoint(env))

    def test_version_or_help_in_prompt_still_registers_a_real_session(self):
        self.run_project_session(False, '--', '--version')
        self.run_project_session(False, '-p', '--help')

    def test_state_alias_preserves_actual_mount_and_session_paths(self):
        self.run_project_session(True, '-c')

    def test_explicit_prompt_passes_through_once(self):
        for options in [('--append-system-prompt', '只检查测试', '--resume', 'sample'),
                        ('--system-prompt=自定义',), ('--system-prompt-file', 'rules.md'),
                        ('-c', '--append-system-prompt-file=extra.md')]:
            with self.subTest(options=options):
                self.run_project_session(False, *options, hint=False)

    def test_prompt_flag_after_option_terminator_is_user_text(self):
        self.run_project_session(False, '--', '--append-system-prompt')
        self.run_project_session(False, '--', '--settings', 'example', '--add-dir')

    def test_direct_vps_preserves_arguments_without_project_settings_or_checks(self):
        for options in ([], ['-c'], ['--settings', 'personal.json', '--add-dir', 'other']):
            with self.subTest(options=options), mock.patch('sys.argv', ['claude-mac', *options]), \
                    mock.patch('os.geteuid', return_value=1000), mock.patch('os.chdir'), \
                    mock.patch.object(claude_mac, 'check_routing') as check, \
                    mock.patch('os.execve', side_effect=Exec) as execute:
                with self.assertRaises(Exec):
                    claude_mac.main()
                check.assert_not_called()
                cli, argv, env = execute.call_args.args
                self.assertEqual(argv, [cli, *options])
                self.assertNotIn('MAC_PROJECT_MOUNT', env)

    def test_project_passes_personal_settings_without_adding_or_overriding_permissions(self):
        permissions = {'defaultMode': 'bypassPermissions', 'allow': ['Read(./src/**)'], 'deny': ['Read(./.env)']}
        for values in ({}, LIMITS, dict.fromkeys(LIMITS, False)):
            content = json.dumps({'permissions': {**permissions, **values}}, indent=2)
            self.run_project_session(False, '-c', '--settings', content)
            self.run_project_session(False, '--settings=' + content, '--system-prompt=custom', hint=False)

    def test_project_passes_settings_file_by_path_and_never_copies_content_into_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'settings.json'
            content = json.dumps({'env': {'CUSTOM': 'private-sample' + 'x' * 140000}})
            source.write_text(content)
            self.run_project_session(False, '--settings', str(source), '--resume', 'sample')
            self.run_project_session(False, '--settings=' + str(source), '--version')
            self.assertEqual(source.read_text(), content)
            self.assertEqual(list(Path(tmp).iterdir()), [source])

    def test_invalid_or_ambiguous_project_settings_stop_launch(self):
        for options in (['--settings', '{}', '--settings={}'], ['--settings'], ['--settings={"permissions":null}'],
                        ['--add-dir', 'outside'], ['--add-dir=outside'],
                        ['--settings', '{"permissions":{"additionalDirectories":["/tmp"]}}']):
            with self.subTest(options=options), self.assertRaises(RuntimeError):
                claude_mac.cli_command('cli', options, project=True)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.json'
            path.write_text(json.dumps({'x': 'x' * (2 * 1024 * 1024)}))
            with self.assertRaisesRegex(RuntimeError, '2 MiB'):
                claude_mac.cli_command('cli', ['--settings', str(path)], project=True)

    def test_resume_keeps_cli_snapshot_default_and_respects_explicit_override(self):
        for options in [('--continue',), ('--resume', 'example-session'),
                        ('--resume', 'example-session', '--system-prompt-snapshot', 'off')]:
            with self.subTest(options=options):
                self.run_project_session(False, *options)

    def test_no_project_launch_with_an_old_or_missing_grant(self):
        for flags in ([], ['--grant', 'bogus'], ['--grant', 'a' * 64]):
            with mock.patch('sys.argv', ['claude-mac', '--mac-project', '/Volumes/D/P', *flags, '--']), \
                    mock.patch('os.geteuid', return_value=1000), mock.patch('subprocess.run') as run, \
                    self.assertRaisesRegex(SystemExit, '授权'):
                claude_mac.main()
            run.assert_not_called()

    def test_rollback_busy_never_queues_old_launcher_or_starts_cli(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp), \
                mock.patch('sys.argv', ['claude-mac', '--mac-project', '/Volumes/D/P', '--grant', 'a' * 64 + '.' + 'f' * 32, '--']), \
                mock.patch('os.geteuid', return_value=1000), mock.patch.object(claude_mac, 'check_routing') as routing, \
                mock.patch.object(claude_mac, 'mount_project') as mount:
            control = Path(tmp) / 'claude-vps-mac'
            control.mkdir()
            directory = os.open(control, os.O_RDONLY)
            try:
                fcntl.flock(directory, fcntl.LOCK_EX)
                with self.assertRaisesRegex(SystemExit, '维护'):
                    claude_mac.main()
                routing.assert_not_called()
                mount.assert_not_called()
            finally:
                os.close(directory)

    def test_missing_window_confirmation_prevents_mount_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp), \
                mock.patch('sys.argv', ['claude-mac', '--mac-project', '/Volumes/D/P', '--grant', 'a' * 64 + '.' + 'e' * 32, '--']), \
                mock.patch('os.geteuid', return_value=1000), mock.patch.object(claude_mac, 'check_routing'), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, PEER)), \
                mock.patch.object(claude_mac, 'watch_exit', return_value=False), \
                mock.patch.object(claude_mac, 'mount_project') as mount, mock.patch('os.execve') as execute:
            (Path(tmp) / 'claude-vps-mac').mkdir()
            with self.assertRaisesRegex(SystemExit, '未挂载'):
                claude_mac.main()
            mount.assert_not_called()
            execute.assert_not_called()

    def test_no_cli_after_private_view_failure(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, HOME=tmp), \
                mock.patch.object(claude_mac, 'watch_exit') as watch, \
                mock.patch('sys.argv', ['claude-mac', '--mac-project', '/Volumes/D/P', '--grant', 'a' * 64 + '.' + 'f' * 32, '--']), \
                mock.patch('os.geteuid', return_value=1000), mock.patch.object(claude_mac, 'check_routing'), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, PEER)), \
                mock.patch.object(claude_mac, 'mount_project'), mock.patch.object(claude_mac, 'release_idle_mounts'), \
                mock.patch.object(claude_mac, 'private_projects', side_effect=PermissionError()), \
                mock.patch('os.execve') as execute, self.assertRaisesRegex(SystemExit, '隔离项目挂载'):
            (Path(tmp) / 'claude-vps-mac').mkdir()
            claude_mac.main()
        execute.assert_not_called()
        watch.assert_called_once()

    def test_failed_or_ambiguous_peer_check_never_mounts_or_starts_cli(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        (Path(temp.name) / 'claude-vps-mac').mkdir()
        for result in [subprocess.CompletedProcess([], 255, '', 'auth failed'),
                       subprocess.CompletedProcess([], 0, 'unexpected output', ''),
                       subprocess.TimeoutExpired('mac-project', 25)]:
            with mock.patch.dict(os.environ, HOME=temp.name), \
                    mock.patch('sys.argv', ['claude-mac', '--mac-project', '/Volumes/D/P', '--grant', 'e' * 64 + '.' + 'f' * 32, '--']), \
                    mock.patch('os.geteuid', return_value=1000), mock.patch.object(claude_mac, 'check_routing'), \
                    mock.patch('subprocess.run', side_effect=[result]) as run, mock.patch('os.execve') as execute, \
                    mock.patch.object(claude_mac, 'mount_project') as mount, self.assertRaisesRegex(SystemExit, '回连'):
                claude_mac.main()
            execute.assert_not_called()
            mount.assert_not_called()
            self.assertEqual(len(run.call_args_list), 1)


class Routing(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.hook = self.home / '.claude/hooks/route-bash-to-mac.py'
        self.hook.parent.mkdir(parents=True)
        self.hook.write_bytes((ROOT / 'scripts/vps/route-bash-hook.py').read_bytes())
        self.settings = self.home / '.claude/settings.json'
        self.template = (ROOT / 'examples/claude-settings.json').read_text().replace('/home/claude', str(self.home))
        self.settings.write_text(self.template)
        # Simulate a fresh VPS login, independent of the calling project and host policy.
        env = mock.patch.dict(os.environ, clear=True, HOME=str(self.home), PATH=os.environ['PATH'])
        env.start()
        self.addCleanup(env.stop)
        paths = mock.patch.object(claude_mac, 'Path', wraps=Path)
        paths.start().side_effect = lambda p: self.home / 'managed' if p == '/etc/claude-code' else Path(p)
        self.addCleanup(paths.stop)

    def test_version_and_hook_overlap_and_both_must_pass(self):
        import threading
        rendezvous = threading.Barrier(2, timeout=4)
        def version(*args, **kwargs):
            rendezvous.wait()
            return subprocess.CompletedProcess([], 0, '2.1.314 (Claude Code)')
        with mock.patch.object(claude_mac, 'check_hook_script', side_effect=lambda *_: rendezvous.wait()), \
                mock.patch('subprocess.run', side_effect=version):
            self.assertEqual(claude_mac.check_routing('cli'), 'Bash|Monitor')

    def test_routing_still_rejects_project_variables_and_managed_overrides(self):
        with mock.patch.dict(os.environ, MAC_PROJECT_DIR='/sample'), self.assertRaisesRegex(RuntimeError, '路由变量'):
            claude_mac.check_routing('unused')
        managed = self.home / 'managed'
        managed.mkdir()
        (managed / 'managed-settings.json').write_text('{"disableAllHooks":true}')
        with self.assertRaisesRegex(RuntimeError, 'Hook'):
            claude_mac.check_routing('unused')

    def test_template_requires_supported_cli(self):
        cli = self.home / 'test-cli'
        with mock.patch.dict(os.environ, HOME=str(self.home)):
            for version in ('2.1.314', '2.2.0', '2.1.313', 'unknown'):
                cli.write_text('#!/bin/sh\ntest "$1" = --version || exit 1\necho "' + version + ' (Claude Code)"\n')
                cli.chmod(0o700)
                if version in ('2.1.314', '2.2.0'):
                    claude_mac.check_routing(str(cli))
                else:
                    with self.assertRaisesRegex(RuntimeError, '2.1.314'):
                        claude_mac.check_routing(str(cli))

    def test_failed_silent_and_timed_out_hooks_cannot_pass_preflight(self):
        for code in ('', 'raise SystemExit(1)', 'print("{}")', 'print("not-json")'):
            self.hook.write_text(code)
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, '自检失败'):
                claude_mac.check_hook_script(self.hook, 3)
        self.hook.write_text('import time; time.sleep(5)')
        with self.assertRaises(subprocess.TimeoutExpired):
            claude_mac.check_hook_script(self.hook, 0.2)

    def test_result_hook_registration_and_legacy_launch(self):
        settings = json.loads(self.template)
        self.assertTrue(claude_mac.result_hook_ready(settings, self.hook))
        post = settings['hooks'].pop('PostToolUse')[0]
        for groups in ([post, post], [dict(post, matcher='.*')], [{}], None,
                       [dict(post, hooks=[dict(post['hooks'][0], **{'if': 'Bash(pwd)'})])]):
            self.assertFalse(claude_mac.result_hook_ready({'hooks': {'PostToolUse': groups}}, self.hook))
        self.settings.write_text(json.dumps(settings))
        with self.assertRaisesRegex(RuntimeError, 'PostToolUse'):
            claude_mac.check_routing('cli', diagnostic=True)
        cli = self.home / 'test-cli'
        cli.write_text('#!/bin/sh\necho "2.1.314 (Claude Code)"\n')
        cli.chmod(0o700)
        with mock.patch.dict(os.environ, HOME=str(self.home)), mock.patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(claude_mac.check_routing(str(cli)), 'Bash|Monitor')
            self.assertIn('PostToolUse', err.getvalue())

    def test_monitor_preflight_and_legacy_matcher(self):
        cli = self.home / 'test-cli'
        cli.touch(mode=0o700)
        with mock.patch.dict(os.environ, HOME=str(self.home)):
            cli.write_text('#!/bin/sh\necho "2.1.314 (Claude Code)"\n')
            self.assertEqual(claude_mac.check_routing(str(cli)), 'Bash|Monitor')
            self.settings.write_text(self.template.replace('Bash|Monitor', 'Bash'))
            with self.assertRaisesRegex(RuntimeError, 'Monitor'):
                claude_mac.check_routing(str(cli))
            cli.write_text('#!/bin/sh\necho "2.1.296 (Claude Code)"\n')
            with self.assertRaisesRegex(RuntimeError, '2.1.314'):
                claude_mac.check_routing(str(cli))
            self.settings.write_text(self.template)
            self.hook.write_text(self.hook.read_text().replace('event = json.load(sys.stdin)',
                                 "event = json.load(sys.stdin)\n        if event.get('tool_name') == 'Monitor': return"))
            with self.assertRaisesRegex(RuntimeError, 'Monitor 路由脚本自检失败'):
                claude_mac.check_routing(str(cli))

    def test_previous_shell_and_direct_hooks_cannot_both_run(self):
        settings = json.loads(self.template)
        for stage, extra in [('PreToolUse', ''), ('PostToolUse', '-I -S ')]:
            entry = settings['hooks'][stage][0]['hooks'][0]
            entry['command'] += ' ' + extra + entry.pop('args')[-1]
        self.settings.write_text(json.dumps(settings))
        cli = self.home / 'test-cli'
        cli.write_text('#!/bin/sh\necho "2.1.353 (Claude Code)"\n')
        cli.chmod(0o700)
        with mock.patch.dict(os.environ, HOME=str(self.home)):
            self.assertEqual(claude_mac.check_routing(str(cli), diagnostic=True), 'Bash|Monitor')
        settings['hooks']['PreToolUse'].extend(json.loads(self.template)['hooks']['PreToolUse'])
        self.settings.write_text(json.dumps(settings))
        with self.assertRaisesRegex(RuntimeError, '唯一'):
            claude_mac.check_routing(str(cli))

    def test_legacy_unconditional_approval_cannot_pass_preflight(self):
        self.hook.write_text(self.hook.read_text().replace("else 'ask'", "else 'allow'"))
        with mock.patch.dict(os.environ, HOME=str(self.home)), self.assertRaisesRegex(RuntimeError, '自检失败'):
            claude_mac.check_hook_script(self.hook, 3)

    def test_missing_script_and_unsafe_hook_configurations_stop_before_launch(self):
        for changes in ({'onFailure': 'continue'}, {'onFailure': None}, {'async': True}, {'if': 'Bash(ls)'},
                        {'command': 'echo ignored'}, {'args': ['-c', 'print(0)']}, {'args': []}):
            data = json.loads(self.template)
            data['hooks']['PreToolUse'][0]['hooks'][0].update(changes)
            self.settings.write_text(json.dumps(data))
            with self.subTest(changes=changes), self.assertRaisesRegex(RuntimeError, 'Hook'):
                claude_mac.check_routing('cli')
        data = json.loads(self.template)
        data['hooks']['PreToolUse'].append({'matcher': 'Bash', 'hooks': [
            {'type': 'command', 'command': 'python3 ~/.claude/hooks/route-bash-to-mac.py'}]})
        self.settings.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, '唯一'):
            claude_mac.check_routing('cli')
        self.settings.write_text(self.template)
        self.hook.unlink()
        with self.assertRaisesRegex(RuntimeError, '缺失'):
            claude_mac.check_routing('cli')

    def test_overrides_cannot_turn_off_routing(self):
        self.settings.write_text('{"disableAllHooks":true}')
        with self.assertRaisesRegex(RuntimeError, 'Git 快照'):
            claude_mac.check_overrides(['--settings', '{"env":{"CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS":"0"}}'])
        for args in (['--safe-mode'], ['--bare'], ['--settings', str(self.settings)],
                     ['--settings={"disableAllHooks":true}'], ['--setting-sources', 'project,local']):
            with self.subTest(args=args), self.assertRaises(RuntimeError):
                claude_mac.check_overrides(args)
        claude_mac.check_overrides(['--setting-sources=user,project', '--', '--bare'])


class MountHealth(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.session = Path(temporary.name, 'projects', 'b' * 64)
        self.session.mkdir(parents=True)
        patch = mock.patch.dict(os.environ, CVM_GRANT='e' * 64)
        patch.start()
        self.addCleanup(patch.stop)
        self.source = claude_mac.mount_source(self.session.name, PEER)
        self.mount = {self.session: ('fuse.sshfs', self.source)}
        self.project = '/Volumes/D/P'

    def test_read_only_probe_does_not_create_a_file(self):
        self.assertIsNone(claude_mac.probe_mount(self.session))
        self.assertEqual(list(self.session.iterdir()), [])
        self.assertTrue(claude_mac.probe_mount(self.session / 'missing'))
        with mock.patch('subprocess.run', side_effect=subprocess.TimeoutExpired('stat', 12)):
            self.assertIn('超时', claude_mac.probe_mount(self.session))

    def test_process_options_must_match_current_mount_generation(self):
        proc = self.session.parent.parent / '123'
        proc.mkdir()
        cmdline = proc / 'cmdline'
        args = [b'/usr/bin/sshfs', b'mac-project:/project', os.fsencode(self.session), b'-o']
        options = ['fsname=' + self.source, *claude_mac.REQUIRED_MOUNT_OPTIONS]
        with mock.patch.object(Path, 'iterdir', return_value=[proc]):
            self.assertTrue(claude_mac.needs_mount_upgrade(self.session, self.source))
            for opts, extra, expected in [(options, [], False), (options, [b'-o', b'no_contain_symlinks'], True),
                                          (options[1:], [], True), (options + ['no_contain_symlinks'], [], True),
                                          ([o for o in options if o != 'contain_symlinks'], [], True)]:
                cmdline.write_bytes(b'\0'.join([*args, ','.join(opts).encode(), *extra, b'']))
                self.assertEqual(claude_mac.needs_mount_upgrade(self.session, self.source), expected)
                self.assertTrue(claude_mac.needs_mount_upgrade(self.session, self.source + 'other'))

    def test_implicit_mount_is_replaced_only_when_idle(self):
        with mock.patch.object(claude_mac, 'needs_mount_upgrade', return_value=True), \
                mock.patch.object(claude_mac, 'project_busy', side_effect=[True, False]), \
                mock.patch.object(claude_mac, 'mounts', side_effect=[self.mount] * 4 + [{}, self.mount]), \
                mock.patch.object(claude_mac, 'probe_mount', return_value=None), mock.patch('os.chdir'), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run:
            with self.assertRaisesRegex(RuntimeError, 'contain_symlinks.*保留现有挂载'):
                claude_mac.mount_project(self.project, self.session, PEER)
            run.assert_not_called()
            claude_mac.mount_project(self.project, self.session, PEER)
            self.assertEqual(run.call_args_list[0].args[0], ['/usr/bin/fusermount3', '-u', str(self.session)])
            self.assertIn('contain_symlinks', run.call_args_list[1].args[0][-1].split(','))

    def test_unsupported_containment_never_retries_unprotected(self):
        failure = subprocess.CompletedProcess([], 1, '', "fuse: unknown option 'contain_symlinks'")
        with mock.patch.object(claude_mac, 'mounts', return_value={}), \
                mock.patch('subprocess.run', return_value=failure) as run, mock.patch('os.chdir') as enter:
            with self.assertRaisesRegex(RuntimeError, 'contain_symlinks.*unknown option'):
                claude_mac.mount_project(self.project, self.session, PEER)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1].split(',').count('contain_symlinks'), 1)
            enter.assert_not_called()

    def test_sshfs_starts_outside_the_first_windows_terminal(self):
        with mock.patch.object(claude_mac, 'mounts', side_effect=[{}, self.mount]), \
                mock.patch.object(claude_mac, 'probe_mount', return_value=None), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run, \
                mock.patch('os.chdir'):
            claude_mac.mount_project(self.project, self.session, PEER)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][0], '/usr/bin/sshfs')
        self.assertIs(run.call_args.kwargs.get('start_new_session'), True)
        self.assertEqual(run.call_args.kwargs['stdin'], subprocess.DEVNULL)

    def test_reuse_healthy_mount_without_unmounting(self):
        with mock.patch.object(claude_mac, 'mounts', return_value=self.mount), \
                mock.patch.object(claude_mac, 'needs_mount_upgrade', return_value=False), \
                mock.patch.object(claude_mac, 'probe_mount', return_value=None), \
                mock.patch('subprocess.run') as run, mock.patch('os.chdir') as enter:
            claude_mac.mount_project(self.project, self.session, PEER)
        run.assert_not_called()
        enter.assert_called_once_with(self.session)

    def test_stale_or_previous_peer_mount_is_normally_remounted_once(self):
        for source in (self.source, 'mac-project-' + self.session.name, self.source.replace(PEER, 'c' * 64)):
            previous = {self.session: ('fuse.sshfs', source)}
            probes = ['disconnected', None] if source == self.source else [None]
            with self.subTest(source=source), mock.patch.object(claude_mac, 'mounts',
                    side_effect=[previous, previous, {}, self.mount]), \
                    mock.patch.object(claude_mac, 'needs_mount_upgrade', return_value=False), \
                    mock.patch.object(claude_mac, 'probe_mount', side_effect=probes), \
                    mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run, \
                    mock.patch('os.chdir'):
                claude_mac.mount_project(self.project, self.session, PEER)
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(len(commands), 2)
            self.assertEqual(commands[0], ['/usr/bin/fusermount3', '-u', str(self.session)])
            self.assertEqual(commands[1][0], '/usr/bin/sshfs')
            self.assertIn('fsname=' + self.source, commands[1][-1])

    def test_expired_generation_detaches_even_with_an_old_cwd_and_reopens(self):
        with mock.patch.dict(os.environ, CVM_GRANT='d' * 64):
            old = {self.session: ('fuse.sshfs', claude_mac.mount_source(self.session.name, PEER))}
        with mock.patch.object(claude_mac, 'mounts', side_effect=[old, old, old, {}, self.mount]), \
                mock.patch.object(claude_mac, 'probe_mount', return_value=None) as probe, \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, PEER)) as run, \
                mock.patch('os.chdir'):
            claude_mac.mount_project(self.project, self.session, PEER)
        self.assertEqual(run.call_args_list[0].args[0], ['/usr/local/bin/mac-project', 'check', self.project])
        self.assertEqual(run.call_args_list[1].args[0], ['/usr/bin/fusermount3', '-uz', str(self.session)])
        self.assertEqual(run.call_args_list[2].args[0][0], '/usr/bin/sshfs')
        self.assertNotIn('e' * 64, self.source)
        probe.assert_called_once_with(self.session)

    def test_delayed_old_launch_never_detaches_the_newer_mount(self):
        with mock.patch.dict(os.environ, CVM_GRANT='0' * 64), \
                mock.patch.object(claude_mac, 'mounts', return_value=self.mount), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1)) as run, \
                self.assertRaisesRegex(RuntimeError, '授权'):
            claude_mac.mount_project(self.project, self.session, PEER)
        self.assertEqual([c.args[0][0] for c in run.call_args_list], ['/usr/local/bin/mac-project'])

    def test_busy_mount_survives_and_blocks_new_session(self):
        with mock.patch.object(claude_mac, 'mounts', return_value=self.mount), \
                mock.patch.object(claude_mac, 'needs_mount_upgrade', return_value=False), \
                mock.patch.object(claude_mac, 'probe_mount', return_value='超时'), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1, '', 'busy')) as run, \
                self.assertRaisesRegex(RuntimeError, '无法正常卸载'):
            claude_mac.mount_project(self.project, self.session, PEER)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ['/usr/bin/fusermount3', '-u', str(self.session)])

    def test_cleanup_skips_starting_then_registered_project_even_after_private_bind(self):
        control = self.session.parent.parent
        mount = claude_mac.project_mount(control, os.fsencode(self.project), PEER)
        table = {mount: ('fuse.sshfs', claude_mac.mount_source(mount.name, PEER))}
        (control / 'mounts').mkdir()
        with mock.patch.object(claude_mac, 'mounts', return_value=table), \
                mock.patch.object(claude_mac, 'active_sessions', return_value=[]) as active, \
                mock.patch('subprocess.run') as run:
            with (control / 'mounts' / (mount.name + '.lock')).open('a') as starting:
                fcntl.flock(starting, fcntl.LOCK_SH)
                claude_mac.release_idle_mounts(control, self.session, PEER)
                active.assert_not_called()
                active.return_value = [{'project': self.project, 'pid': 100}]
            claude_mac.release_idle_mounts(control, self.session, PEER)
            with mock.patch.object(claude_mac, 'needs_mount_upgrade', return_value=False), \
                    mock.patch.object(claude_mac, 'probe_mount', return_value='timeout'), \
                    self.assertRaisesRegex(RuntimeError, '保留现有挂载'):
                claude_mac.mount_project(self.project, mount, PEER)
            run.assert_not_called()
            active.return_value = []
            claude_mac.release_idle_mounts(control, self.session, PEER)
            self.assertEqual(run.call_args.args[0], ['/usr/bin/fusermount3', '-u', str(mount)])

    def test_foreign_mount_never_unmounted(self):
        foreign = {self.session: ('fuse.sshfs', 'another-source')}
        with mock.patch.object(claude_mac, 'mounts', return_value=foreign), mock.patch('subprocess.run') as run:
            claude_mac.release_idle_mounts(self.session.parent.parent, None, PEER)
            with self.assertRaisesRegex(RuntimeError, '其他文件系统'):
                claude_mac.mount_project(self.project, self.session, PEER)
        run.assert_not_called()

    def test_mountinfo_decodes_spaces_and_only_matches_our_source(self):
        line = r'34 1 1:2 / /home/example/old\040state/projects/' + self.session.name
        with mock.patch.object(Path, 'read_text', return_value=line + ' rw - fuse.sshfs ' + self.source + ' rw\n'):
            mounts = claude_mac.mounts()
        point = Path('/home/example/old state/projects', self.session.name)
        self.assertTrue(claude_mac.owned(point, mounts[point]))

    def test_new_mount_probe_failure_does_not_loop(self):
        with mock.patch.object(claude_mac, 'mounts', return_value={}), \
                mock.patch.object(claude_mac, 'probe_mount', return_value='超时'), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run, \
                mock.patch('os.chdir') as enter, self.assertRaisesRegex(RuntimeError, '新挂载不可用'):
            claude_mac.mount_project(self.project, self.session, PEER)
        self.assertEqual(run.call_count, 1)
        enter.assert_not_called()

    def test_lost_mount_stops_before_using_local_directory(self):
        with mock.patch.object(claude_mac, 'mounts', side_effect=[self.mount, {}]), \
                mock.patch.object(claude_mac, 'needs_mount_upgrade', return_value=False), \
                mock.patch.object(claude_mac, 'probe_mount', return_value=None), mock.patch('os.chdir'), \
                self.assertRaisesRegex(RuntimeError, '拒绝'):
            claude_mac.mount_project(self.project, self.session, PEER)


class SessionView(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'linux' and os.environ.get('CVM_TEST_NAMESPACE') == '1',
                         'requires Linux with unprivileged user and mount namespaces')
    def test_private_mount_view_uses_same_ids_and_isolates_siblings(self):
        # Run only in a disposable Linux test environment allowing user namespaces.
        program = """
import os, runpy, subprocess, sys
from pathlib import Path
launcher = runpy.run_path(sys.argv[1])
root = Path.cwd()
identity = (os.getuid(), os.getgid())
launcher['enter_project'](root)
assert identity == (os.getuid(), os.getgid())
assert list(root.parent.iterdir()) == [root]
rules = root.parent.parent / '.claude/CLAUDE.md'
assert rules.read_text() == 'original'
rules.write_text('updated')
assert Path('file').read_text() == root.name
assert not (root.parent / sys.argv[2] / 'file').exists()
Path('result').write_text(root.name)
bridge = runpy.run_path(sys.argv[3])
ssh_options = bridge['ssh_options']
ssh_options.__globals__['SSH_CONFIG'] = Path(sys.argv[4])
result = subprocess.run([*ssh_options(''), '-G', 'mac-project'], stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, text=True, check=True)
assert 'hostname 100.64.0.2' in result.stdout.splitlines()
"""
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp).resolve() / 'config'
            config.write_text('Host mac-project\n    HostName 100.64.0.2\n    User example\n')
            config.chmod(0o600)
            projects = [config.parent / 'projects' / key for key in ('one', 'two')]
            for project in projects:
                project.mkdir(parents=True)
                (project / 'file').write_text(project.name)
            for project, other in zip(projects, reversed(projects)):
                rules = config.parent / '.claude/CLAUDE.md'
                rules.parent.mkdir(exist_ok=True)
                rules.write_text('original')
                subprocess.run([sys.executable, '-I', '-B', '-c', program, claude_mac.__file__, other.name,
                                ROOT / 'scripts/vps/mac-project.py', config],
                               cwd=project, timeout=15, check=True)
                self.assertEqual(rules.read_text(), 'updated')
                self.assertEqual((project / 'result').read_text(), project.name)
                self.assertTrue((other / 'file').is_file())
                self.assertEqual(set(project.parent.iterdir()), set(projects))


class MountOptions(unittest.TestCase):
    current = [option.encode() for option in claude_mac.REQUIRED_MOUNT_OPTIONS] + [b'nodev']

    def test_current_policy_is_kept(self):
        self.assertFalse(claude_mac.mount_options_outdated(self.current))
        self.assertIn(b'contain_symlinks', self.current)
        self.assertTrue(claude_mac.mount_options_outdated([o for o in self.current if o != b'reconnect']))
        for option in (b'no_contain_symlinks', b'follow_symlinks', b'transform_symlinks'):
            self.assertTrue(claude_mac.mount_options_outdated(self.current + [option]))

    def test_old_or_content_caching_mounts_are_upgraded(self):
        self.assertTrue(claude_mac.mount_options_outdated(self.current + [b'auto_cache']))
        self.assertTrue(claude_mac.mount_options_outdated([o for o in self.current if o != b'direct_io']))
        self.assertTrue(claude_mac.mount_options_outdated([b'dir_cache=no', b'attr_timeout=0']))


class SessionEnv(unittest.TestCase):
    wrappers = '/home/claude/.local/libexec/claude-mac'
    base = {'PATH': '/home/claude/.local/bin:/usr/bin', 'HOME': '/home/claude'}

    def test_automatic_prompt_is_only_the_command_hint_and_absent_from_example(self):
        self.assertEqual(claude_mac.cli_command('claude', [], project=True), ['claude', *HINT])
        sample = (ROOT / 'examples/CLAUDE.md').read_text().lower()
        for marker in ('mac', 'vps', 'ssh', 'hook', '挂载', '设备'):
            self.assertNotIn(marker, sample)

    def test_cli_does_not_inherit_client_ssh_details_or_forwarded_agent(self):
        keys = ('SSH_CLIENT', 'SSH_CONNECTION', 'SSH_TTY', 'SSH_AUTH_SOCK')
        base = dict(self.base, **dict.fromkeys(keys, 'test-only'))
        env = claude_mac.session_env(base, self.wrappers, '/project', '/mount')
        self.assertFalse(set(env).intersection(keys))
        self.assertTrue(all(base[k] == 'test-only' for k in keys))

    def test_mac_project_sessions_get_project_variables_and_the_git_wrapper(self):
        env = claude_mac.session_env(dict(self.base, CVM_REQUIRE_MAC_ROUTE='1'), self.wrappers,
                                     '/Volumes/ExampleDisk/p', '/m/abc')
        self.assertNotIn('CVM_REQUIRE_MAC_ROUTE', env)
        self.assertEqual((env['MAC_PROJECT_DIR'], env['MAC_PROJECT_MOUNT']), ('/Volumes/ExampleDisk/p', '/m/abc'))
        self.assertEqual(env['PATH'], self.wrappers + ':/home/claude/.local/bin:/usr/bin')
        self.assertEqual(env['HOME'], '/home/claude')
        self.assertEqual(env['USE_BUILTIN_RIPGREP'], '0')
        self.assertEqual(env['CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS'], '1')
        self.assertNotIn('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS', self.base)
        self.assertFalse(any(k.startswith('GIT_') for k in env))

    def test_other_sessions_drop_both_even_when_inherited(self):
        inherited = dict(self.base, CVM_SESSION_ID='123', MAC_PROJECT_DIR='/x', MAC_PROJECT_MOUNT='/y', USE_BUILTIN_RIPGREP='0',
                         PATH=self.wrappers + ':' + self.base['PATH'])
        env = claude_mac.session_env(inherited, self.wrappers)
        self.assertNotIn('MAC_PROJECT_DIR', env)
        self.assertNotIn('CVM_SESSION_ID', env)
        self.assertNotIn('MAC_PROJECT_MOUNT', env)
        self.assertNotIn('USE_BUILTIN_RIPGREP', env)
        self.assertNotIn('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS', env)
        self.assertEqual(env['PATH'], self.base['PATH'])


class ActiveSessions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.control = Path(temp.name)
        self.project = '/Volumes/示例盘/项目/demo app'
        key = hashlib.sha256(self.project.encode()).hexdigest()
        self.mount = self.control / 'projects' / key

    def test_session_is_not_duplicated_by_children_or_retained_after_exit(self):
        proc = self.control / 'proc'
        proc.mkdir()
        records = self.control / 'session-pids'
        records.mkdir()
        for pid in ('22', '23', '24', '25', '26'):
            folder = proc / pid
            folder.mkdir()
            if pid == '26':
                (folder / 'environ').mkdir()  # Trying to read an unregistered PID would fail.
                continue
            label = pid + '-' + 'a' * 32
            (records / label).touch()
            if pid == '25':
                continue  # Exited before the snapshot was read.
            marker = '22-' + 'a' * 32 if pid == '23' else label
            mount = self.mount if pid != '24' else self.control
            fields = ['IGNORED=private', 'MAC_PROJECT_DIR=' + self.project, 'MAC_PROJECT_MOUNT=' + str(mount),
                      'CVM_SESSION_ID=' + marker]
            (folder / 'environ').write_bytes(('\0'.join(fields) + '\0').encode())
        self.assertEqual(claude_mac.active_sessions(self.control, proc), [{'pid': 22, 'project': self.project}])
        (proc / '22/environ').unlink()
        self.assertEqual(claude_mac.active_sessions(self.control, proc), [])
        self.assertEqual(len(list(records.iterdir())), 4)
        self.assertEqual(claude_mac.active_sessions(self.control, proc, prune=True), [])
        self.assertEqual([p.name for p in records.iterdir()], ['24-' + 'a' * 32])

    def test_same_project_warns_without_blocking_or_leaking_other_paths(self):
        records = [{'pid': 37, 'project': self.project}]
        for name, warn in [(self.project, True), (self.project + '-other', False)]:
            with mock.patch.object(claude_mac, 'private_projects') as isolate, \
                    mock.patch.object(claude_mac, 'active_sessions', side_effect=lambda *a, **kw:
                                      [] if isolate.called else records), \
                    mock.patch('sys.stderr', new_callable=io.StringIO) as stderr, \
                    mock.patch('os.execve', side_effect=Exec), self.assertRaises(Exec):
                claude_mac.launch_session(self.control, ['cli'], {'MAC_PROJECT_DIR': name,
                                                                 'MAC_PROJECT_MOUNT': str(self.mount)})
            isolate.assert_called_once_with(self.mount)
            self.assertEqual('PID 37' in stderr.getvalue(), warn)
            self.assertNotIn(self.project, stderr.getvalue())
            self.assertEqual(list((self.control / 'session-pids').iterdir()), [])

    def test_exec_preserves_marker_and_releases_startup_lock(self):
        # Use real sibling user namespaces on the opt-in Linux test host.
        proc = Path('/proc') if sys.platform == 'linux' else self.control / 'proc'
        child = """
import os, sys
from pathlib import Path
marker = os.environ['CVM_SESSION_ID']
assert marker.startswith(str(os.getpid()) + '-')
if sys.platform != 'linux':
    # Mirror only the three non-secret fields used by the Linux reader.
    directory = Path(sys.argv[1]) / str(os.getpid())
    directory.mkdir(parents=True)
    fields = [k + '=' + os.environ[k] for k in ('MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT', 'CVM_SESSION_ID')]
    (directory / 'environ').write_bytes(chr(0).join(fields).encode())
print("ready", flush=True)
sys.stdin.read()
if sys.platform != 'linux':
    (directory / 'environ').unlink()
"""
        code = """
import os, runpy, sys
from pathlib import Path
launcher = runpy.run_path(sys.argv[1])
env = launcher['session_env']({}, '/test', sys.argv[3], sys.argv[4])
if sys.platform == 'linux' and os.environ.get('CVM_TEST_NAMESPACE') == '1':
    os.chdir(sys.argv[4])
else:
    launcher['launch_session'].__globals__['private_projects'] = lambda path: None
if sys.platform != 'linux':
    launcher['active_sessions'].__defaults__ = (Path(sys.argv[6]),)
launcher['launch_session'](Path(sys.argv[2]), [sys.executable, '-c', sys.argv[5], sys.argv[6]], env)
"""
        self.mount.mkdir(parents=True)
        argv = [sys.executable, '-c', code, str(ROOT / 'scripts/vps/claude-mac.py'),
                str(self.control), self.project, str(self.mount), child, str(proc)]

        def stop(job):
            if job.poll() is None:
                job.kill()
            job.communicate(timeout=5)

        import selectors
        jobs = []
        for _ in range(2):
            job = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            jobs.append(job)
            self.addCleanup(stop, job)
            with selectors.DefaultSelector() as events:
                events.register(job.stdout, selectors.EVENT_READ)
                self.assertTrue(events.select(5))
                self.assertEqual(job.stdout.readline(), b'ready\n')
        found = claude_mac.active_sessions(self.control, proc)
        self.assertEqual({item['pid'] for item in found}, {job.pid for job in jobs})
        warning = jobs[1].communicate(timeout=5)[1]
        self.assertIn('同一项目已有会话'.encode(), warning)
        self.assertIn(str(jobs[0].pid).encode(), warning)
        jobs[0].communicate(timeout=5)
        self.assertEqual(claude_mac.active_sessions(self.control, proc), [])


if __name__ == '__main__':
    unittest.main()
