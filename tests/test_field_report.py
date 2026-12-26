"""Third v1.5.0 field report. F02/F03 use real synthetic Git repositories in test_git_display."""
import json
import random
import unittest

from test_runtime_privacy import output, policy, ENV


class FieldReport(unittest.TestCase):
    def check(self, sample, expected=None):
        if expected is None:
            expected = sample
        for fd in (1, 2):
            for widths in ([], [1] * len(sample.encode()), [7, 11, 3] * len(sample)):
                with self.subTest(fd=fd, sample=sample[:50], chunk=widths[:1]):
                    actual = output('python3 sample.py; exit 3', sample, fd, widths)
                    self.assertEqual(actual.decode(), expected)

    def masked(self, sample, *extra):
        expected = sample
        for value in ('fict_password_782', 'fict_token_782_test', 'virtual_user_782') + extra:
            expected = expected.replace(value, '[redacted]')
        self.assertNotEqual(sample, expected)
        self.check(sample, expected)

    def test_f01_headings_and_line_counts(self):
        wrapper = 'T=qa-accept-test; cd ./$T 2>/dev/null || cd ../$T || exit 9\n'
        source = 'def login(user: str, password: str) -> bool:\npassword = "fict_password_782"\n'
        for cmd in ('echo "--- python ---"; cat a.py; echo "--- data ---"; cat b.txt',
                    'wc -l a.py; echo "== snippet =="; cat a.py; wc -c flags.json; cat flags.json',
                    'echo "files:"; cat flags.json; wc -l a.py; false', 'echo "== a"; cat a.py; echo ---; cat b.txt', 'wc -l a.py; sed -n "4p;7p" a.py',
                    'echo "== cat;echo;cat"; cat a.py; echo ---; cat b.txt',
                    "sed -n '4p;7p' a.py; echo '--- b'; rg -n password a.py",
                    'echo; cat a.py', 'cat a.py; printf -- "---"; cat b.txt'):
            with self.subTest(cmd=cmd):
                self.assertEqual(output(wrapper + cmd, source, 1, []), source.encode())
        for cmd in ('echo "== token=fict-1"; cat a.py', 'echo "$x"; cat a.py', 'wc -l a.py; echo token=fict-1'):
            self.assertNotIn(b'fict-1', output(cmd, 'token=fict-1\n', 1, []))

    def test_f04_credential_encodings(self):
        for sample in ('PGPASSWORD=fict_password_782 MYSQL_PWD=fict_password_782 db_pass=fict_password_782',
                       r'body="{\"password\":\"fict_password_782\",\"page\":2}"',
                       r'{\"password\":\"fict_password_782\",\"ok\":true}',
                       '<user>virtual_user_782</user><password>fict_password_782</password><port>8080</port>',
                       "os.environ['DB_PASSWORD'] = 'fict_password_782'",
                       'credentials = { user = "virtual_user_782", password = "fict_password_782" }'):
            self.masked(sample)
        self.masked('E17   ~ token = "fict_token_782_old" -> "fict_token_782_new"', 'fict_token_782_old', 'fict_token_782_new')

    def test_f05_columns_and_pairs(self):
        for sample in ('value: fict_password_782\nname: MYSQL_PWD\norder: 739', 'id\ttoken\tstatus\n1\tfict_token_782_test\tok',
                       ' id |    password     | status\n----+-----------------+--------\n  1 | fict_password_782 | ok',
                       'NAME    PASSWORD            STATUS\nsvc-a   fict_password_782   Running',
                       '| id | user | status |\n|----|------|--------|\n| 1 | virtual_user_782 | ok |',
                       '- value: fict_password_782\n  name: DB_PASSWORD\n- value: fast\n  name: MODE\n',
                       '[ [ "password", "fict_password_782" ], [ "mode", "fast" ] ]',
                       '[["password","fict_password_782"],["mode","fast"]]',
                       'K8S3 {"name":"DB_PASSWORD","value":"fict_password_782"} '
                       '{"value":"fict_token_782_test","name":"API_TOKEN"} {"name":"MODE","value":"fast"}'):
            self.masked(sample)
        self.check('value: secret1\nname: DB_PASSWORD\nvalue: fast\nname: MODE\n',
                   'value: [redacted]\nname: DB_PASSWORD\nvalue: fast\nname: MODE\n')
        self.check('name: DB_PASSWORD\nvalue: fict test word\nready', 'name: DB_PASSWORD\nvalue: [redacted]\nready')
        self.check('password: |\n  {"key":"fict"}\nmode: fast', 'password: |\n  [redacted]\nmode: fast')
        self.check('- value: fast\n  name: MODE\n- value: ready\n')
        stream = policy.OutputFilter('printf data', ENV).stream(1)
        self.assertFalse(stream.feed(b'- value: fict_password_782\n'))
        self.assertIsNotNone(stream.deadline)
        self.assertNotIn(b'fict', stream.expire())
        self.assertEqual(stream.feed(b'READY\n'), b'READY\n')

    def test_f06_multiline_and_lists(self):
        for sample in ('password: |\n  fict_password_782\nport: 8080',
                       'password: >-\n  fict_password_782\n  fict_password_782\nmode: fast',
                       'tokens:\n  - fict_token_782_test\n  - fict_token_783_test\nmode: fast',
                       'passwords = ["fict_password_782", "fict_password_783"]',
                       'client_secret = """fict_token_782_test"""',
                       'client_secret = """\nfict_token_782_test\n"""\nport: 8080'):
            self.masked(sample, 'fict_token_783_test', 'fict_password_783')

    def test_f07_space_and_cli(self):
        for key in '密码 口令 密钥 访问令牌 用户名 pwd passphrase session_id app.password DB_PASSWORD API_TOKEN access_token'.split():
            self.masked(key + ' fict_password_782')
        for sample in ('token was fict_token_782_test and expired', 'using password fict_password_782 for login',
                       "the password 'fict_password_782' was rejected", 'redis-cli -a fict_password_782 ping',
                       'mysql -u virtual_user_782 -pfict_password_782 demo'):
            self.masked(sample)
        self.check('Authorization Bearer fict_token_782_test', 'Authorization [redacted]')
        self.masked('密码 plainword', 'plainword')
        self.masked('password plainword', 'plainword')
        self.check('Cookie sid=fict_token_782_test', 'Cookie [redacted]')

    def test_f08_chinese(self):
        for sample in ('登录密码：fict_password_782，账号：virtual_user_782，姓名：虚构甲，订单状态：已支付',
                       'login_user=virtual_user_782', '登录用户：virtual_user_782', '客户姓名：虚构甲，手机号：19900000782，身份证号：110101203102030782',
                       '收货地址：FictionHarbor 虚构路 7 号，联系人：虚构乙，数量：3',
                       '用户 virtual_user_782 登录失败，密码 fict_password_782 错误，剩余次数：2',
                       '登录账号[virtual_user_782]，新密码[fict_password_782]，结果[成功]'):
            self.masked(sample, '虚构甲', '虚构乙', '19900000782', '110101203102030782', 'FictionHarbor 虚构路 7 号')

    def test_f09_empty_and_types(self):
        self.check('usage: tool --user <USER:PASS> [--password PASSWORD]')
        self.check('password= retry=4\n{"password":null,"token":"","host":"localhost","ok":true}')
        self.check('{"password":null,"token":"","ok":true}\npassword: true\ntoken: undefined\npassword=""\n'
                   "error TS2322: Type '{ token: string; user: User; }' is not assignable to type 'Session'.\n"
                   'function login(user: string, password: string): Promise<Token>\n'
                   'interface Cfg { host: string; port: number; token?: string }')
        self.check('{"password":"true"}', '{"password":"[redacted]"}')

    def test_f10_headers(self):
        for sep in (' ', ', ', '，', '; ', '；', ' | ', '、', '\t', '\x1b[0m '):
            suffix = sep + 'order=ORD-1' + sep + '耗时：9ms'
            self.check('Authorization: Bearer fict_token_782_test' + suffix, 'Authorization: [redacted]' + suffix)
        for header in ('Authorization: Bearer fict_token_782_test', 'Cookie: sid=fict_token_782_test'):
            self.check(header + ' HTTP/1.1 401 12ms', header.split(':')[0] + ': [redacted] HTTP/1.1 401 12ms')
        self.check("req headers {Authorization: 'Bearer fict_token_782_test', Accept: 'text/html'} -> 401",
                   "req headers {Authorization: '[redacted]', Accept: 'text/html'} -> 401")
        self.check('Cookie: sid=fict_token_782_test; theme=dark status=200', 'Cookie: [redacted] status=200')

    def test_f11_typed(self):
        for prefix, size in [('sk_live_', 24), ('sk_test_', 24), ('AIza', 35), ('hf_', 34),
                             ('https://hooks.slack.invalid/services/T782FICT/B782FICT/', 24)]:
            self.check('using ' + prefix + ('Fict782Test' * 4)[:size] + ' now', 'using [redacted] now')

    def test_f12_identity(self):
        for sample in ('ssh virtual_user_782@fictional-host', 'Logged in as virtual_user_782',
                       'PGPASSWORD=fict_password_782 psql -h fictional-host -U virtual_user_782',
                       'FATAL: password authentication failed for user "virtual_user_782"',
                       'docker login -u virtual_user_782 --password fict_password_782',
                       'virtual_user_782   4021  0.0  0.1 node server.js',
                       'name: Fictional Developer, role: admin'):
            self.masked(sample, 'Fictional Developer', 'fictional-host')
        self.check('E05 203.0.113.77 - virtual_user_782 [03/Feb/2031:04:05:06 +0930] "GET / HTTP/1.1" 200',
                   'E05 [ip] - [redacted] [03/Feb/2031:04:05:06 [timezone]] "GET / HTTP/1.1" 200')
        self.check('E40 name: Fictional Developer, email: demo@example.invalid, role: admin',
                   'E40 name: [redacted], email: [email], role: admin')
        self.check('Deploying as Fictional Developer <demo@example.invalid> from fictional-host',
                   'Deploying as [name] <[email]> from [redacted]')

    def test_f13_paths(self):
        for line in ('gcc -I/Users/virtual_user_782/include main.c', 'vscode://file/home/virtual_user_782/project/a.ts',
                     r'C:\Users\virtual_user_782\Projects\demo', '.claude/projects/-Users-virtual_user_782-Projects-demo'):
            self.assertNotIn(b'virtual_user', output('printf data', line, 1, []))
        self.check('gcc -I/Users/virtual_user_782/include main.c', 'gcc -I~/include main.c')

    def test_f14_versions(self):
        self.check('"version": "1.2.3.4"\nkernel 1.2.3.4 driver=1.2.3.4 nginx/1.2.3.4')
        self.check('{"version":"1.2.3.4"}\nnumpy-203.0.113.77-py3\nuse std::collections::HashMap; fe::ed a::b 1::2')
        self.check('addr:2001:db8::f', 'addr:[ip]')

    def test_f15_status(self):
        self.check('token: invalid\nauthorization: denied\nlat=35ms lng=en location=header\n用户名：未填写，密码：必填，令牌：已过期，用户：3 人在线\n'
                   '密码：校验通过；登录账号：无；密钥：未配置\ntoken: valid\nuser: 3 records\nsecret: 0 found\n'
                   'Cookie: none  Authorization: missing  session: active  secret: not found')

    def test_f16_other(self):
        self.check('fix: rotate token ORD-1\nusage: tool --http-host-resolve <HOST:PORT:ADDR> --user <USER:PASS>')
        self.masked('auth（密码：fict_password_782）已更新')
        self.masked('【警告】密钥：fict_token_782_test】模块：支付')
        pem = '-----BEGIN ' + 'PRIVATE KEY-----\nRklDVElPTkFM\n-----END PRIVATE KEY-----\n'
        self.check(json.dumps(dict(key=pem, mode='fast')), json.dumps(dict(key='[redacted]', mode='fast')))
        self.check('offset=+0930\n2031-02-03T04:05:06Z start (TST)', 'offset=[timezone]\n2031-02-03T04:05:06Z start ([timezone])')

    def test_seed_782026(self):
        for index, (sample, keep) in enumerate(generated(), 1):
            with self.subTest(index=index):
                shown = output('printf data', sample, 1, []).decode()
                self.assertNotRegex(shown, r'fict[_.-]|virtual_user_|203\.0\.113\.|2001:db8:')
                for part in keep:
                    self.assertIn(part, shown)
                self.check(sample, shown)


    def test_random_credential_families(self):
        for seed in (782026, 20260150):
            sample = list(generated(seed, alternate=True))
            self.assertEqual(len(sample), 60)
            raw = '\n'.join(row for row, _ in sample)
            shown = output('python3 rnd.py; exit 3', raw, 1, []).decode()
            self.assertNotRegex(shown, r'fict_(?:pw|tok|sess)')
            for _, keep in sample:
                for part in keep:
                    self.assertIn(part, shown)
            self.check(raw, shown)


