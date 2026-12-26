"""v1.5.0 field report F1–F14. Git-specific formats are in test_git_display."""
import json
import shlex
import unittest

from helpers import load

policy = load('scripts/mac/output_filter.py', 'privacy_output')
ENV = dict(MAC_PROJECT_DIR='/Volumes/Test Drive/demo', MAC_PROJECT_MOUNT='/mount', TZ='UTC')
TOKEN = 'fake_token_test_123'
MAIL = 'demo@example.invalid'
IP = '203.0.113.77'


class FieldReport(unittest.TestCase):
    def check(self, raw, expected, command='printf data', fds=(1, 2), widths=(1, 19, 65536)):
        raw = raw.encode()
        for fd in fds:
            for width in widths:
                with self.subTest(fd=fd, width=width, command=command[:40], data=raw[:55]):
                    stream = policy.OutputFilter(command, ENV).stream(fd)
                    actual = b''.join(stream.feed(raw[i:i + width]) for i in range(0, len(raw), width))
                    self.assertEqual(actual + stream.feed(b'', eof=True), expected.encode())

    def test_f1_resume_after_prose_on_both_streams_and_statuses(self):
        for field in ('user', 'host', 'email', 'password', 'token', 'lang', 'tz'):
            first = MAIL if field == 'email' else 'demo_user'
            raw = field + '=' + first + ' logged in token=' + TOKEN + ' email=' + MAIL + ' ip=' + IP + '\n'
            expected = field + ('=[email]' if field == 'email' else '=[redacted]')
            expected += ' logged in token=[redacted] email=[email] ip=[ip]\n'
            for end in ('true', 'false', 'exit 3', 'exit 17'):
                self.check(raw, expected, 'echo ' + shlex.quote(raw.strip()) + '; ' + end)
        raw = 'email=demo@example.invalid and logged in, order=17 token=fake_token_test_123 after\n'
        self.check(raw, raw.replace(MAIL, '[email]').replace(TOKEN, '[redacted]'))

    def test_f2_inspect_pprint_table_and_nested_strings(self):
        js = ("{\n  email: 'demo@example.invalid',\n  token: 'fake_token_test_123',\n"
              "  order: { id: 'ORD-1', amount: 199.5 },\n  note: 'a long enough line to wrap the object output'\n}\n")
        py = ("{'标签': '中文', 'email': 'demo@example.invalid',\n 'order': {'paid': True},\n"
              " 'token': 'fake_token_test_123'}\n")
        table = "│ 0 │ 'demo@example.invalid' │ 199.50 │\n"
        for raw, cmd in [(js, 'node app.js'), (py, 'python3 app.py'), (table, 'node app.js')]:
            self.check(raw, raw.replace(TOKEN, '[redacted]').replace(MAIL, '[email]'), cmd)

    def test_f3_credential_styles(self):
        for line in ('DB_PASSWORD=fake_password_test_456', 'db:\n  password: fake_password_test_456\n  port: 5432',
                     'db_1  | password=fake_password_test_456 ready', '密码：fake_password_test_456',
                     'FAILED tests/test_a.py::test_x - AssertionError: token=fake_token_test_123',
                     'command --password fake_password_test_456 --port 5432',
                     "cli --password 'two words' ok", 'TOKEN="fake_token_test_123"'):
            self.check(line, line.replace('fake_password_test_456', '[redacted]').replace(
                'two words', '[redacted]').replace(TOKEN, '[redacted]'))
        self.check('curl -H "Authorization: Bearer fake_token_test_123" /api',
                   'curl -H "Authorization: [redacted]" /api')

    def test_f4_color_is_not_a_field_boundary(self):
        for raw in ('\033[32mOK\033[0m email=demo@example.invalid ip=203.0.113.77\n',
                    '\033[1;34memail\033[0m=\033[36mdemo@example.invalid\033[0m order=7\r\n',
                    '\033[31mERROR\033[m logged in token=fake_token_test_123 retry=3\n'):
            self.check(raw, raw.replace(MAIL, '[email]').replace(IP, '[ip]').replace(TOKEN, '[redacted]'))

    def test_f6_paths_inside_diagnostics(self):
        for line in ('- /Users/demo_user/Projects/demo/index.js',
                     'open "/Users/demo_user/Projects/demo/x.json" failed',
                     "  errno: -2, path: '/Users/demo_user/Projects/demo/file.js'",
                     "  path: '/Volumes/Test Drive/demo/file.js',",
                     'open "/Volumes/Other Disk/Projects/X" failed'):
            self.check(line, line.replace('/Users/demo_user', '~').replace('/Volumes/Test Drive/demo', '[project]')
                       .replace('/Volumes/Other Disk', '[local]'))

    def test_f7_arrays_and_encoded_objects_keep_original_layout(self):
        value = '["demo@example.invalid","203.0.113.77",5,["::1"],{"amount":9.00}]'
        nested = json.dumps({'raw': '{"token":"fake_token_test_123","paid":true}', 'note': '普通'}, ensure_ascii=False)
        for row in (value, nested, json.dumps({'payload': nested}, ensure_ascii=False)):
            self.check(row, row.replace(MAIL, '[email]').replace(IP, '[ip]').replace(TOKEN, '[redacted]'))
        code = json.dumps({'code': 'token=literal', 'example': '{"token":"literal"}'})
        self.check(code, code)

    def test_f8_ipv6_not_an_assignment_exception(self):
        self.check('addr=2001:db8::77 up', 'addr=[ip] up')
        self.check('client_addr=2001:db8::77 retry=2', 'client_addr=[ip] retry=2')

    def test_f9_typed_secrets_and_device_values(self):
        for value in ('ghp_' + 'FAKEfake' * 4 + '1234', 'AKIA' + 'EXAMPLE1' * 2,
                      'eyJ' + 'a' * 14 + '.eyJ' + 'b' * 20 + '.' + 'c' * 30):
            self.check('key ' + value + ' used', 'key [redacted] used')
        self.check('uid=501(demo_user) gid=20(staff)', 'uid=[redacted] gid=[redacted]')
        self.check('mac_address=02:00:5e:10:00:00 serial_number=FAKE12345 ok=true',
                   'mac_address=[redacted] serial_number=[redacted] ok=true')
        self.check('device 02:00:5e:10:00:00 ready', 'device [redacted] ready')
        self.check('Location: https://example.invalid/api?token=fake&status=ok',
                   'Location: https://example.invalid/api?token=[redacted]&status=ok')
        self.check('location=ExampleCity lat=12.345 lon=67.89 ok=true',
                   'location=[location] lat=[location] lon=[location] ok=true')
        self.check('Serial Number (system): DEMO12345', 'Serial Number (system): [redacted]')
        self.check('位置：ExampleCity 纬度：12.345 经度：67.89', '位置：[location] 纬度：[location] 经度：[location]')

    def test_f9_independent_location_in_monitor_error_and_business_control(self):
        for raw in ('location=FictionValley stage=4', 'location=Fiction Valley stage=4',
                    '位置：FictionValley stage=4'):
            self.check(raw + '\n', raw[:raw.index('Fiction')] + '[location] stage=4\n',
                       'printf "%s\\n" ' + shlex.quote(raw) + ' >&2; exit 17')
        self.check('{"location":"warehouse","order":17}', '{"location":"warehouse","order":17}')
        self.check('uid=502(example_bird) gid=22(group_xyz) groups=22(group_xyz),20(staff) ok=true',
                   'uid=[redacted] gid=[redacted] groups=[redacted] ok=true')

    def test_f1_prefix_and_following_record_share_policy(self):
        for start in ('user=demo_user', 'token=fake_token', 'INFO token=fake_token', '2026-01-02 10:11:12 user=demo'):
            raw = start + ' request={"token":"fake","amount":2.00}'
            expected = start.split('=')[0] + '=[redacted] request={"token":"[redacted]","amount":2.00}'
            self.check(raw, expected)
        self.check('email = demo@example.invalid token = hidden', 'email = [email] token = [redacted]')
        self.check('  DB_PASSWORD=fake\n    DB_PASSWORD=fake\n', '  DB_PASSWORD=[redacted]\n    DB_PASSWORD=[redacted]\n')
        self.check('warn password="two words" order=17', 'warn password="[redacted]" order=17')
        self.check('trace=https://user:fake@example.invalid user=demo mail=demo@example.invalid',
                   'trace=https://[redacted]@example.invalid user=[redacted] mail=[email]')
        self.check('user: created successfully token=fake', 'user: created successfully token=[redacted]')

    def test_f9_key_block_across_chunks_and_unfinished_key(self):
        for descriptor in ('PRIVATE KEY', 'OPENSSH PRIVATE KEY', 'RSA PRIVATE KEY'):
            begin = '-----BEGIN ' + descriptor + '-----\n'
            end = '-----END ' + descriptor + '-----\n'
            self.check('before\n' + begin + 'synthetic-only\nabcdef\n' + end + 'ok\n',
                       'before\n[redacted]\nok\n')
            self.check(begin + 'synthetic-only', '[redacted]\n')
            record = json.dumps({'raw': '{"token":"fake","order":17}'}) + '\n'
            self.check(begin + 'secret\n' + end + record, '[redacted]\n' + record.replace('fake', '[redacted]'))

    def test_f10_readers_and_labels_preserve_file_bytes(self):
        file = '{"email":"demo@example.invalid","token":"literal","amount":9.00}\nDB_PASSWORD=literal\n'
        for command in ('git status --short; cat ../src/data.json', 'cd repo && git status --short; cat ../src/data.json',
                        'git status --short; cat ../src/sample.txt; false', 'cat ../src/data.json; echo done',
                        'git status --short; cat ../src/data.json; echo done', 'echo start; cat sample.txt'):
            self.check(file, file, command, (1,))
        self.check('token=fake\n' + file, 'token=[redacted]\n' + file,
                   'echo token=fake; cat sample.txt', (1,))
        self.check('token=fake\n', 'token=[redacted]\n', 'cat app.log; echo done')

    def test_f11_normal_and_unified_diff_preserve_source(self):
        data = ('1c1\n< const token = "literal";\n---\n> token = "literal"\n'
                '2a3\n> DB_PASSWORD=literal\n')
        self.check(data, data, 'diff config.js config.py', (1,))
        hunk = '--- one\n+++ two\n@@ -1 +1 @@\n-worker {"token":"literal"}\n+password=literal\n'
        self.check(hunk, hunk, 'diff -u config.js config.py', (1,))
        self.check(data + 'token=fake\n', data + 'token=[redacted]\n', 'diff config.js config.py; echo token=fake', (1,))

    def test_f12_mail_and_package_versions(self):
        raw = 'added left-pad@1.3.0 and @org/a@2.0.1-beta.3\nfrom demo@example.invalid\n'
        self.check(raw, raw.replace(MAIL, '[email]'), 'npm test')

    def test_f13_keep_exception_context(self):
        raw = 'RuntimeError: sync failed token=fake_token_test_123 order_id=ORD-1 amount=199.50 retry=3\n'
        for cmd in ('python3 task.py', 'node app.js', 'npm test'):
            self.check(raw, raw.replace(TOKEN, '[redacted]'), cmd)

    def test_f14_recover_next_record_and_keep_status(self):
        raw = '{"token":"fake_token_test_123","amount":\n{"token":"fake_token_test_123","amount":10}\nREADY\n'
        self.check(raw, '[redacted: incomplete output]\n{"token":"[redacted]","amount":10}\nREADY\n')
        nested = '{"user":\n{"token":"fake_token_test_123"}\n}\n'
        self.check(nested, nested.replace(TOKEN, '[redacted]'))
        for cmd in ('node --version', 'git --version', 'custom --version', 'moli --version'):
            self.check('1.2.3.4\n', '1.2.3.4\n', cmd, (1,))
        self.check('1.2.3.4\n', '[ip]\n')
        self.check('ip=1.2.3.4\n', 'ip=[ip]\n', 'custom --version')
        self.check('1.2.3.4\ntoken=fake\n', '[ip]\ntoken=[redacted]\n', 'node --version; echo token=fake')
        for value in ('user: created successfully', 'host: ok', 'token: null', 'version 1.2.3.4',
                      'version=1.2.3.4', 'v1.2.3.4', '{"token":null,"order":17}'):
            self.check(value, value)
