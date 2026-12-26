"""Second v1.5.0 field report. Git L2/L3/L5 and M2/M3 live in test_git_display."""
import json
import random
import unittest

from helpers import load

policy = load('scripts/mac/output_filter.py', 'privacy_runtime')
ENV = dict(MAC_PROJECT_DIR='/Volumes/Demo Disk/repo', MAC_PROJECT_MOUNT='/mount', TZ='UTC')
MASK = '[redacted]'


def output(command, raw, fd, widths):
    stream = policy.OutputFilter(command, ENV).stream(fd)
    data = raw.encode()
    chunks = []
    offset = 0
    for width in widths:
        if offset >= len(data):
            break
        chunks.append(stream.feed(data[offset:offset + width]))
        offset += width
    chunks.append(stream.feed(data[offset:]))
    chunks.append(stream.feed(b'', eof=True))
    return b''.join(chunks)


class RuntimeReport(unittest.TestCase):
    def check(self, raw, expected, command='printf data', fds=(1, 2)):
        for fd in fds:
            for width in (1, 23, 65536):
                with self.subTest(fd=fd, width=width, command=command, raw=raw[:60]):
                    self.assertEqual(output(command, raw, fd, [width] * len(raw.encode())), expected.encode())

    def test_l1_keywords_and_shell_trace_are_not_source_provenance(self):
        self.check('export API_TOKEN=fict-1\n', 'export API_TOKEN=[redacted]\n')
        for prefix in ('import', 'return', 'throw', 'const', 'let', 'var', 'set', 'declare',
                       'echo', '+', '>', '#', '//', 'export', '++'):
            row = prefix + ' API_TOKEN=fict-1 email=demo@example.invalid ip=203.0.113.7 /Users/demo/x'
            self.check(row, prefix + ' API_TOKEN=[redacted] email=[email] ip=[ip] ~/x')
            self.check(row, row, 'cat sample.sh', (1,))
            self.check(prefix + ' {"token":"fict-1"}', prefix + ' {"token":"[redacted]"}')

    def test_l4_structured_paths_and_python_arrays(self):
        for row in ("['/Users/virtual_user_782/a']", "{'file': '/Users/virtual_user_782/a'}",
                    '["/Users/virtual_user_782/a"]', '["/Users/virtual_user_782/a", "ok"]'):
            self.check(row, row.replace('/Users/virtual_user_782', '~'), 'python3 demo.py')
        obj = dict(file='/Users/demo/a', filePath='/Users/demo/b', dir='/home/demo/src',
                   stack='  at main (/Users/demo/test.js:1:4)', requireStack=['/Users/demo/x'],
                   source='open("/Users/demo/literal")', order=123)
        raw = json.dumps(obj, indent=2)
        self.check(raw, raw.replace('/Users/demo/', '~/').replace('/home/demo/', '~/')
                   .replace('~/literal', '/Users/demo/literal'))

    def test_l6_l9_m5_assignment_aliases_and_punctuation(self):
        for label in ('password', 'API_TOKEN', '口令', '密钥', '访问令牌', '用户名', 'pwd',
                      'passphrase', 'session_id', 'app.password', '密码'):
            for suffix in (' = "fict-1"', "='fict-1'", '：fict-1，订单号：ORD-1，金额：99.80'):
                self.check(label + suffix, label + suffix.replace('fict-1', MASK))
        self.check('{"口令":"fict-1","session_id":"fict-2"}', '{"口令":"[redacted]","session_id":"[redacted]"}')

    def test_l7_bare_tokens(self):
        for prefix in ('sk-', 'npm_', 'xoxb-', 'glpat-'):
            token = prefix + 'fake' * 9
            self.check('got ' + token + ' retry=0\n["' + token + '"]', 'got [redacted] retry=0\n["[redacted]"]')

    def test_l8_tables_maps_and_named_values(self):
        self.check('token,id\nx,ok\nid,token\nok,y\n', 'token,id\n[redacted],ok\nid,token\nok,[redacted]\n')
        for raw in ("┌─────────┬──────────┐\n│ (index) │ token    │\n├─────────┼──────────┤\n"
                    "│ 0       │ 'fict-1' │\n└─────────┴──────────┘\n",
                    '| name | token |\n| ---- | :---: |\n| demo | fict-1 |\n',
                    'order,token,amount\n"1,2","fict-1",99.80\n3,fict-1,99.80\n',
                    "Map(1) { 'token' => 'fict-1' }\n",
                    '[{"name":"API_TOKEN", "value":"fict-1"}, {"name":"order","value":"ORD-1"}]\n',
                    '{"value":"fict-1", "name":"DB_PASSWORD"}\n',
                    '- name: API_TOKEN\n  value: fict-1\n- name: order\n  value: ORD-1\n'):
            self.check(raw + 'READY\nx,y,z\n', raw.replace('fict-1', MASK) + 'READY\nx,y,z\n')

    def test_l10_l11_ipv6_and_free_text(self):
        self.check('addr:2001:db8:1:2:3:4:5:6', 'addr:[ip]')
        self.check('addr:2001:db8::f up\naddr:::1', 'addr:[ip] up\naddr:::1')
        for row in ('password is fict-1, retry', 'curl -u demo:fict-1 https://example.invalid',
                    'redis-cli -p fict-1', '-p fict-1', 'mysql -pfict-1', 'mysql -p fict-1', 'serial=fict-1'):
            shown = row.replace('demo:fict-1', MASK).replace('fict-1', MASK)
            self.check(row, shown)
        for label, place in (('城市：', '虚构港湾'), ('城市=', 'Demo'), ('城市: ', 'FictionHarbor')):
            self.check(label + place, label + '[location]')
        self.check('city=Demo lng=101.2 order=17', 'city=[location] lng=[location] order=17')
        self.check('ssh -p 2222 host\nmkdir -p src\n', 'ssh -p 2222 host\nmkdir -p src\n')

    def test_m1_m9_file_producers_and_unified_diff(self):
        source = 'API_KEY = os.environ.get("API_KEY", "sample")\n---\nuser=fixture\ntoken="literal"\n'
        self.check(source, source, 'cat a.py; echo ---; cat b.txt', (1,))
        self.check(source.split('---')[0] + 'token=fict-1', source.split('---')[0] + 'token=[redacted]',
                   'cat a.py; echo token=fict-1', (1,))
        patch = '--- a.js\n+++ b.js\n@@ -1 +1 @@\n- password = "old"\n+ password = "new"\n'
        self.check(patch, patch, "sed 's/old/new/' a.js > b.js; diff -u a.js b.js", (1,))
        self.check(patch + 'token=fict-1\n', patch + 'token=[redacted]\n', 'diff -u a.js b.js; echo token=fict-1', (1,))

    def test_m4_key_fragment_must_not_consume_the_next_record(self):
        begin = '-----BEGIN ' + 'PRIVATE KEY-----\n'
        for rest in ('READY\n', 'OK\n', 'DONE\n', 'INFO ready order=17\n', 'token=fict-1\n', '{"order":17}\n'):
            self.check(begin + 'ABCD' * 16 + '\n' + 'A' * 65 + '\n' + rest,
                       MASK + '\n' + rest.replace('fict-1', MASK))
        self.check(begin + 'READY\n', MASK + '\nREADY\n')

    def test_m6_m7_m8_preserve_versions_states_and_header_suffix(self):
        raw = 'fictpkg==1.2.3.4\npassword: required\nlocation: src/index.ts:14:2\n'
        self.check(raw, raw)
        self.check('1.2.3.4\nok\n', '1.2.3.4\nok\n', 'tool --version; echo ok', (1,))
        self.check('Authorization: Bearer x status=401 token=fict-1',
                   'Authorization: [redacted] status=401 token=[redacted]')

        self.check('Authorization: Basic eHl6ZA== status=401', 'Authorization: [redacted] status=401')
        self.check('Authorization: Digest username="demo", nonce="opaque"', 'Authorization: [redacted]')

    def test_private_streams_one_notice_and_independent_state(self):
        for raw in ('name\nhost\n', 'name\nhost', 'name\r\nhost\r\n'):
            self.check(raw, MASK + raw[len(raw.rstrip('\r\n')):], 'whoami; hostname', (1,))
        cmd = policy.OutputFilter('printf data', ENV)
        out, err = cmd.stream(1), cmd.stream(2)
        self.assertEqual(out.feed(b'id,token\n'), b'id,token\n')
        self.assertEqual(err.feed(b'17,plain\n'), b'17,plain\n')
        self.assertEqual(out.feed(b'17,synthetic\n'), b'17,[redacted]\n')

    def test_randomized_combinations_and_chunk_invariance(self):
        rng = random.Random(150043)
        cases = [('export API_TOKEN=fict-1', 'export API_TOKEN=[redacted]'),
                 ('+ password = "fict-2"', '+ password = "[redacted]"'),
                 ('\033[32m# 密码：fict-3，金额：9.00\033[0m', '\033[32m# 密码：[redacted]，金额：9.00\033[0m'),
                 ('addr:2001:db8::f up', 'addr:[ip] up'),
                 ('{"stack":["/Users/demo/x"],"order":\n  123}', '{"stack":["~/x"],"order":\n  123}'),
                 ("['/Users/demo/src']", "['~/src']"),
                 ('Authorization: Bearer x status=401', 'Authorization: [redacted] status=401'),
                 ('token,id\nfict-4,17', 'token,id\n[redacted],17'),
                 ('pkg==1.2.3.4', 'pkg==1.2.3.4'),
                 ('READY', 'READY')]
        for iteration in range(64):
            pairs = rng.choices(cases, k=9)
            sep = rng.choice(('\r\n', '\n'))
            tail = rng.choice(('', sep))
            raw, expected = (sep.join(lines) + tail for lines in zip(*pairs))
            command = rng.choice(('printf data', '{ node app.js; }', 'python3 x.py; exit 17', 'echo data | sed -n 1p'))
            widths = [rng.randint(1, 33) for _ in range(len(raw))]
            for fd in (1, 2):
                with self.subTest(iteration=iteration, command=command, fd=fd):
                    for split in ([], widths, [1] * len(raw.encode())):
                        self.assertEqual(output(command, raw, fd, split), expected.encode())