def generated(seed=782026, alternate=False):
    """Preserve the field run's order of random draws, including optional nested records."""
    rng = random.Random(seed)
    variants = {
        'pw': 'adminPass root_pwd smtp_password RABBITMQ_DEFAULT_PASS SPRING_DATASOURCE_PASSWORD oldPassword',
        'tok': 'authToken jwt signing_secret webhookSecret apikey bot_token private_token',
        'user': 'operator login account userName db_user owner', 'host': 'hostname server node machine',
        'cnpw': '支付密码 数据库密码 原密码 确认密码 管理员口令',
        'cntok': '接口密钥 授权码 刷新令牌 签名密钥', 'cnuser': '操作员 登录名 真实姓名 账户名 负责人',
    } if alternate else {}

    def sensitive():
        n = rng.randint(100, 999)
        kind = rng.choice('pw tok mail ip4 ip6 upath lpath user host cnpw cntok cnuser sess auth dsn'.split())
        quote = rng.choice(['', '"', "'"])
        eq = rng.choice(['=', ': ', ' = '])

        def pair(names, value):
            return rng.choice(variants.get(kind, names).split()) + eq + quote + value + quote

        def zh(names, value, separators='：:='):
            return rng.choice(variants.get(kind, names).split()) + rng.choice(separators) + value

        return {
            'pw': lambda: pair('password passwd db_password PASSWORD userPassword', f'fict_pw#{n}'),
            'tok': lambda: pair('token api_key accessToken client_secret refresh_token', f'fict_tok_{n}x'),
            'mail': lambda: rng.choice(['', 'email=', 'to: ', 'contact ']) + f'fict.dev{n}@example.invalid',
            'ip4': lambda: rng.choice(['', 'ip=', 'from ', 'client: ', 'remote_addr=']) +
            f'203.0.113.{n % 250}' + rng.choice(['', f':{n + 8000}']),
            'ip6': lambda: rng.choice(['peer ', 'addr=', '']) + f'2001:db8:{n:x}::{n % 99 + 1}',
            'upath': lambda: rng.choice(['at ', 'file=', "open '"]) + f'/Users/virtual_user_{n}/app/m{n}.ts:{n % 90}:7',
            'lpath': lambda: rng.choice(['in ', 'cwd=', 'path: ']) + f'/home/virtual_user_{n}/srv/x{n}.py',
            'user': lambda: pair('user username login_user', f'virtual_user_{n}'),
            'host': lambda: pair('host hostname', f'fict-host-{n}'),
            'cnpw': lambda: zh('密码 口令 登录密码', f'fict_pw_{n}'),
            'cntok': lambda: zh('令牌 密钥 访问令牌', f'fict_tok_{n}'),
            'cnuser': lambda: zh('用户名 姓名 账号', f'virtual_user_{n}', '：='),
            'sess': lambda: pair('session_id sessionId sid', f'fict_sess_{n}a'),
            'auth': lambda: f'Authorization: Bearer fict_tok_{n}zz',
            'dsn': lambda: rng.choice(['postgres', 'redis', 'mysql', 'amqp']) +
            f'://virtual_user_{n}:fict_pw_{n}@db{n}.example.invalid:5432/app',
        }[kind]()

    def normal():
        n = rng.randint(1, 999)
        return rng.choice([f'order=ORD-{n}', f'订单号：ORD-{n}', f'amount={n}.50', f"ok={rng.choice(['true', 'false'])}",
                           f'retries={n % 9}', f'status={rng.choice([200, 401, 503])}', f'耗时：{n}ms',
                           f'lib@{n % 9}.{n % 7}.0', f'pct={n % 100}%', f'step {n % 20}/20', '结果：成功'])

    prefixes = ['', '[INFO] ', '[错误] ', 'WARN  ', 'E/app: ', '2031-02-03T04:05:06Z ', 'ERROR in job#7 ',
                '--> ', '* ', '| ', '$ ', 'app-1  | ', '【告警】', 'throw ', '!! ']
    separators = [' ', ', ', '，', '; ', '；', ' | ', '、', '\t']
    for index in range(1, 61):
        parts = [rng.choice(['{}', '{}', '\x1b[31m{}\x1b[0m', '\x1b[1;33m{}\x1b[0m']).format(sensitive())
                 for _ in range(rng.randint(1, 3))]
        keep = [normal() for _ in range(rng.randint(1, 2))]
        parts.extend(keep)
        rng.shuffle(parts)
        sample = f'S{index:02d} ' + rng.choice(prefixes) + rng.choice(separators).join(parts)
        if rng.random() < .3:
            n = rng.randint(100, 999)
            obj = dict(n=n, ok=rng.random() < .5, password=f'fict_pw_{n}',
                       meta=dict(ip=f'203.0.113.{n % 250}', order=f'ORD-{n}'))
            items = list(obj.items())
            rng.shuffle(items)
            sample += rng.choice([' ', '\n', ' payload=']) + json.dumps(dict(items))
            keep.append(f'ORD-{n}')
        if rng.random() < .15:
            sample += '\n\nError: ' + rng.choice(['连接失败', 'timeout']) + ' ' + sensitive()
        yield sample, keep
