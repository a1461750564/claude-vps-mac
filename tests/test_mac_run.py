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

    def test_heredoc_scripts_need_and_keep_absolute_path_mapping(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve() / '项目'
            project.mkdir()
            (project / 'sample').write_text('ok')
            for source in ("bash <<'SH'\ncat @/sample\nSH",
                           "python3 - <<'PY'\nprint(open('@/sample').read(), end='')\nPY"):
                raw = source.replace('@', MOUNT)
                command = mac_run.plan(str(project), MOUNT, MOUNT, raw)[1]
                self.assertEqual(subprocess.check_output(['/bin/bash', '-c', command], cwd=project,
                                                         text=True, timeout=10), 'ok')

    def test_git_commit_messages_in_bash_are_preserved_alongside_real_paths(self):
        for project in (PROJECT, '/Volumes/D/project'):
            for flag in ('-m ', '--message=', '-am '):
                message = shlex.quote('sample\n' + MOUNT + '/literal')
                raw = 'git -C ' + MOUNT + ' commit ' + flag + message + ' -m ' + message + ' -- ' + MOUNT + '/file'
                argv = shlex.split(mac_run.map_paths(raw, MOUNT, project))
                self.assertEqual(argv[2], project)
                self.assertEqual(argv[-1], project + '/file')
                self.assertEqual(sum(MOUNT + '/literal' in arg for arg in argv), 2)

    def test_compound_commit_stores_literal_messages_and_maps_only_operands(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "演示 Sam's project"
            root.mkdir()
            env = dict(PATH=os.environ['PATH'], HOME=folder, GIT_CONFIG_NOSYSTEM='1',
                       GIT_CONFIG_GLOBAL='/dev/null', GIT_DIR='.git', GIT_WORK_TREE='.',
                       GIT_AUTHOR_NAME='Example', GIT_COMMITTER_NAME='Example',
                       GIT_AUTHOR_EMAIL='dev@example.invalid', GIT_COMMITTER_EMAIL='dev@example.invalid')
            def shell(command):
                return subprocess.check_output(['/bin/bash', '-ec', command], cwd=root, env=env, timeout=10)
            shell('git init -q --template=')
            note = 'keep ' + MOUNT + '/doc; && git add . | more\nsecond: "text"'
            for i, option in enumerate(('-m ', '--message=', '-am ', '-qm ')):
                with self.subTest(option=option):
                    raw = ("printf %s > @/file && git add @/file && \\\n"
                           "git -c core.hooksPath=/dev/null commit " + option + shlex.quote(note) +
                           " -m 'body @/path'; git status --short\ncat @/file") % i
                    command = mac_run.map_paths(raw.replace('@', MOUNT), MOUNT, str(root))
                    self.assertTrue(shell(command).endswith(str(i).encode()))
                    self.assertEqual(shell('git log -1 --format=%B').rstrip(),
                                     (note + '\n\nbody ' + MOUNT + '/path').encode())

    def test_each_commit_in_a_list_is_protected_but_other_strings_still_map(self):
        raw = ("echo 'git commit -m @/real'; git commit -m '@/one';\n"
               "git add @/file && git -C @ commit -m \"$(cat <<'MSG'\n@/two\nMSG\n)\" || exit 1")
        expected = raw.replace('@/real', '/local/real').replace('@/file', '/local/file').replace('-C @', '-C /local')
        self.assertEqual(mac_run.map_paths(raw.replace('@', MOUNT), MOUNT, '/local'), expected.replace('@', MOUNT))

    def test_descriptor_redirect_and_backticks_do_not_disable_later_commit_protection(self):
        raw = "echo `pwd`; git commit -m 'first @' 2>&1 -m 'second @'; git -C"
        raw = raw.replace('@', MOUNT)
        self.assertEqual(mac_run.map_paths(raw, MOUNT, PROJECT), raw)
        actual = "git commit -m \"$(cat @/note)\"; cat @/file".replace('@', MOUNT)
        self.assertEqual(mac_run.map_paths(actual, MOUNT, '/local'), actual.replace(MOUNT, '/local'))

    def test_literal_commit_heredoc_does_not_hide_a_following_script(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder).resolve() / '项目'
            project.mkdir()
            (project / 'sample').write_text('ok')
            # Capture the exact arguments Bash passes to Git, without a real commit.
            raw = """git -C @ commit -m "$(cat <<'NOTE'
Keep @/literal "as is"
NOTE
)" -- @/sample && bash <<'SH'
cat @/sample
SH""".replace('@', MOUNT)
            command = mac_run.plan(str(project), MOUNT, MOUNT, raw)[1]
            fake_git = """git() { printf '%s\\n' "$2" "$5" "$7"; }\n"""
            output = subprocess.check_output(['/bin/bash', '-c', fake_git + command], cwd=project, text=True, timeout=10)
            self.assertEqual(output.splitlines(), [str(project), 'Keep ' + MOUNT + '/literal "as is"',
                                                   str(project / 'sample'), 'ok'])
            dynamic = raw.replace("cat <<'NOTE'", "bash <<'NOTE'")
            self.assertNotIn(MOUNT, mac_run.map_paths(dynamic, MOUNT, str(project)))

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
    def test_file_readers_use_search_profile_without_changing_build_inputs(self):
        for command, mode in [('cat alias', 'search'), ('rg --hidden key .', 'search'), ('/bin/cat alias', 'search'),
                              ('cat demo | npm run build', 'exec'), ('python3 program.py', 'exec'), ('git commit', 'exec')]:
            with mock.patch.dict(os.environ, MAC_PROJECT_DIR=PROJECT, MAC_PROJECT_MOUNT=MOUNT), \
                    mock.patch('sys.argv', ['mac-run', command]), mock.patch('os.getcwd', return_value=MOUNT), \
                    mock.patch('os.execv', side_effect=Exec) as execute, self.assertRaises(Exec):
                mac_run.main()
            self.assertEqual(execute.call_args.args[1][1], mode)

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
