import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from helpers import Exec, ROOT, load

claude_mac = load('scripts/vps/claude-mac.py', 'claude_mac')
PEER = 'a' * 64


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
    def run_project_session(self, linked):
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
                        mock.patch('sys.argv', ['claude-mac', '--mac-project', project, '--', '-c']), \
                        mock.patch.object(claude_mac, 'check_routing'), \
                        mock.patch.object(claude_mac.subprocess, 'run',
                                          return_value=subprocess.CompletedProcess([], 0, PEER, '')), \
                        mock.patch.object(claude_mac, 'release_idle_mounts') as release, \
                        mock.patch.object(claude_mac, 'mount_project',
                                          side_effect=lambda _, path, peer: os.chdir(path)) as mount, \
                        mock.patch.object(claude_mac.os, 'execve', side_effect=Exec) as execute:
                    with self.assertRaises(Exec):
                        claude_mac.main()
                    expected = session.resolve()
                    self.assertEqual(Path.cwd(), expected)
                    release.assert_called_once_with(actual.resolve(), expected)
                    mount.assert_called_once_with(project, expected, PEER)
                    env = execute.call_args[0][2]
                    self.assertEqual(env['MAC_PROJECT_MOUNT'], str(expected))
                    self.assertEqual(env['MAC_PROJECT_DIR'], project)
                    self.assertEqual(env['MAC_PROJECT_PEER'], PEER)
                    self.assertEqual(execute.call_args[0][1][-1], '-c')
            finally:
                os.chdir(previous)

    def test_new_deployment_uses_the_project_state_directory(self):
        self.run_project_session(linked=False)

    def test_state_alias_preserves_actual_mount_and_session_paths(self):
        self.run_project_session(linked=True)

    def test_failed_or_ambiguous_peer_check_never_mounts_or_starts_cli(self):
        for result in [subprocess.CompletedProcess([], 255, '', 'auth failed'),
                       subprocess.CompletedProcess([], 0, 'unexpected output', ''),
                       subprocess.TimeoutExpired('mac-project', 25)]:
            with mock.patch('sys.argv', ['claude-mac', '--mac-project', '/Volumes/D/P', '--']), \
                    mock.patch('os.geteuid', return_value=1000), mock.patch.object(claude_mac, 'check_routing'), \
                    mock.patch('subprocess.run', side_effect=[result]), mock.patch('os.execve') as execute, \
                    mock.patch.object(claude_mac, 'mount_project') as mount, self.assertRaisesRegex(SystemExit, '回连'):
                claude_mac.main()
            execute.assert_not_called()
            mount.assert_not_called()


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
        patch = mock.patch.object(Path, 'home', return_value=self.home)
        patch.start()
        self.addCleanup(patch.stop)

    def test_template_requires_supported_cli(self):
        cli = self.home / 'test-cli'
        with mock.patch.dict(os.environ, HOME=str(self.home)):
            for version in ('2.1.295', '2.2.0', '2.1.294', 'unknown'):
                cli.write_text('#!/bin/sh\ntest "$1" = --version || exit 1\necho "' + version + ' (Claude Code)"\n')
                cli.chmod(0o700)
                if version in ('2.1.295', '2.2.0'):
                    claude_mac.check_routing(str(cli))
                else:
                    with self.assertRaisesRegex(RuntimeError, '2.1.295'):
                        claude_mac.check_routing(str(cli))

    def test_failed_silent_and_timed_out_hooks_cannot_pass_preflight(self):
        for code in ('', 'raise SystemExit(1)', 'print("{}")', 'print("not-json")'):
            self.hook.write_text(code)
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, '自检失败'):
                claude_mac.check_hook_script(self.hook, 3)
        self.hook.write_text('import time; time.sleep(5)')
        with self.assertRaises(subprocess.TimeoutExpired):
            claude_mac.check_hook_script(self.hook, 0.2)

    def test_missing_script_and_unsafe_hook_configurations_stop_before_launch(self):
        for changes in ({'onFailure': 'continue'}, {'onFailure': None}, {'async': True}, {'if': 'Bash(ls)'},
                        {'command': 'echo ignored'}):
            data = json.loads(self.template)
            data['hooks']['PreToolUse'][0]['hooks'][0].update(changes)
            self.settings.write_text(json.dumps(data))
            with self.subTest(changes=changes), self.assertRaisesRegex(RuntimeError, 'Hook'):
                claude_mac.check_routing('cli')
        self.settings.write_text(self.template)
        self.hook.unlink()
        with self.assertRaisesRegex(RuntimeError, '缺失'):
            claude_mac.check_routing('cli')

    def test_overrides_cannot_turn_off_routing(self):
        self.settings.write_text('{"disableAllHooks":true}')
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
        self.source = 'mac-project-' + self.session.name + '-' + PEER
        self.mount = {self.session: ('fuse.sshfs', self.source)}
        self.project = '/Volumes/D/P'

    def test_read_only_probe_does_not_create_a_file(self):
        self.assertIsNone(claude_mac.probe_mount(self.session))
        self.assertEqual(list(self.session.iterdir()), [])
        self.assertTrue(claude_mac.probe_mount(self.session / 'missing'))
        with mock.patch('subprocess.run', side_effect=subprocess.TimeoutExpired('stat', 12)):
            self.assertIn('超时', claude_mac.probe_mount(self.session))

    def test_reuse_healthy_mount_without_unmounting(self):
        with mock.patch.object(claude_mac, 'mounts', return_value=self.mount), \
                mock.patch.object(claude_mac, 'needs_cache_upgrade', return_value=False), \
                mock.patch.object(claude_mac, 'probe_mount', return_value=None), \
                mock.patch('subprocess.run') as run, mock.patch('os.chdir') as enter:
            claude_mac.mount_project(self.project, self.session, PEER)
        run.assert_not_called()
        enter.assert_called_once_with(self.session)

    def test_stale_or_previous_peer_mount_is_normally_remounted_once(self):
        for source in (self.source, 'mac-project-' + self.session.name, self.source[:-1] + 'c'):
            previous = {self.session: ('fuse.sshfs', source)}
            probes = ['disconnected', None] if source == self.source else [None]
            with self.subTest(source=source), mock.patch.object(claude_mac, 'mounts',
                    side_effect=[previous, previous, {}, self.mount]), \
                    mock.patch.object(claude_mac, 'needs_cache_upgrade', return_value=False), \
                    mock.patch.object(claude_mac, 'probe_mount', side_effect=probes), \
                    mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as run, \
                    mock.patch('os.chdir'):
                claude_mac.mount_project(self.project, self.session, PEER)
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(len(commands), 2)
            self.assertEqual(commands[0], ['/usr/bin/fusermount3', '-u', str(self.session)])
            self.assertEqual(commands[1][0], '/usr/bin/sshfs')
            self.assertIn('fsname=' + self.source, commands[1][-1])

    def test_busy_mount_survives_and_blocks_new_session(self):
        with mock.patch.object(claude_mac, 'mounts', return_value=self.mount), \
                mock.patch.object(claude_mac, 'needs_cache_upgrade', return_value=False), \
                mock.patch.object(claude_mac, 'probe_mount', return_value='超时'), \
                mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 1, '', 'busy')) as run, \
                self.assertRaisesRegex(RuntimeError, '无法正常卸载'):
            claude_mac.mount_project(self.project, self.session, PEER)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0], ['/usr/bin/fusermount3', '-u', str(self.session)])

    def test_foreign_mount_never_unmounted(self):
        foreign = {self.session: ('fuse.sshfs', 'another-source')}
        with mock.patch.object(claude_mac, 'mounts', return_value=foreign), mock.patch('subprocess.run') as run:
            claude_mac.release_idle_mounts(self.session.parent.parent, None)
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
                mock.patch.object(claude_mac, 'needs_cache_upgrade', return_value=False), \
                mock.patch.object(claude_mac, 'probe_mount', return_value=None), mock.patch('os.chdir'), \
                self.assertRaisesRegex(RuntimeError, '拒绝'):
            claude_mac.mount_project(self.project, self.session, PEER)


