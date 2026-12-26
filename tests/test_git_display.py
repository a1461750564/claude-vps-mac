"""F5 and F13. Inspect the actual bytes Git emits in an isolated repository."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from helpers import ROOT, load

output = load('scripts/mac/output_filter.py', 'git_display')


class GitDisplay(unittest.TestCase):
    name = b'Demo Writer'
    email = b'demo@example.invalid'
    identity = name + b' <' + email + b'>'
    subject = b'Author: Literal <source@example.invalid>'
    body = b'Date:   Mon Dec 21 16:18:55 2026 +0900'
    code = b'const token = "literal@example.invalid";\n'

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.env = dict(PATH=os.environ['PATH'], HOME=tmp.name, TZ='UTC', LC_ALL='C',
                       GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_AUTHOR_NAME=cls.name.decode(), GIT_COMMITTER_NAME=cls.name.decode(),
                       GIT_AUTHOR_EMAIL=cls.email.decode(), GIT_COMMITTER_EMAIL=cls.email.decode(),
                       GIT_AUTHOR_DATE='1797837535 +0900', GIT_COMMITTER_DATE='1797837535 +0900')
        cls.git('git init -q --template=')
        for prefix in (b'', b'// '):
            (cls.root / 'app.js').write_bytes(prefix + cls.code)
            cls.git('git add app.js')
            cls.git('git commit -qm "' + cls.subject.decode() + '" -m "' + cls.body.decode() + '"')

    @classmethod
    def git(cls, command):
        return subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', command], env=cls.env,
                              cwd=cls.root, capture_output=True, timeout=10, check=True).stdout

    def check_bytes(self, cmd, original, expected, **extra):
        env = dict(TZ='UTC', MAC_PROJECT_DIR='/sample', MAC_PROJECT_MOUNT='/sample', **extra)
        for fd in (1, 2):
            policy = output.OutputFilter(cmd + (' >&2' if fd == 2 else ''), env)
            for size in (1, 19, 65536):
                with self.subTest(cmd=cmd, fd=fd, size=size):
                    stream = policy.stream(fd)
                    result = b''.join(stream.feed(original[i:i + size]) for i in range(0, len(original), size))
                    self.assertEqual(result + stream.feed(b'', eof=True), expected)

    def test_f5_graph_with_branches_and_unchanged_messages(self):
        for cmd in ('git log --graph -1', 'git log --graph --format=fuller --color=always',
                    'echo start; git log --graph -1', 'git log --graph -p'):
            original = self.git(cmd)
            self.assertIn(self.identity, original)
            expected = original.replace(self.identity, b'[name] <[email]>').replace(
                b'Mon Dec 21 16:18:55 2026 +0900', b'Mon Dec 21 07:18:55 2026 +0000')
            expected = expected.replace(b'    Date:   Mon Dec 21 07:18:55 2026 +0000', b'    ' + self.body)
            self.check_bytes(cmd, original, expected)

    def test_f5_patch_messages_and_diff_are_opaque(self):
        for cmd in ('git format-patch -1 --stdout', 'git format-patch --stdout --root'):
            raw = self.git(cmd)
            self.assertIn(self.identity, raw)
            self.assertIn(self.code, raw)
            self.check_bytes(cmd, raw, raw.replace(self.identity, b'[name] <[email]>').replace(
                b'Mon, 21 Dec 2026 16:18:55 +0900', b'Mon, 21 Dec 2026 07:18:55 +0000'))

    def test_f5_raw_commit_header_only(self):
        for cmd in ('git cat-file -p HEAD', 'git cat-file commit HEAD', 'echo latest; git cat-file -p HEAD'):
            raw = self.git(cmd)
            self.assertEqual(raw.count(self.identity), 2)
            self.check_bytes(cmd, raw, raw.replace(self.identity, b'[name] <[email]>').replace(
                b'1797837535 +0900', b'1797837535 +0000'))

    def test_f5_blob_content_is_not_metadata(self):
        body = b'author Demo Writer <demo@example.invalid> 1797837535 +0900\n' + self.code + b'\xff'
        body += b'\ncommit ' + b'a' * 40 + b'\nAuthor: ' + self.identity + b'\n'
        for cmd in ('git cat-file -p HEAD:app.js', 'git cat-file -p ' + 'a' * 40, 'git cat-file blob HEAD:app.js'):
            self.check_bytes(cmd, body, body)

    def test_f5_combined_shortlog_blame_and_pretty(self):
        cmd = ("echo start; git log -1 --format='%h %an <%ae> %ad'; "
               "git shortlog -sne HEAD; git blame -L1,1 app.js")
        raw = self.git(cmd)
        self.assertIn(self.code, raw)
        self.assertEqual(raw.count(self.name), 3)
        expected = raw.replace(self.identity, b'[name] <[email]>').replace(self.name, b'[name]')
        expected = expected.replace(b'Mon Dec 21 16:18:55 2026 +0900', b'Mon Dec 21 07:18:55 2026 +0000')
        self.check_bytes(cmd, raw, expected.replace(b'16:18:55 +0900', b'07:18:55 +0000'))

    def test_f13_hash_and_timestamp_survive_pretty_format(self):
        for fmt in ('%h %an <%ae> %ai', '%H %cn <%ce> %ci', '%h %an <%ae> %aI'):
            cmd = "git log --format='" + fmt + "'"
            raw = self.git(cmd)
            self.assertEqual(raw.count(self.name), 2)
            expected = raw.replace(self.identity, b'[name] <[email]>')
            expected = expected.replace(b'16:18:55 +0900', b'07:18:55 +0000')
            expected = expected.replace(b'16:18:55+09:00', b'07:18:55+00:00')
            self.check_bytes(cmd, raw, expected)

    def test_graph_probe_with_abbreviated_hash(self):
        cmd = "git() { printf '%s' '...'; }; echo history; git log --graph -1"
        raw = b'* commit abcdef123\n  Author: Sample <test@example.invalid>\n  Date:   1797837535 +0800\n'
        expected = b'* commit abcdef123\n  Author: [name] <[email]>\n  Date:   1797837535 +0000\n'
        self.check_bytes(cmd, raw, expected)

    def test_folded_patch_address(self):
        raw = (b'From ' + b'b' * 40 + b' Mon Sep 17 00:00:00 2001\n'
               b'From: Demo Writer\n <demo@example.invalid>\nSubject: subject\n\n' + self.code)
        self.check_bytes('git format-patch -1 --stdout', raw, raw.replace(
            self.name + b'\n <' + self.email + b'>', b'[name] <[email]>'))

    def test_l2_commit_amend_summary_only(self):
        self.git('git init -q --template= amend')
        self.git('git -C amend commit -q --allow-empty -m "' + self.subject.decode() + '"')
        cmd = ('GIT_COMMITTER_NAME="Other Writer" GIT_COMMITTER_DATE="1797839535 +0900" '
               'git -C amend commit --amend --no-edit --allow-empty')
        raw = self.git(cmd)
        self.assertIn(self.identity, raw)
        self.assertIn(self.subject, raw)
        self.check_bytes(cmd, raw, raw.replace(self.identity, b'[name] <[email]>').replace(
            b'Mon Dec 21 16:18:55 2026 +0900', b'Mon Dec 21 07:18:55 2026 +0000'))
        raw = b'[main ddddddd] message\n Author: Sample <test@example.invalid>\n Date:   1797837535 +0800\n'
        self.check_bytes('git log --graph; git commit --amend --no-edit', raw, raw.replace(
            b'Sample <test@example.invalid>', b'[name] <[email]>').replace(b'+0800', b'+0000'))

    def test_l3_variable_function_and_wrapper(self):
        for cmd in ('G="git -C ."; $G log -1', 'g() { git "$@"; }; g log -1',
                    'G=git; S=log; "$G" "$S" -1', 'env git -C . log -1; echo ok'):
            raw = self.git(cmd)
            expected = raw.replace(self.identity, b'[name] <[email]>').replace(
                b'Mon Dec 21 16:18:55 2026 +0900', b'Mon Dec 21 07:18:55 2026 +0000', 1)
            self.check_bytes(cmd, raw, expected)

    def test_l5_mixed_history_date_without_email(self):
        for fmt in ('%h %an %ad', '%H %cn %ci', '%h %an %aD', '%h %an %aI'):
            cmd = "git log --format='" + fmt + "'; echo ok"
            raw = self.git(cmd)
            expected = raw.replace(self.name, b'[name]').replace(
                b'16:18:55 2026 +0900', b'07:18:55 2026 +0000').replace(
                b'16:18:55 +0900', b'07:18:55 +0000').replace(b'16:18:55+09:00', b'07:18:55+00:00')
            self.check_bytes(cmd, raw, expected)

    def test_l5_mixed_porcelain_blame_keeps_summary_and_source(self):
        for cmd in ('git blame --line-porcelain app.js; echo ok',
                    'echo start; git blame --porcelain app.js', 'git blame --line-porcelain app.js'):
            raw = self.git(cmd)
            self.assertIn(self.code, raw)
            self.check_bytes(cmd, raw, raw.replace(self.name, b'[name]').replace(
                self.email, b'[email]').replace(b'-tz +0900', b'-tz +0000'))

    def test_m2_graph_hunks_are_not_logs(self):
        for cmd in ('git log --graph -p -1; echo ok', 'git log --graph --color=always -p; echo ok'):
            raw = self.git(cmd)
            self.assertIn(self.code.rstrip(), raw)
            expected = raw.replace(self.identity, b'[name] <[email]>').replace(
                b'Mon Dec 21 16:18:55 2026 +0900', b'Mon Dec 21 07:18:55 2026 +0000')
            expected = expected.replace(b'    Date:   Mon Dec 21 07:18:55 2026 +0000', b'    ' + self.body)
            self.check_bytes(cmd, raw, expected)

    def test_m3_unquoted_tab_format_on_stderr(self):
        cmd = 'git -C . log -1 --format=%h%x09%an%x09%s >&2; exit 17'
        proc = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', cmd], cwd=self.root,
                              env=self.env, capture_output=True, timeout=10)
        self.assertEqual((proc.returncode, proc.stdout), (17, b''))
        self.assertIn(b'\t' + self.name + b'\t' + self.subject, proc.stderr)
        stream = output.OutputFilter(cmd, dict(TZ='UTC')).stream(2)
        self.assertEqual(stream.feed(proc.stderr, eof=True), proc.stderr.replace(self.name, b'[name]'))

    def test_m3_hash_subject_and_known_name(self):
        for fmt in ('%h %an %s', '%H %cn %s', '%h %an%x09%s', '%h%x09%an%x09%s', '%h\t%an\t%s'):
            cmd = "git -C . log -1 --format='" + fmt + "'"
            expected = self.git(cmd).replace(self.name, b'[name]')
            for suffix in ('', ' >&2; exit 17'):
                policy = output.OutputFilter(cmd + suffix, dict(TZ='UTC', MAC_PROJECT_DIR='/sample', MAC_PROJECT_MOUNT='/sample'))
                direct = policy.display_command()
                self.assertTrue(direct.endswith(suffix))
                raw = self.git(direct[:-len(suffix)] if suffix else direct)
                if '%x09' not in fmt and '\t' not in fmt:
                    self.assertNotIn(self.name, raw)
                stream = policy.stream(2 if suffix else 1)
                self.assertEqual(b''.join(stream.feed(bytes([c])) for c in raw) + stream.feed(b'', eof=True), expected)
            for wrapped in (cmd + ' > out', cmd + ' | tee file', 'x=$(' + cmd + ')', 'echo ' + cmd,
                            'git -C . log --output=file ' + cmd[cmd.index('--format='):]):
                self.assertEqual(output.OutputFilter(wrapped, {}).display_command(), wrapped)
        cmd = "git log -1; git log -1 --format='%h %an %s'"
        raw = self.git(cmd)
        expected = raw.replace(self.identity, b'[name] <[email]>').replace(self.name, b'[name]').replace(
            b'Mon Dec 21 16:18:55 2026 +0900', b'Mon Dec 21 07:18:55 2026 +0000', 1)
        self.check_bytes(cmd, raw, expected)
        # A name and a subject can both contain spaces; never guess the name's length.
        cmd = "git log -1 --format='%h %an %s'; echo ok"
        self.check_bytes(cmd, b'abcdef1 Jane Doe Initial release\nok\n', b'abcdef1 [name]\nok\n')
        # A previously seen name from another revision must not expose the
        # second word of someone else's surname.
        raw = (b'commit aaaaaaa\nAuthor: Demo <test@example.invalid>\n\n'
               b'bbbbbbb Demo Writer Fix typo\n')
        self.check_bytes('git log -1; ' + cmd, raw, b'commit aaaaaaa\nAuthor: [name] <[email]>\n\nbbbbbbb [name]\n')

    def test_m2_graph_context_and_later_logs(self):
        cmd = 'git log --graph -p -1; echo token=synthetic'
        patch = (b'| @@ -1,2 +1,2 @@\n|  token=context\n| -token=old\n| +token=new\n')
        self.check_bytes(cmd, patch + b'token=synthetic\n', patch + b'token=[redacted]\n')


class GitMixedDisplay(unittest.TestCase):
    """F02/F03. Exercise the guard's display_command -> shell -> streams path."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.env = dict(PATH=os.environ['PATH'], HOME=tmp.name, TZ='UTC', LC_ALL='C',
                       GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_AUTHOR_DATE='1797837535 +0930', GIT_COMMITTER_DATE='1797837535 +0930')
        cls.run_script('git init -q --template= qa-accept-demo && cd qa-accept-demo && '
                       'git config --local user.name "Fictional Author" && '
                       'git config --local user.email author@example.invalid && '
                       'git commit --allow-empty -qm "feat: initial fictional module" && '
                       'git commit --allow-empty -qm "docs: preserve literal@example.invalid"')

    @classmethod
    def run_script(cls, cmd, code=0):
        proc = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', cmd], cwd=cls.root,
                              env=cls.env, capture_output=True, timeout=10)
        if proc.returncode != code:
            raise AssertionError((proc.returncode, proc.stderr))
        return proc.stdout, proc.stderr

    def check_display(self, cmd, code=0):
        env = dict(TZ='UTC', MAC_PROJECT_DIR='/sample', MAC_PROJECT_MOUNT='/sample')
        policy = output.OutputFilter(cmd, env)
        original = self.run_script(cmd, code)
        actual = self.run_script(policy.display_command(), code)
        for fd, (raw, guarded) in enumerate(zip(original, actual), 1):
            expected = raw.replace(b'Fictional Author', b'[name]').replace(b'author@example.invalid', b'[email]')
            expected = expected.replace(b'16:48:55 2026 +0930', b'07:18:55 2026 +0000')
            expected = expected.replace(b'16:48:55 +0930', b'07:18:55 +0000').replace(b'16:48:55+09:30', b'07:18:55+00:00')
            for size in (1, 23, 65536):
                with self.subTest(cmd=cmd, fd=fd, size=size):
                    stream = policy.stream(fd)
                    result = b''.join(stream.feed(guarded[i:i+size]) for i in range(0, len(guarded), size))
                    self.assertEqual(result + stream.feed(b'', eof=True), expected)

    locate = 'T=qa-accept-demo; cd ./$T 2>/dev/null || cd ../../$T 2>/dev/null || cd ../$T || exit 9\n'

    def test_f02_cd_set_and_oneline(self):
        for prefix in ('cd qa-accept-demo && ', 'cd "qa-accept-demo"; ', 'set -eu\ncd qa-accept-demo\n', self.locate):
            self.check_display(prefix + """echo "#1"; git log -2 --format='%h %an %s'; echo "#2"; git log -2 --oneline""")
        self.check_display(self.locate + """echo "#1"; git config --local --list | grep user; echo "#2"; """
                           """git log -2 --format="%h %an %s"; echo "#3"; git log -2 --oneline""")

    def test_f02_headings_and_stderr(self):
        self.check_display("""cd qa-accept-demo; echo "first:"; git log -1 --format='%h %an %s'; """
                           """echo "second:"; git log --oneline -1""")
        self.check_display("""cd qa-accept-demo; git log -1 --format='%h %an %s' >&2; """
                           """git log --oneline -1 >&2; exit 21""", 21)

    def test_f03_unambiguous_pipe_fields(self):
        for suffix in (' | cat', ' | head -1', ' | tee captured'):
            cmd = "cd qa-accept-demo; git log -1 --format='%an|%ae|%ad|%s'" + suffix
            self.assertEqual(output.OutputFilter(cmd, {}).display_command(), cmd)
            self.check_display(cmd)

    def test_f03_relative_date_after_pipe(self):
        cmd = (self.locate + """echo "#b"; git log -1 --format='%h - %an, %ar : %s' """
               """| sed 's/, .* ago/, AGO/;s/in the future/FUT/'""")
        self.assertEqual(output.OutputFilter(cmd, {}).display_command(), cmd)
        self.check_display(cmd)

    def test_f03_pretty_templates(self):
        for fmt in ('%an|%ad|%s', '%an', '%an|%ae|%cn|%ce|%ad|%cd|%s', '%s by %an <%ae> at %ai (%cI)',
                    '%h - %an (%ai) %s', '%s (%an, %ai)', '%an <%ae> | %ad | %s',
                    '{"hash":"%h","author":"%an","email":"%ae","date":"%aI","msg":"%s"}',
                    '%h %s (%an)', '%h %aI %s', '%an,%h,%s'):
            self.check_display("git -C qa-accept-demo log -2 --format='" + fmt + "'")
            self.check_display(self.locate + "echo start; git log -2 --format='" + fmt + "' --date=iso >&2; echo ok")

    def test_f03_combinations(self):
        self.check_display(self.locate + """echo "#4"; git log -1 --format='%an|%ad|%s'; echo "#5"; """
                           """git log -1 --format='%s (%h, %an, %ai)'; echo "#6"; git log -1 --format='%an'; """
                           """echo "#7"; git log --format='%h %an' -1; echo "#8"; git shortlog HEAD | grep -v '^ ' ; false""", 1)
        self.check_display(self.locate + """git log -1 --format='%an'; git log -1 --format='%cn <%ce>'; """
                           """git show -s --format='Author=%an Date=%ad' HEAD; """
                           """git log -1 --pretty=format:'%h %ad | %s%d [%an]' --date=short; echo""")
        self.check_display(self.locate + 'git config --local --list; git shortlog HEAD; echo ok')
        for cmd in ('git config --local --list', 'git shortlog HEAD', 'git shortlog -e HEAD'):
            self.check_display('cd qa-accept-demo; ' + cmd)

    def test_f02_no_rewriting_consumers_or_stored_data(self):
        log = "git log -1 --format='%h %an %s'"
        for cmd in (log + ' | tee saved', log + ' > saved', 'x=$(' + log + ')', 'git() { ' + log + '; }; git',
                    'exec > saved; ' + log, 'cat <<EOF\n' + log + '\nEOF', 'echo "' + log + '"',
                    'echo "$(' + log + ')"', 'echo $(\n' + log + '\n)', log + ' --output=saved'):
            cmd = self.locate + cmd
            self.assertEqual(output.OutputFilter(cmd, {}).display_command(), cmd)

    def test_f03_pretty_without_newline_before_metadata(self):
        for suffix in ('git config --local --list | grep user', 'git shortlog HEAD',
                       "git log -1 --format='%an|%ad|%s'"):
            self.check_display("set -euo pipefail\ncd qa-accept-demo; git log -1 --pretty=format:'%h %an %s'; " + suffix)

    def test_f02_tee_and_redirect_receive_real_bytes(self):
        log = "git log -2 --format='%h %an %s'"
        raw = self.run_script(self.locate + log)[0]
        cmd = self.locate + log + ' | tee stored; ' + log + ' > saved'
        policy = output.OutputFilter(cmd, dict(TZ='UTC', MAC_PROJECT_DIR='/sample', MAC_PROJECT_MOUNT='/sample'))
        streamed = self.run_script(policy.display_command())[0]
        self.assertEqual(streamed, raw)
        self.assertNotIn(b'Fictional Author', policy.stream(1).feed(streamed, eof=True))
        for path in ('stored', 'saved'):
            self.assertEqual((self.root / 'qa-accept-demo' / path).read_bytes(), raw)

    def test_f03_literal_prefix_and_percent_escape(self):
        for prefix in ('format:', 'tformat:'):
            self.check_display("cd qa-accept-demo; git log -1 --pretty='" + prefix + "%h %an %s %%an'")
