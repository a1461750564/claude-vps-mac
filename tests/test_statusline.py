import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest

from helpers import ROOT, load

WINDOW = 'CLAUDE_CODE_AUTO_COMPACT_WINDOW'
status = load('scripts/vps/claude-statusline-zh.py', 'statusline')


class StatusLine(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.script = self.home / 'statusline-zh.py'
        self.settings = self.home / 'settings.json'
        shutil.copyfile(ROOT / 'scripts/vps/claude-statusline-zh.py', self.script)
        self.data = {
            'model': {'display_name': '示例模型'},
            'effort': {'level': 'high'},
            'context_window': {
                'context_window_size': 200000,
                'current_usage': {'input_tokens': 3000, 'cache_creation_input_tokens': 0,
                                  'cache_read_input_tokens': 180000},
            },
        }

    def run_status(self, columns='80', **environment):
        env = dict(os.environ, COLUMNS=columns)
        for key in (WINDOW, 'MAC_PROJECT_DIR', 'MAC_PROJECT_MOUNT'):
            env.pop(key, None)
        env.update(environment)
        result = subprocess.run([sys.executable, '-I', str(self.script)], input=json.dumps(self.data),
                                env=env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.ansi = result.stdout
        return re.sub(r'\x1b\[[0-9;]*m', '', result.stdout), result.stderr

    def test_wide_and_narrow_windows_group_identity_and_usage(self):
        now = int(time.time())
        self.data['context_window']['context_window_size'] = 1000000
        self.settings.write_text(json.dumps({'env': {WINDOW: '272000'}}))
        self.data.update({
            'prompt_cache': {'warm': True, 'hit_ratio': 0.94, 'expires_at': now + 65},
            'rate_limits': {'five_hour': {'used_percentage': 24, 'resets_at': now + 13200},
                            'seven_day': {'used_percentage': 81, 'resets_at': now + 136800}},
            'workspace': {'current_dir': '/mnt/hash'},
            'worktree': {'branch': 'main'},
            'cost': {'total_cost_usd': 0.25},
        })
        for columns in (112, 80, 56, 42):
            with self.subTest(columns=columns):
                display, errors = self.run_status(str(columns), MAC_PROJECT_DIR='/dev/示例项目',
                                                  MAC_PROJECT_MOUNT='/mnt/hash')
                self.assertEqual(errors, '')
                header, *usage = display.splitlines()
                self.assertTrue(header.startswith('✻ 示例模型'))
                for hidden in ('hash', '示例项目', '$', '估算', '⎇', 'main', '万'):
                    self.assertNotIn(hidden, display)
                for label in ('high', '缓存', '命中', '94%'):
                    self.assertIn(label, header)
                self.assertTrue(usage[0].lstrip().startswith('上下文'))
                for old in ('CTX', '5h', '推理', '词元/秒', '3h40m', '1d14h'):
                    self.assertNotIn(old, display)
                for label in ('67%', '5小时', '24%', '3时40分' if columns >= 68 else '3:40', '7天', '81%', '1天14时'):
                    self.assertIn(label, '\n'.join(usage))
                self.assertNotIn('▮', header)
                if columns >= 56:
                    self.assertEqual(len(usage), 1)
                    self.assertIn('— t/s', header)
                if columns >= 80:
                    self.assertIn('183k/272k', usage[0])
                    self.assertRegex(header, r'缓存剩余 \d+分\d{2}秒')
                if columns >= 100:
                    self.assertIn('速度', header)
                    self.assertEqual(display.count('↻'), 2)
                for line in display.splitlines():
                    cells = sum(2 if unicodedata.east_asian_width(char) in ('W', 'F') else 1 for char in line)
                    self.assertLessEqual(cells, columns - 4, line)

    def test_cache_expiry_and_performance_fit_in_56_columns(self):
        self.data['model']['display_name'] = 'Opus 5.5'
        self.data['effort']['level'] = 'xhigh'
        now = 10000
        for cache, expected in [
            ({'warm': True, 'expires_at': now + 2144}, '35分'),
            ({'warm': True, 'expires_at': now + 45}, '45秒'),
            ({'warm': True, 'expires_at': now}, '过期'),
            ({'warm': False}, '冷'),
            ({'warm': True}, '—'),
            ({}, '—'),
        ]:
            with self.subTest(cache=cache):
                self.data['prompt_cache'] = dict(cache, hit_ratio=0.98)
                line = status.header(self.data, now, {'tps': 86}, False, 52)
                display = status.ANSI.sub('', line)
                for label in ('Opus 5.5', 'xhigh  缓存', expected, '命中 98%', '86 t/s'):
                    self.assertIn(label, display)
                self.assertLessEqual(status.width(line), 52)

    def test_missing_or_invalid_settings_leave_the_model_window_visible(self):
        for settings in (None, '{"env":{"' + WINDOW + '":""}}', '{'):
            with self.subTest(settings=settings):
                if settings is not None:
                    self.settings.write_text(settings)
                display, _ = self.run_status('unknown')
                self.assertIn('183k/200k', display)
                self.assertIn('7天', display)

    def test_truecolor_bars_and_cache_have_independent_thresholds(self):
        for pct, rgb in [(74.9, '119;213;195'), (75, '242;195;125'),
                         (89.9, '242;195;125'), (90, '255;149;121')]:
            self.assertIn(f'\033[38;2;{rgb}m▮', status.bar(pct, 8))
        self.assertEqual(status.bar(0, 5), '\033[38;2;66;78;97m▮▮▮▮▮\033[0m')
        self.assertIn('▮▮▮\033[0m', status.bar(99, 4))
        self.assertIn('▮▮▮▮\033[0m', status.bar(100, 4))
        self.assertEqual(status.width(status.bar(120, 8)), 8)
        for seconds, rgb in [(301, '119;213;195'), (300, '242;195;125'), (0, '255;149;121')]:
            cache = {'warm': True, 'expires_at': 1000 + seconds}
            self.assertIn(f'\033[38;2;{rgb}m●', status.cache_status(cache, 1000, False))
        self.data['prompt_cache'] = {'hit_ratio': 0.98}
        self.run_status()
        self.assertIn('\033[38;2;224;230;238m 98%', self.ansi)
        self.assertIn('\033[1;38;2;242;246;251m示例模型', self.ansi)
        self.assertRegex(self.ansi, r'\x1b\[1;38;2;255;149;121m +92%')

    def test_expired_quota_and_empty_context_are_not_reported_as_zero(self):
        self.data['context_window']['current_usage'] = None
        self.data['rate_limits'] = {'five_hour': {'used_percentage': 99, 'resets_at': 10}}
        display, _ = self.run_status('112')
        self.assertRegex(display, r'上下文 +▮{12} +— +—/200k')
        self.assertRegex(display, r'5小时 +▮{7} +— ↻ +—')
        self.assertNotIn('0%', display)
        self.assertNotIn('99%', display)
        self.assertNotIn('⎇', display)

    def test_original_effort_level_follows_model_name(self):
        for level in ('low', 'medium', 'high', 'xhigh', 'max', 'auto', 'new-level'):
            data = {'model': {'display_name': 'Opus 5.5'}, 'effort': {'level': level}}
            line = status.header(data, 0, None, False, 92)
            plain = status.ANSI.sub('', line)
            self.assertIn('Opus 5.5 ' + level + '  ○ 缓存', plain)

    def test_chinese_time_and_k_token_units(self):
        self.assertEqual(status.countdown(59, 0), '1分')
        self.assertEqual(status.countdown(13200, 0), '3时40分')
        self.assertEqual(status.countdown(13200, 0, compact=True), '3:40')
        self.assertEqual(status.countdown(136800, 0, compact=True), '1天14时')
        self.assertEqual(status.tokens(999), '999')
        self.assertEqual(status.tokens(1000), '1k')
        self.assertEqual(status.tokens(108000), '108k')
        self.assertEqual(status.tokens(272000), '272k')
        self.assertEqual(status.tokens(1000000), '1000k')

    def test_bar_size_stays_constant_as_usage_arrives(self):
        for columns, sizes in [(56, [5, 3, 3]), (68, [6, 4, 4]), (80, [6, 4, 4]), (96, [12, 7, 7])]:
            for pct, detail, timer in ((None, '—/—', None), (100, '272k/272k', 86340)):
                compact = columns < 68
                quotas = [('5小时', pct, status.countdown(17940, 0, compact)),
                          ('7天', pct, status.countdown(timer, 0, compact))]
                row = status.progress_rows(('上下文', pct, detail), quotas, columns - 4)
                self.assertNotIn('\n', row)
                bars = re.findall('▮+', status.ANSI.sub('', row))
                self.assertEqual(list(map(len, bars)), sizes)
                self.assertEqual(status.width(row), columns - 4)
                if columns >= 80:
                    self.assertIn(detail, row)

    def test_no_directory_or_branch_and_fixed_gap_before_cache(self):
        self.data.update(model={'display_name': 'Opus 5.5'}, effort={'level': 'xhigh'},
                         cwd='/repo/示例目录', workspace={'project_dir': '/mnt/vps-temp'},
                         worktree={'branch': 'feature/' + 'long' * 40},
                         prompt_cache={'warm': True, 'expires_at': 3600, 'hit_ratio': 0.56})
        self.data['context_window']['context_window_size'] = 1000000
        self.data['context_window']['current_usage']['cache_read_input_tokens'] = 105000
        for columns in (56, 80, 96, 108, 160):
            with self.subTest(columns=columns):
                line = status.header(self.data, 0, {'tps': 98}, False, columns - 4)
                plain = status.ANSI.sub('', line)
                self.assertRegex(plain, r'^✻ Opus 5.5 xhigh  (?:● )?缓存')
                self.assertTrue(plain.endswith('98 t/s'))
                self.assertLessEqual(status.width(line), columns - 4)
                self.assertNotIn('    ', plain)
        display, _ = self.run_status('108', **{WINDOW: '272000'})
        self.assertIn('40% 108k/272k', display)
        for hidden in ('示例目录', 'vps-temp', 'feature/', '⎇', '万'):
            self.assertNotIn(hidden, display)

    def test_effective_compact_window_takes_priority_over_settings(self):
        self.data['context_window']['context_window_size'] = 1000000
        self.settings.write_text(json.dumps({'env': {WINDOW: '272000'}}))
        display, errors = self.run_status(**{WINDOW: '300000'})
        self.assertEqual(errors, '')
        self.assertIn('183k/300k', display)

    def test_window_suffixes_minimum_and_model_cap(self):
        self.data['version'] = '2.1.304'
        self.data['context_window']['context_window_size'] = 1000000
        for value, expected in [('272k', '272k'), ('1M', '1000k'), ('50000', '100k'), ('200', '100k')]:
            with self.subTest(value=value):
                display, errors = self.run_status(**{WINDOW: value})
                self.assertEqual(errors, '')
                self.assertIn('183k/' + expected, display)
        self.data['context_window']['context_window_size'] = 200000
        self.assertIn('183k/200k', self.run_status(**{WINDOW: '272000'})[0])
        self.data['version'] = '2.1.303'
        display, errors = self.run_status(**{WINDOW: '150k'})
        self.assertIn('2.1.304', errors)
        self.assertIn('183k/200k', display)
        for invalid in ('-3', 'NaN', '272KB', '1e309'):
            display, errors = self.run_status(**{WINDOW: invalid})
            self.assertIn('invalid', errors)
            self.assertIn('183k/200k', display)

    def test_output_speed_uses_the_last_response_block_and_reuses_its_cache(self):
        transcript = self.home / 'example.jsonl'
        request = {'type': 'api-request', 'id': 'req-example', 'timestamp': '2026-01-01T00:00:00.000Z'}
        response = {'type': 'assistant', 'requestRef': 'req-example',
                    'timestamp': '2026-01-01T00:00:06.000Z', 'message': {'usage': {'output_tokens': 4}}}
        last_block = dict(response, timestamp='2026-01-01T00:00:10.000Z', gitBranch='main')
        child = dict(last_block, isSidechain=True, gitBranch='other')
        transcript.write_text(''.join(json.dumps(record) + '\n' for record in (request, response, last_block, child)))
        self.data['transcript_path'] = str(transcript)
        display, errors = self.run_status()
        self.assertEqual(errors, '')
        self.assertIn('0.4 t/s', display)
        self.assertNotIn('main', display)
        (cache,) = (self.home / 'cache/statusline-zh').glob('*.json')
        self.assertEqual(stat.S_IMODE(cache.stat().st_mode), 0o600)
        modified = cache.stat().st_mtime_ns
        display, _ = self.run_status()
        self.assertIn('0.4 t/s', display)
        self.assertNotIn('main', display)
        self.assertEqual(cache.stat().st_mtime_ns, modified)

        with transcript.open('a') as stream:
            stream.write(json.dumps(dict(type='user', gitBranch='feature/new')) + '\n')
        display, _ = self.run_status()
        self.assertNotIn('feature/new', display)
        self.assertNotIn('branch', json.loads(cache.read_text()))
        self.assertIn('0.4 t/s', display)
        with transcript.open('a') as stream:
            stream.write('[]\n')
        display, errors = self.run_status()
        self.assertIn('日志异常', display)
        self.assertIn('示例模型', display)
        self.assertIn('7天', display)
        self.assertIn('transcript record is not a JSON object', errors)


if __name__ == '__main__':
    unittest.main()
