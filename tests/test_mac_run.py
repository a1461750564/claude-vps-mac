import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock

from helpers import Exec, load

mac_run = load('scripts/vps/mac-run.py', 'mac_run')
PROJECT = '/Volumes/示例盘/示例项目/demo app'
MOUNT = '/home/claude/claude-vps-mac/projects/abc'


class Plan(unittest.TestCase):
    def test_project_root_and_exported_variables(self):
        target, command = mac_run.plan(PROJECT, MOUNT, MOUNT, 'pwd')
        self.assertEqual(target, PROJECT)
        first, rest = command.split('\n', 1)
        self.assertEqual(rest, 'pwd')
        self.assertEqual(shlex.split(first), ['export', 'MAC_PROJECT_DIR=' + PROJECT, 'MAC_PROJECT_MOUNT=' + PROJECT])

    def test_exported_variables_survive_a_real_shell(self):
        _, command = mac_run.plan(PROJECT, MOUNT, MOUNT, 'printf "%s|%s" "$MAC_PROJECT_DIR" "$MAC_PROJECT_MOUNT"')
        output = subprocess.run(['/bin/bash', '-c', command], capture_output=True, text=True, check=True).stdout
        self.assertEqual(output, PROJECT + '|' + PROJECT)

    def test_subdirectory_maps_to_the_same_mac_subdirectory(self):
        self.assertEqual(mac_run.plan(PROJECT, MOUNT, MOUNT + '/src/app', 'ls')[0], PROJECT + '/src/app')

    def test_redirection_and_read_address_the_same_file_in_bash(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ('demo', 'demo app', "Sam's repo", '项目 (client)', 'demo "$USER" `id` \\'):
                project = root / name
                project.mkdir()
                for quote in ('', '"', "'"):
                    with self.subTest(name=name, quote=quote):
                        path = quote + MOUNT + '/state.txt' + quote
                        _, command = mac_run.plan(str(project), MOUNT, MOUNT,
                                                  'printf ok > ' + path + '; cat ' + path)
                        result = subprocess.run(['/bin/bash', '-c', command], cwd=project,
                                                capture_output=True, text=True, check=True)
                        self.assertEqual(result.stdout, 'ok')
                        self.assertEqual((project / 'state.txt').read_text(), 'ok')
                        (project / 'state.txt').unlink()
                self.assertEqual(list(root.iterdir()), [project])
                project.rmdir()

    def test_only_literal_mount_prefixes_are_mapped(self):
        other = 'cat ' + MOUNT + '-other/a ' + '/tmp' + MOUNT + '/nested ' + MOUNT + '+backup ' + MOUNT + '@old'
        self.assertEqual(mac_run.map_paths(other, MOUNT, PROJECT), other)
        raw = 'echo "hello" # a comment with an apostrophe\'\nprintf "%s" --dir=' + MOUNT + '/a'
        _, command = mac_run.plan(PROJECT, MOUNT, MOUNT, raw)
        self.assertEqual(subprocess.check_output(['/bin/bash', '-c', command], text=True),
                         'hello\n--dir=' + PROJECT + '/a')

    def test_ambiguous_shell_context_is_refused_before_writing(self):
        for raw in ('echo "$(cat %s)"', 'cat <<EOF\n%s\nEOF', "echo $'%s'", 'cat "%s',
                    "bash -c 'printf ok > %s/file'", "env A=1 /bin/sh -lc 'cat %s/file'",
                    "bash -o pipefail -c 'printf ok > %s/file'", "eval 'cat %s/file'"):
            with self.subTest(raw=raw), self.assertRaises(SystemExit):
                mac_run.plan(PROJECT, MOUNT, MOUNT, raw % MOUNT)
        plain = 'echo "$(pwd)" > "$MAC_PROJECT_DIR/state.txt"'
        self.assertTrue(mac_run.plan(PROJECT, MOUNT, MOUNT, plain)[1].endswith(plain))
        for raw in ('bash -x ' + MOUNT + '/test.sh', 'bash -c \'cat "$1"\' _ ' + MOUNT + '/test.sh'):
            mapped = mac_run.map_paths(raw, MOUNT, PROJECT)
            self.assertEqual(shlex.split(mapped)[-1], PROJECT + '/test.sh')

    def test_outside_the_mount_is_refused(self):
        for cwd in ('/tmp', MOUNT + '-sibling', '/home/claude'):
            with self.subTest(cwd=cwd), self.assertRaises(SystemExit):
                mac_run.plan(PROJECT, MOUNT, cwd, 'ls')


class Main(unittest.TestCase):
    def test_requires_a_mac_project_session(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch('sys.argv', ['mac-run', 'ls']):
            with self.assertRaises(SystemExit):
                mac_run.main()

    def test_hands_the_mapped_call_to_mac_project(self):
        env = {'MAC_PROJECT_DIR': PROJECT, 'MAC_PROJECT_MOUNT': MOUNT}
        with mock.patch.dict(os.environ, env), mock.patch('sys.argv', ['mac-run', 'ls -la']), \
                mock.patch('os.getcwd', return_value=MOUNT + '/src'), \
                mock.patch('os.execv', side_effect=Exec) as execv:
            with self.assertRaises(Exec):
                mac_run.main()
        path, argv = execv.call_args[0]
        self.assertEqual(path, '/usr/local/bin/mac-project')
        self.assertEqual(argv[1:3], ['exec', PROJECT + '/src'])
        self.assertTrue(argv[3].endswith('\nls -la'))


if __name__ == '__main__':
    unittest.main()
