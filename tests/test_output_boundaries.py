"""Synthetic local shell + Git. Inspect the exact bytes before any VPS or result hook."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from helpers import ROOT
from test_runtime_privacy import ENV, output, policy

SOURCE = '''API_KEY = os.environ.get("API_KEY", "example")
email = "demo@example.invalid"
password = "fict_password_782"
HOST = "203.0.113.77"
def login(user: str, password: str) -> bool:
    return check(user=user, password=password)
'''


class DisplayBoundary(unittest.TestCase):
    prefix = ('D=qa-accept; cd ./$D/repo 2>/dev/null || cd ../$D/repo || exit 9\n'
              '. ../genv.sh; test -d .git || exit 8\n')

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.repo = cls.root / 'qa-accept/repo'
        cls.repo.mkdir(parents=True)
        cls.env = dict(PATH=os.environ['PATH'], HOME=tmp.name, TZ='UTC', LC_ALL='C',
                       GIT_CEILING_DIRECTORIES=tmp.name, GIT_CONFIG_NOSYSTEM='1',
                       GIT_CONFIG_SYSTEM='/dev/null', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_AUTHOR_DATE='2031-02-03T04:05:06 +0930', GIT_COMMITTER_DATE='2031-02-04T07:08:09 +0545',
                       GIT_AUTHOR_NAME='Fictional Developer', GIT_COMMITTER_NAME='Imaginary Committer',
                       GIT_AUTHOR_EMAIL='demo@example.invalid', GIT_COMMITTER_EMAIL='commit@example.invalid')
        (cls.repo.parent / 'genv.sh').write_text('export GIT_CONFIG_NOSYSTEM=1\n')
        for file in ('svc.py', 'a.py', 'b.txt'):
            (cls.repo / file).write_text(SOURCE)
        (cls.repo / 'app.js').write_text('const email = "demo@example.invalid";\n')
        (cls.repo / 'no-lf.py').write_text('password="original"')
        (cls.repo / 'before').write_text('token = "old"\n')
        (cls.repo / 'old').write_text('token = "old"\n')
        (cls.repo / 'app.log').write_text('password=fixture\n')
        cls.invoke('git init -q --template= && git add -- svc.py before && git commit -qm "feat: add svc"')
        (cls.repo / 'before').write_text('token = "new"\n')

    @classmethod
    def invoke(cls, cmd, rc=0, parent=False):
        proc = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', cmd],
                              cwd=cls.root if parent else cls.repo, env=cls.env, capture_output=True, timeout=10)
        if proc.returncode != rc:
            raise AssertionError((cmd, proc.returncode, proc.stderr))
        return proc.stdout, proc.stderr

    def displayed(self, cmd, rc=0, parent=False):
        rule = policy.OutputFilter(cmd, ENV)
        raw = self.invoke(rule.display_command(), rc, parent)
        result = []
        for fd, data in enumerate(raw, 1):
            variants = []
            for step in (1, 13, 65536):
                stream = rule.stream(fd)
                parts = [stream.feed(data[i:i + step]) for i in range(0, len(data), step)]
                variants.append(b''.join(parts) + stream.feed(b'', eof=True))
            self.assertEqual(variants[1:], variants[:1] * 2)
            result.append(variants[0])
        return tuple(result)

    def test_f02_f03_actual_prelude_and_two_distinct_identities(self):
        formats = ['%h %an %s', '%h %s (%an)', '%h%x09%an%x09%s', '%h %ad | %s%d [%an]', '%an', '%cn <%ce>',
                   '%an|%ad|%s', '%s (%h, %an, %ai)', '{"author":"%an","date":"%aI","msg":"%s"}',
                   '%s by %an <%ae> at %ai (%cI)', '%cn|%h|%aI|%cd|%s|%ce', '%h:%cn:%s', '%h%x7c%an%x7c%s']
        for suffix, rc in [('', 0), (' >&2', 17)]:
            cmd = self.prefix + '; '.join("git log -1 --format='" + fmt + "'" + suffix for fmt in formats)
            cmd += '; git log --oneline' + suffix + '; exit ' + str(rc)
            expected = self.invoke(cmd, rc, True)
            def redact(data):
                for old, new in [('Fictional Developer', '[name]'), ('Imaginary Committer', '[name]'),
                                 ('demo@example.invalid', '[email]'), ('commit@example.invalid', '[email]'),
                                 ('Mon Feb 3 04:05:06 2031 +0930', 'Sun Feb 2 18:35:06 2031 +0000'),
                                 ('Tue Feb 4 07:08:09 2031 +0545', 'Tue Feb 4 01:23:09 2031 +0000'),
                                 ('2031-02-03 04:05:06 +0930', '2031-02-02 18:35:06 +0000'),
                                 ('2031-02-03T04:05:06+09:30', '2031-02-02T18:35:06+00:00'),
                                 ('2031-02-04T07:08:09+05:45', '2031-02-04T01:23:09+00:00')]:
                    data = data.replace(old.encode(), new.encode())
                return data
            self.assertEqual(self.displayed(cmd, rc, True), tuple(map(redact, expected)))

    def test_git_output_next_to_runtime_text(self):
        cmd = "printf 'password=fiction '; git log -1 --format='%an %s'; git log --oneline; echo 'abcdef1 token=fiction'"
        original = self.invoke('git log --oneline')[0]
        self.assertEqual(self.displayed(cmd), (b'password=[redacted] [name] feat: add svc\n' + original +
                                               b'abcdef1 token=[redacted]\n', b''))

    def test_f01_preserve_only_displayed_files(self):
        for cmd in ('for f in a.py b.txt; do echo "## $f"; cat "$f"; done',
                    'for f in a.py b.txt; do echo "## $f"; cat -n "$f"; done',
                    'nl -ba a.py', "nl -ba a.py | sed -n '3,6p'", 'git show HEAD:svc.py',
                    "git status --short; git show HEAD:svc.py; sed -n '3p' a.py",
                    """sed -n '3,6p' a.py; python3 -c 'print("tests passed")'"""):
            for before in ('', self.prefix):
                with self.subTest(cmd=cmd, prelude=bool(before)):
                    self.assertEqual(self.displayed(before + cmd, parent=bool(before)), self.invoke(cmd))

    def test_f01_commit_and_file(self):
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            script = 'git init -q --template= && git commit --allow-empty -m "x"; cat app.js'
            (Path(temp) / 'app.js').write_bytes((self.repo / 'app.js').read_bytes())
            stdout, _ = self.displayed('cd ../../' + Path(temp).name + ' || exit 9; ' + script)
            self.assertTrue(stdout.endswith((self.repo / 'app.js').read_bytes()))

    def test_f01_mixed_same_bytes_no_newline_and_status(self):
        for cmd in ("""cat a.py; python3 -c 'print("password=fict_password_782")'""",
                    """cat a.py && printf 'password=fict_password_782\\n'"""):
            self.assertEqual(self.displayed(cmd), ((SOURCE + 'password=[redacted]\n').encode(), b''))
        self.assertEqual(self.displayed('cat no-lf.py; echo password=fake; exit 17', 17),
                         (b'password="original"password=[redacted]\n', b''))
        out, err = self.displayed('cat not-here.py || echo password=sample; cat a.py')
        self.assertIn(b'not-here.py', err)
        self.assertEqual(out, ('password=[redacted]\n' + SOURCE).encode())
        self.assertEqual(self.displayed('cd . && cat <(cat svc.py)'), (SOURCE.encode(), b''))
        self.assertEqual(self.displayed('cat a.py; echo password=fake >&2; exit 17', 17),
                         (SOURCE.encode(), b'password=[redacted]\n'))
        for cmd in ("""cat <(python3 -c 'print("password=fake")')""",
                    """python3 -c 'print("password=fake")' | sed -n '1p'""",
                    'cat <(cat app.log)', 'cat <(cat a.py; echo password=fake)',
                    'for f in app.log; do cat "$f"; done', 'cat app.log; echo password=fake'):
            with self.subTest(cmd=cmd):
                self.assertNotRegex(self.displayed(cmd)[0], rb'fake|fixture')

    def test_f19_real_hunks_followed_by_runtime(self):
        for op in ('git diff', 'diff -u old before', 'git log -p -1'):
            cmd = op + """; echo '-token = "probe"'"""
            data = self.displayed(cmd)[0]
            self.assertIn(b'-token = "old"' if 'log' not in op else b'+token = "old"', data)
            self.assertTrue(data.endswith(b'-token = "[redacted]"\n'), data[-100:])

    def test_never_tag_files_written_or_consumed_by_tools(self):
        for cmd in ('cat a.py >copy; echo password=fake', "cat a.py | tee copy; echo password=fake",
                    'exec >copy; cat a.py; echo password=fake', 's=$(cat a.py); echo "$s"',
                    'cat <<EOF\ncat a.py\nEOF', 'git log --format="%an" | tee copy', 'echo "cat a.py"',
                    '{ echo x; git log --format="%an"; } > copy',
                    'if true; then echo x; git log --format="%an"; fi | tee copy',
                    'echo password=abc; cat -n', 'nl -ba; echo password=abc'):
            with self.subTest(cmd=cmd):
                self.assertEqual(policy.OutputFilter(cmd, ENV).display_command(), cmd)


class CredentialBoundaries(unittest.TestCase):
    def compare(self, raw):
        for fd in (1, 2):
            for width in (1, 43, 65536):
                shown = output('python3 sample.py; exit 17', raw, fd, [width] * len(raw.encode()))
                self.assertEqual(shown.decode(), raw.replace('fiction_782', '[redacted]'))

    def test_f18_f19_field_families(self):
        keys = ('支付密码 数据库密码 确认密码 原密码 刷新令牌 接口密钥 签名密钥 授权码 管理口令 '
                'adminPass SMTP_PASS RABBITMQ_DEFAULT_PASS ENCRYPTION_KEY --db-pass root_pwd jwt REDIS_AUTH '
                'gatewayClientSecret ServiceJWT OAuthToken mysqlRootPwd BackupSigningKey tenantApiKey '
                'clientAuthorizationCode APP_AUTH_CODE sessionAuthCode').split()
        for key in keys:
            with self.subTest(key=key):
                self.compare('\n'.join(f'INFO \033[32m{key}\033[0m{sep}"fiction_782" order=17'
                                       for sep in ('=', ' = ', ': ', '：', ' ')))
        self.compare(json.dumps(dict.fromkeys(keys[:13], 'fiction_782'), ensure_ascii=False))
        self.compare('-password=fiction_782\n-password = "fiction_782"\n-token = "fiction_782"\n')
        for sample in ('-password fiction_782', 'INFO -token fiction_782', '-api-key\tfiction_782'):
            self.compare(sample)
        for key in ('servicePass', 'WEBHOOK_SECRET', 'PARTNER_AUTH_CODE', '签名密钥', '后台口令'):
            raw = f'INFO {key} plainword retry=3'
            self.assertEqual(output('printf data', raw, 1, []), raw.replace('plainword', '[redacted]').encode())

    def test_f18_negative_controls(self):
        self.compare("""password.length: 12, passwordPolicy: strict, tokenType: bearer, token_count=5