class CacheOutdated(unittest.TestCase):
    current = [option.encode() for option in claude_mac.CACHE_OPTIONS] + [b'reconnect', b'nodev']

    def test_current_policy_is_kept(self):
        self.assertFalse(claude_mac.cache_outdated(self.current))

    def test_old_or_content_caching_mounts_are_upgraded(self):
        self.assertTrue(claude_mac.cache_outdated(self.current + [b'auto_cache']))
        self.assertTrue(claude_mac.cache_outdated([o for o in self.current if o != b'direct_io']))
        self.assertTrue(claude_mac.cache_outdated([b'dir_cache=no', b'attr_timeout=0']))


class SessionEnv(unittest.TestCase):
    wrappers = '/home/claude/.local/libexec/claude-mac'
    base = {'PATH': '/home/claude/.local/bin:/usr/bin', 'HOME': '/home/claude'}

    def test_mac_project_sessions_get_project_variables_and_the_git_wrapper(self):
        env = claude_mac.session_env(self.base, self.wrappers, '/Volumes/ExampleDisk/p', '/m/abc')
        self.assertEqual((env['MAC_PROJECT_DIR'], env['MAC_PROJECT_MOUNT']), ('/Volumes/ExampleDisk/p', '/m/abc'))
        self.assertEqual(env['PATH'], self.wrappers + ':/home/claude/.local/bin:/usr/bin')
        self.assertEqual(env['HOME'], '/home/claude')
        self.assertEqual(env['USE_BUILTIN_RIPGREP'], '0')

    def test_other_sessions_drop_both_even_when_inherited(self):
        inherited = dict(self.base, MAC_PROJECT_DIR='/x', MAC_PROJECT_MOUNT='/y', USE_BUILTIN_RIPGREP='0',
                         PATH=self.wrappers + ':' + self.base['PATH'])
        env = claude_mac.session_env(inherited, self.wrappers)
        self.assertNotIn('MAC_PROJECT_DIR', env)
        self.assertNotIn('MAC_PROJECT_MOUNT', env)
        self.assertNotIn('USE_BUILTIN_RIPGREP', env)
        self.assertEqual(env['PATH'], self.base['PATH'])


if __name__ == '__main__':
    unittest.main()
