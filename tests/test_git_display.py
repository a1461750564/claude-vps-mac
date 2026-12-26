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

    def check_bytes(self, cmd, original, expected):
        env = dict(TZ='UTC', MAC_PROJECT_DIR='/sample', MAC_PROJECT_MOUNT='/sample')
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