tokens: 1532 total_tokens=2048 max_tokens: 4096
auth.password.minLength = 12
密码长度：12，密码错误次数：3，令牌数：5
用户名：未填写，密码：必填，令牌：已过期
primary_key=id cache_key: orders:page:2 key=42 bypass=healthy compass=ok
password: true
password=""
token: undefined
{"password":null,"token":"","ok":true}
password=<your-password>
private String password;
"password": { "type": "string", "minLength": 12 }
function login(user: string, password: string): Promise<Token>
error TS2322: Type '{ token: string; user: User; }' is not assignable to type 'Session'.""")

    def test_f20_explicit_credentials(self):
        self.compare("""CREATE USER demo IDENTIFIED BY 'fiction_782';
ALTER USER demo IDENTIFIED BY "fiction_782";
ALTER USER demo IDENTIFIED    BY 'fiction_782';
SELECT password FROM birds WHERE id=71
SELECT id, loginToken AS credential FROM app
SELECT password IS NULL FROM accounts
INSERT INTO users (id, password, amount) VALUES (1, 'fiction_782', 9.50),(2,'fiction_782', 1);
INSERT INTO demo.users (note, "api_token") VALUES ('hi, it''s fine','fiction_782');
["password"]=> string(11) "fiction_782"
[password] => fiction_782
array(1) {
  ["password"]=>
  string(11) "fiction_782"
}
Credentials { password: Some("fiction_782"), retry: 3 }
Credentials {
    token: Some(
        "fiction_782",
    ),
}
初始密码为 fiction_782，订单号：ORD-1
登录密码是“fiction_782”，重试 3 次
登录密码是：fiction_782
数据库口令为fiction_782
refreshToken=fiction_782""")
