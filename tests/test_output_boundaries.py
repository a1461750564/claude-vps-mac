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

    def test_git_substitution_branches_loops_and_paging(self):
        query = "git log -1 --format='%an|%ad|%s'"
        page = "git log --format='%h %an %s' | head -3"
        for cmd in ('echo "on $(git branch --show-current)"; ' + query,
                    'if test "$(git rev-parse --is-inside-work-tree)" = true; then ' + query + '; fi',
                    'for i in 1 2; do ' + query + '; done', query + ' | head -n 1',
                    'echo "BR=$(git branch --show-current)"; for rev in HEAD HEAD; do '
                    'git log --format="%h %an %s" -1 "$rev"; done',
                    'if true; then ' + page + '; fi', page, page + ' | tail -n1', page + ' | cat',
                    'echo "$(' + query + ')"', 'echo "$(printf "%s" "$(git branch --show-current)")"; ' + query):
            for end, rc in (('', 0), ('; exit 17', 17)):
                command = ('{ ' + cmd + '; } >&2' if rc else cmd) + end
                raw = self.invoke(command, rc)
                want = tuple(part.replace(b'Fictional Developer', b'[name]').replace(
                    b'Mon Feb 3 04:05:06 2031 +0930', b'Sun Feb 2 18:35:06 2031 +0000') for part in raw)
                with self.subTest(command=command):
                    self.assertEqual(self.displayed(command, rc), want)

    def test_git_count_preserves_groups_and_never_marks_stored_bytes(self):
        with tempfile.TemporaryDirectory(dir=self.root) as temp:
            prefix = 'cd ../../' + Path(temp).name + ' || exit 9; '
            self.invoke(prefix + 'git init -q --template= && git commit -qm one --allow-empty && '
                        'git commit -qm two --allow-empty && '
                        'GIT_AUTHOR_NAME="Second Fictional" git commit -qm three --allow-empty')
            log = "git log --format='%an'"
            for pipe in (' | sort | uniq -c', ' | sort | uniq -c | sort -nr', ' | sort | uniq -c >&2'):
                cmd = prefix + log + pipe
                raw = self.invoke(cmd)
                self.assertEqual(sum(len(s.splitlines()) for s in raw), 2)
                self.assertEqual(self.displayed(cmd), tuple(s.replace(b'Fictional Developer', b'[name]').replace(
                    b'Second Fictional', b'[name]') for s in raw))
            cmd = (prefix + 'echo "BR=$(git branch --show-current)"; ' + log +
                   " | sort | uniq -c; echo NEXT; git log -1 --format='%h %an %s'")
            self.assertEqual(self.displayed(cmd)[0], self.invoke(cmd)[0].replace(
                b'Fictional Developer', b'[name]').replace(b'Second Fictional', b'[name]'))
            self.assertNotIn(b'Fictional', self.displayed(prefix + 'printf prefix; ' + log + ' | sort | uniq -c')[0])
            for suffix in (' | head -3 > saved', ' | head -3 | tee saved',
                           ' | sort | uniq -c > saved', ' | cat > saved'):
                command = prefix + log + suffix
                self.assertEqual(policy.OutputFilter(command, ENV).display_command(), command)
                self.assertNotIn(b'Fictional', self.displayed(command)[0])
                self.assertIn(b'Fictional Developer', (Path(temp) / 'saved').read_bytes())

    def test_ref_formats_and_reflog_preserve_subject_and_ref(self):
        fmt = ("'%(refname:short)|%(objectname:short)|%(authorname)|%(authoremail)|%(authordate:iso)|"
               "%(committername)|%(committeremail:trim)|%(committerdate:iso-strict)|%(contents:subject)'")
        for cmd in ('git for-each-ref --format=' + fmt + ' refs/heads',
                    'git branch --format=' + fmt + ' | head -n 1',
                    "git branch --format='%(author) %(creator) %(subject)'",
                    "git reflog -1 --format='%h %gn <%ge> %gs %gd %ai'",
                    "git reflog --date=iso --format='%gD %gn %gd %gs'",
                    "git reflog show --format='%gn|%ge|%ai|%s' -1"):
            with self.subTest(cmd=cmd):
                raw = self.invoke(cmd)[0]
                self.assertIn(b'feat: add svc', raw)
                want = raw.replace(b'Fictional Developer', b'[name]').replace(b'Imaginary Committer', b'[name]')
                want = want.replace(b'demo@example.invalid', b'[email]').replace(b'commit@example.invalid', b'[email]')
                want = want.replace(b'04:05:06 +0930', b'18:35:06 +0000').replace(b'2031-02-03 ', b'2031-02-02 ')
                want = want.replace(b'07:08:09+05:45', b'01:23:09+00:00').replace(b'07:08:09 +0545', b'01:23:09 +0000')
                want = want.replace(b' +0930', b' +0000').replace(b' +0545', b' +0000')
                self.assertEqual(self.displayed(cmd), (want, b''))

    def test_unrecognized_git_consumers_do_not_release_identity(self):
        for cmd in ("x=$(git log -1 --format='%an'); printf '%s\\n' \"$x\"",
                    "git log --format='%an|%ad|%s' | awk '{print $0}'",
                    "git log --format='%an|%ad|%s' | awk '{print $0, $0}'",
                    "echo $(git log --format='%an|%ad|%s'; git log --format='%an|%ad|%s')",
                    "git branch --format='%(authorname)' | sed -n '1p'",
                    "f='%an %ad'; git log --format=\"$f\" | head -1",
                    "echo prep; git reflog --format='%gn %gi %ci' | cat",
                    "git log --format='%an' | awk '{print}' >&2",
                    "cmd=git; $cmd log --format='%an %ai'"):
            with self.subTest(cmd=cmd):
                data = b''.join(self.displayed(cmd))
                self.assertTrue(data.strip())
                self.assertNotRegex(data, rb'Fictional|Imaginary|0930|0545')

    def test_unmarked_dates_do_not_suppress_email_filter(self):
        for cmd in ("git log --format='%ae|%ai|%ci|%s' | sort", "git reflog --date=iso --format='%gd %gs' | sort"):
            data = self.displayed(cmd)[0]
            self.assertIn(b'feat: add svc', data)
            self.assertIn(b'01:23:09 +0000', data)
            self.assertNotRegex(data, rb'example.invalid|0930|0545')
        stamp = '2031-02-03 04:05:06 +0930'
        converted = '2031-02-02 18:35:06 +0000'
        for fmt, expected in (('%s|%ai', stamp + '|' + converted), ('%ai|%s', converted + '|' + stamp)):
            stream = policy.OutputFilter("git log --format='" + fmt + "' | sort", ENV).stream(1)
            self.assertEqual(stream.feed((stamp + '|' + stamp).encode(), eof=True), expected.encode())

    def test_ref_pipe_does_not_make_metadata_into_file_text(self):
        for pipe in ('cat', 'sort'):
            cmd = "git branch --format='%(committername)' | " + pipe + '; cat a.py'
            data = self.displayed(cmd)[0]
            self.assertNotIn(b'Imaginary Committer', data)
            self.assertTrue(data.endswith((self.repo / 'a.py').read_bytes()))

    def test_substitution_and_adjacent_redirection_leave_file_reads_intact(self):
        for before in ('echo "on $(git branch --show-current)"', 'v=$(printf "$(printf ok)")',
                       'v=$(echo "before; cat a.py; after")', 'echo ok > copy; echo again >> copy'):
            cmd = before + "; cat a.py; sed -n '3p' a.py; git show HEAD:svc.py; echo password=fiction"
            self.assertEqual(self.displayed(cmd)[0], self.invoke(cmd)[0].replace(b'password=fiction', b'password=[redacted]'))
        for cmd in ('s=$(cat a.py); echo "$s"', 'echo "$(printf password=fiction)"',
                    "echo $(printf 'password=fiction'); cat app.log",
                    'echo password=fiction > copy; cat ./copy',
                    'echo password=fiction >> copy; cat copy',
                    'echo password=fiction > "copy"; cat copy',
                    'echo password=fiction > copy; for f in copy; do cat "$f"; done'):
            self.assertNotRegex(self.displayed(cmd)[0], rb'fict_password_782|fiction|fixture')

    def test_literal_filename_substitutions_only(self):
        for reader in ('cat "$(printf svc.py)"', """sed -n '1,2p' "$(printf '%s' svc.py)" """,
                       'git show "HEAD:$(printf svc.py)"', 'git show "HEAD:svc.py"'):
            cmd = 'echo "BR=$(git branch --show-current)"; ' + reader + '; echo password=fiction'
            self.assertEqual(self.displayed(cmd)[0], self.invoke(cmd)[0].replace(b'password=fiction', b'password=[redacted]'))
        for arg in ('$(printf app.log)', '$(echo app.log)', '$(printf %s app.log)'):
            self.assertNotIn(b'fixture', self.displayed('cat "' + arg + '"; echo ok')[0])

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

    def test_changed_credentials_hide_the_value_and_keep_the_action(self):
        phrases = ('password changed to fiction_782', 'password set to fiction_782',
                   'password has been reset to fiction_782', 'Your temporary password is: fiction_782',
                   'new token issued: fiction_782', 'token refreshed, value=fiction_782',
                   '密码已重置为 fiction_782', '密码已改为：fiction_782',
                   '数据库口令已经更新为“fiction_782”', 'accessToken was rotated to "fiction_782"',
                   '密码 已重置为 fiction_782', 'TOKEN refreshed, value = fiction_782')
        self.compare('\n'.join('INFO ' + text + ' order=17' for text in phrases))
        self.compare('password changed to fiction_782, token issued: fiction_782 status=200\n'
                     '密码已重置为 fiction_782，令牌已更新为：fiction_782，订单号：123\n'
                     '\033[32mnew token\033[0m issued: \033[33mfiction_782\033[0m')
        for text in phrases:
            with self.subTest(message=text):
                self.compare(json.dumps({'message': text, 'ok': True}, ensure_ascii=False))
                self.compare(json.dumps({'text': text, 'items': [text]}, ensure_ascii=False))
        self.compare('✔ changes password (2.75ms)\nok 1 - reset password (15ms)\n'
                     '✔ save password (1.2ms) token=fiction_782')
        for value in ("a'bcdef", 'fake&more#1', 'demo_1+2==', 'demo"345', 'demo,a;b'):
            self.assertEqual(output('printf data', 'password set to ' + value, 1, []), b'password set to [redacted]')
        self.assertEqual(output('echo data', 'password changed to "demo phrase" status=200', 2, []),
                         b'password changed to "[redacted]" status=200')
        self.compare('{"items":["new token issued: Bearer fiction_782"]}')
        self.compare("password set to fiction_782,order=17;ok=true\n"
                     "new token issued: fiction_782;status=401\n"
                     "secret rotated to fiction_782,token=fiction_782")
        source_record = json.dumps({'source': 'password changed to fiction_782', 'code': phrases[0]})
        self.assertEqual(output('echo data', source_record, 1, []), source_record.encode())
        self.compare("token refresh works\nsecret not found\nUnexpected token 'const'\n"
                     "token refresh works password=fiction_782\npassword is too short\ntoken has expired")
        source = 'print("password changed to fiction_782")\n'
        self.assertEqual(output('cat sample.py', source, 1, [1]), source.encode())

    def test_reference_shapes_and_unknown_key_roles(self):
        self.compare('filterKey: price\nactiveKey: tab-2\nmenuKey=settings\nconfigKey: app.timeout')
        refs = dict(filter_key='unitPrice', activeKey='panel-4', menuKey='settings',
                    config_key='app.network.timeout', selectedRowKey='order_id', tableFilterKey='status')
        self.compare(json.dumps(refs))
        self.compare(repr(refs))
        for name in (*refs, 'active_key', 'menu_key', 'configKey'):
            self.compare(f'{name}=fiction_782')
            for value in ('sk-' + 'a' * 28, 'ghp_' + 'b' * 36, 'secret', 'abc123xyz', 'abc.def456',
                          'sk_live_test', 'private_key', 'master_key', 'whsec_sample', 'rk_live_sample'):
                self.assertEqual(output('echo data', f'{name}={value}', 1, []).decode(), f'{name}=[redacted]')
        for name in ('deployKey', 'MASTER_KEY', 'clientSecretKey', 'secretFilterKey', 'shippingKey'):
            self.assertEqual(output('echo data', f'{name}=price', 1, []).decode(), f'{name}=[redacted]')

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

    def test_arbitrary_key_prefixes_and_nonsecret_references(self):
        keys = ('MASTER_KEY DEPLOY_KEY APP_KEY SERVICE_ROLE_KEY AES_KEY ssh_key cloudSyncKey '
                'blobSigningKey XMLKey mobile-key keyboardKey app.service.key shipperKEY MASTERKEY tenantkey').split()
        self.compare(json.dumps(dict.fromkeys(keys, 'fiction_782')))
        self.compare('\n'.join(f'\033[32m{k}\033[0m{sep}"fiction_782" retry=1'
                               for k in keys for sep in ('=', ': ', '：', ' ')))
        self.compare('--master-key fiction_782 --console-key=fiction_782 --rotate-key "fiction_782"')
        self.compare('primary_key=id sort_key=created_at foreign_key=order_id partition_key: user_id '
                     'cache_key: orders:page:2 key=42 KEY_COUNT=5 public_key_path=./id.pub monkey=fruit')
        self.compare('{"sortKey":"created_at","foreign_key":"order_id","cache_key":"orders:page:2","key":42}')
        self.compare('cache_key=fiction_782 primary_key=fiction_782')
        self.compare('cache_key=slot.87 cacheKey: ledger.items.832 column_key: item_id')
        self.compare('{"cacheKey":"catalog/view/299","count":3}')

    def test_business_keys_preserve_only_matching_references(self):
        self.compare("""hotkey: ctrl+k
sortKey: createdAt
queryKey: users
i18nKey: home.title
rowKey: id
storageKey=theme
groupKey=status
dataKey: amount
shortcutKey: F5
event_key: login
routing_key: orders.created
translation_key=home.title
idempotency_key: order-99
object_key: uploads/a.png
cacheKey=user:12""")
        record = dict(sort_key='lastModifiedAt', i18n_key='menu.file.open', rowKey='invoice_id',
                      shortcutKey='Cmd+Shift+P', eventKey='cart.added', cacheKey='user:12',
                      storageKey='layout', objectKey='assets/icons/cart.svg', idempotencyKey='invoice-7',
                      hmacKey='fiction_782', APP_KEY='fiction_782')
        self.compare(json.dumps(record))
        self.compare(repr(record))
        self.compare('cacheKey="user:12" user=fiction_782 APP_KEY=fiction_782\n'
                     'cache_key: user:12 token=fiction_782\n'
                     '\033[32msortKey\033[0m: createdAt --master-key fiction_782')

    def test_key_exceptions_do_not_apply_to_secrets(self):
        keys = ('hotkey sortKey queryKey i18nKey rowKey storageKey groupKey dataKey shortcutKey '
                'event_key routing_key translation_key idempotency_key object_key cacheKey').split()
        self.compare(json.dumps(dict.fromkeys(keys, 'fiction_782')))
        self.compare('\n'.join(f'{key}=fiction_782' for key in keys))
        for key in ('MASTER_KEY', 'APP_KEY', 'DEPLOY_KEY', 'SERVICE_ROLE_KEY', 'AES_KEY', 'ssh_key',
                    'hmacKey', 'RAILS_MASTER_KEY', '--master-key', 'secretQueryKey', 'api.storageKey'):
            with self.subTest(key=key):
                raw = f'{key}=theme {key}=user:12 {key}=home.title'
                self.assertEqual(output('echo data', raw, 1, []).decode(), ' '.join([f'{key}=[redacted]'] * 3))
        for key, value in (('cacheKey', 'token:secret'), ('queryKey', 'ghp_' + 'a' * 36),
                           ('storageKey', 'a' * 48), ('object_key', '/Users/demo/private.txt'),
                           ('queryKey', 'npm_' + 'a' * 16), ('dataKey', 'hf_' + 'a' * 20),
                           ('storageKey', 'service_secret'), ('idempotencyKey', 'sk-123456'),
                           ('queryKey', 'fakeSecretValue'), ('cacheKey', 'user:demo'),
                           ('sortKey', 'deadbeefdeadbeef'), ('eventKey', 'test_token'),
                           ('routing_key', 'sk-fictsecretfortests'), ('idempotency_key', 'f4a3bc7d-02c1')):
            with self.subTest(key=key):
                raw = json.dumps({key: value})
                self.assertEqual(output('echo data', raw, 1, []).decode(), json.dumps({key: '[redacted]'}))

    def test_short_status_messages_keep_neighboring_secrets_hidden(self):
        self.compare("""Unexpected token 'export'
password is too short
token has expired
pass: 10
SyntaxError: Unexpected token 'export' jwt=fiction_782
password is too short SMTP_PASS=fiction_782
token has expired token=fiction_782
Unexpected token 'fiction_782'
password is fiction_782
pass: fiction_782""")
        for raw in ('pass=10', 'pass: 0123', 'pass: 123456', 'SMTP_PASS: 10', 'pass: "10"'):
            with self.subTest(raw=raw):
                self.assertIn(b'[redacted]', output('echo data', raw, 1, []))

    def test_diagnostic_words_do_not_exempt_credentials(self):
        self.compare("""ℹ pass 2
# pass 12
pass=10 fail=2
{"pass":12,"fail":0}
PASS src/a.test.js
auth 200
jwt: enabled
SyntaxError: Unexpected token '}' at line 7
Invalid token at position 14
Password updated for order 12
Password updated successfully
Password updated SMTP_PASS=fiction_782 id=303
Unexpected token end
password must be at least 8 characters
PASS src/main.test.ts SMTP_PASS=fiction_782
ℹ pass 12 jwt=fiction_782
auth 401 password is fiction_782
pass=fiction_782 fail=2
{"pass":"fiction_782","fail":0}
password is fiction_782 jwt=fiction_782""")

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
