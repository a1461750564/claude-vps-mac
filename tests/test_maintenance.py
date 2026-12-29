import base64
import contextlib
import errno
import fcntl
import io
import json
import os
from pathlib import Path
import pwd
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from helpers import ROOT, load, require_private_fixture

cvm = load('scripts/cvm', 'maintenance_cvm')
files = load('scripts/cvm_files.py', 'files')
server = load('scripts/setup_vps.py', 'detach')
checks = load('scripts/cvm_checks.py', 'checks')
ENV = dict(TZ='Asia/Tokyo', LANG='ja_JP.UTF-8', LC_ALL='ja_JP.UTF-8', LANGUAGE='ja_JP:ja')


class Temporary(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / 'state'
        self.entry = self.root / 'bin/claude'
        self.link = self.entry.with_name('claude-ssh')
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def payload(self, version='old', action='install', dry=False, adopt=False):
        return dict(state=str(self.state), action=action, commit=version, dry_run=dry, adopt=adopt,
                    files=[dict(path=str(self.entry), owner=None, mode=0o755,
                                data=base64.b64encode(version.encode()).decode()),
                           dict(path=str(self.link), link='claude')])

    def apply(self, *args, **kwargs):
        return files.apply(self.payload(*args, **kwargs))


class Files(Temporary):
    def test_status_distinguishes_other_healthy_version_from_matching_repository(self):
        self.assertEqual(self.apply(), 0)
        self.assertTrue(files.status(self.payload())['matches_repository'])
        changed = self.payload('new')
        changed['commit'] = 'old'
        report = files.status(changed)
        self.assertFalse(report['matches_repository'])
        self.assertEqual(report['repository_changes'], [str(self.entry)])
        self.assertEqual(set(report['files'].values()), {'正常'})
        self.assertFalse(cvm.show_host('Mac', report))
        self.assertIn(str(self.entry), self.output.getvalue())
        # A new label on the same files (e.g. a README-only change) is fine.
        self.assertTrue(cvm.show_host('Mac', files.status(dict(self.payload(), commit='docs'))))

    def test_status_and_preview_reject_bad_history_without_losing_other_versions(self):
        self.apply()
        self.apply('middle', 'upgrade')
        self.apply('new', 'upgrade')
        latest = self.payload('new')
        obj = self.state / 'objects' / files.digest(b'old')
        before = files.snapshot(latest)
        for case in ('missing', 'wrong bytes', 'link to identical bytes'):
            with self.subTest(case=case):
                obj.unlink(missing_ok=True)
                if case == 'wrong bytes':
                    obj.write_bytes(b'wrong')
                if case == 'link to identical bytes':
                    target = self.root / 'copy'
                    target.write_bytes(b'old')
                    obj.symlink_to(target)
                report = files.status(latest)
                self.assertEqual(report['versions'], ['middle'])
                self.assertIn('old', report['unavailable_versions'])
                self.assertTrue(cvm.show_host('VPS', report))
                self.assertEqual(self.apply('old', 'rollback', dry=True), 3)
                self.assertEqual(self.apply('middle', 'rollback', dry=True), 0)
                self.assertEqual(files.snapshot(latest), before)

    def test_status_checks_shared_archive_once_and_rechecks_next_time(self):
        self.apply()
        self.assertEqual(files.apply(dict(self.payload(), action='upgrade', commit='alias')), 0)
        self.apply('new', 'upgrade')
        with mock.patch.object(files, 'digest', wraps=files.digest) as hashed:
            self.assertEqual(files.status(self.payload('new'))['versions'], ['alias', 'old'])
        self.assertEqual(hashed.call_args_list.count(mock.call(b'old')), 1)
        (self.state / 'objects' / files.digest(b'old')).write_bytes(b'changed')
        self.assertEqual(files.status(self.payload('new'))['versions'], [])

    def test_rollback_confirmation_binds_the_selected_archive_not_just_its_label(self):
        self.apply()
        self.apply('new', 'upgrade')
        request = self.payload('old', 'rollback')
        request['snapshot'] = files.snapshot(request)
        self.assertEqual(files.apply(dict(request, dry_run=True)), 0)
        old = next((self.state / 'versions').glob('*.json'))
        item = files.read(old)
        replacement = files.digest(b'unconfirmed')
        (self.state / 'objects' / replacement).write_bytes(b'unconfirmed')
        item['files'][str(self.entry)] = replacement
        old.unlink()
        files.save(old.with_name(files.digest(json.dumps(item, sort_keys=True).encode()) + '.json'), item)
        self.assertEqual(files.apply(request), 3)
        self.assertEqual(self.entry.read_text(), 'new')
        self.assertFalse((self.state / 'pending.json').exists())

    def test_common_versions_require_complete_installs_but_accept_partial_upgrade(self):
        self.apply()
        mac = files.status(self.payload('new'))
        self.apply('new', 'upgrade')
        vps = files.status(self.payload('new'))
        self.assertEqual(cvm.common_versions(mac, vps), ['old'])
        self.assertEqual(cvm.common_versions(mac, mac), [])
        self.assertEqual(cvm.common_versions(vps, vps), ['old'])
        self.assertIsNone(cvm.common_versions(mac, dict(vps, pending='upgrade new')))
        self.entry.write_bytes(b'local changes')
        self.assertIsNone(cvm.common_versions(files.status(self.payload('new')), vps))

    def test_upgrade_rollback_and_uninstall_preserve_adopted_native_symlink(self):
        self.entry.parent.mkdir()
        self.entry.symlink_to('../native')
        native = self.root / 'native'
        native.write_text('personal')
        self.assertEqual(self.apply(adopt=True), 0)
        self.assertEqual(self.apply('new', 'upgrade', dry=True), 0)
        self.assertFalse((self.state / 'versions').exists())
        self.assertEqual(self.apply('new', 'upgrade'), 0)
        self.assertEqual(self.entry.read_text(), 'new')
        self.assertEqual(files.status(self.payload())['versions'], ['old'])
        self.assertEqual(self.apply('other', 'rollback'), 3)
        self.assertEqual(self.apply('old', 'rollback'), 0)
        self.assertEqual(self.entry.read_text(), 'old')
        self.assertEqual(self.apply('new', 'rollback'), 0)
        self.assertEqual(self.entry.read_text(), 'new')
        self.assertEqual(self.apply(action='uninstall', dry=True), 0)
        self.assertEqual(self.entry.read_text(), 'new')
        self.assertEqual(self.apply(action='uninstall'), 0)
        self.assertEqual(os.readlink(self.entry), '../native')
        self.assertEqual(self.entry.read_text(), 'personal')
        self.assertFalse(os.path.lexists(self.link))
        self.assertIsNone(files.status(self.payload())['commit'])
        self.assertEqual(self.apply(action='uninstall'), 0)
        self.assertEqual(self.entry.read_text(), 'personal')

    def test_original_mode_and_identical_preexisting_file_survive_uninstall(self):
        self.entry.parent.mkdir()
        self.entry.write_text('old')
        self.entry.chmod(0o755)
        self.link.write_text('do not lose me')
        self.link.chmod(0o640)
        self.assertEqual(self.apply(adopt=True), 0)
        self.assertEqual(self.apply('new', 'upgrade'), 0)
        self.assertEqual(self.apply(action='uninstall'), 0)
        self.assertEqual(self.entry.read_text(), 'old')
        self.assertEqual(self.link.read_text(), 'do not lose me')
        self.assertEqual(self.link.stat().st_mode & 0o777, 0o640)

    def test_legacy_manifest_captures_installed_version_before_upgrade(self):
        self.entry.parent.mkdir()
        self.entry.write_text('old')
        self.entry.chmod(0o755)
        self.link.symlink_to('claude')
        files.save(self.state / 'manifest.json', {
            'commit': 'old', 'installed_at': '20261013T000000Z',
            'files': {str(self.entry): files.digest(b'old'), str(self.link): 'link:claude'},
        })
        self.assertEqual(self.apply('new', 'upgrade'), 0)
        self.assertEqual(self.apply('old', 'rollback'), 0)
        self.assertEqual(self.entry.read_text(), 'old')
        self.assertEqual(self.apply(action='uninstall', dry=True), 0)
        self.assertIn('旧清单', self.output.getvalue())

    def test_v030_upgrade_and_rollback_restore_the_unmanaged_status_line_path(self):
        for preexisting in ('absent', 'identical', 'personal'):
            with self.subTest(preexisting=preexisting):
                base = self.root / preexisting
                data = cvm.payload('vps', False, False)
                state = base / 'state'
                data.update(state=str(state), commit='new', action='upgrade')
                legacy = {}
                for entry in data['files']:
                    path = base / entry['path'].lstrip('/')
                    entry.update(path=str(path), owner=None)
                    path.parent.mkdir(exist_ok=True, parents=True)
                    if path.name == 'statusline-zh.py':
                        status = path
                        if preexisting == 'identical':
                            status.write_bytes(base64.b64decode(entry['data']))
                            status.chmod(0o700)
                        elif preexisting == 'personal':
                            status.write_text('personal')
                            status.chmod(0o640)
                        continue
                    path.write_text('old-' + path.name)
                    path.chmod(entry['mode'])
                    legacy[str(path)] = files.digest(path.read_bytes())
                initial = files.metadata(status)
                files.save(state / 'manifest.json', dict(commit='v0.3.0', installed_at='old', files=legacy))
                self.assertEqual(len(files.status(data)['files']), 7)
                if preexisting == 'personal':
                    self.assertEqual(files.apply(data), 3)
                    self.assertEqual(files.metadata(status), initial)
                    data.update(action='install', adopt=True)
                self.assertEqual(files.apply(dict(data, dry_run=True)), 0)
                self.assertFalse((state / 'versions').exists())
                self.assertEqual(files.apply(data), 0)
                self.assertIn('v0.3.0', files.status(data)['versions'])
                self.assertTrue(status.is_file())
                rollback = dict(data, action='rollback', commit='v0.3.0', adopt=False)
                if preexisting == 'personal':
                    original = next(p for p in (state / 'backups').rglob(status.name) if p.read_text() == 'personal')
                    original.write_text('changed')
                    self.assertNotIn('v0.3.0', files.status(data)['versions'])
                    self.assertEqual(files.apply(dict(rollback, dry_run=True)), 3)
                    original.write_text('personal')
                self.assertEqual(files.apply(dict(rollback, dry_run=True)), 0)
                self.assertEqual(files.apply(rollback), 0)
                self.assertEqual(files.metadata(status), initial)
                self.assertEqual(files.read(state / 'manifest.json')['files'], legacy)
                self.assertEqual(set(files.status(data)['files'].values()), {'正常'})
                self.assertEqual(files.apply(rollback), 0)
                if preexisting != 'personal':
                    self.assertEqual(files.apply(dict(rollback, commit='new')), 0)
                    self.assertEqual(files.apply(rollback), 0)
                self.assertEqual(files.apply(dict(rollback, action='uninstall')), 0)
                self.assertEqual(files.metadata(status), initial)

    def test_incomplete_manifest_never_allows_partial_removal_or_success(self):
        self.assertEqual(self.apply(), 0)
        path = self.state / 'manifest.json'
        initial = files.read(path)
        for broken in (None, {}, dict(initial, files={}), dict(initial, files={str(self.link): 'link:claude'}),
                       dict(initial, origins={}), dict(initial, installed_at=None), dict(initial, commit='')):
            with self.subTest(broken=broken):
                path.write_text(json.dumps(broken))
                before = path.read_bytes()
                with self.assertRaises(ValueError):
                    files.status(self.payload())
                for action in ('upgrade', 'rollback', 'uninstall'):
                    self.assertEqual(self.apply('new', action), 3)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.entry.read_text(), 'old')
                self.assertEqual(os.readlink(self.link), 'claude')
                self.assertFalse((self.state / 'pending.json').exists())

    def test_lost_origin_is_not_misread_as_a_pre_journal_install(self):
        self.entry.parent.mkdir()
        self.entry.write_text('native')
        self.assertEqual(self.apply(adopt=True), 0)
        path = self.state / 'manifest.json'
        manifest = files.read(path)
        for origins in (None, dict.fromkeys(manifest['files'])):
            changed = dict(manifest)
            if origins is None:
                del changed['origins']
            else:
                changed['origins'] = origins
            files.save(path, changed)
            self.assertEqual(self.apply(action='uninstall'), 3)
            self.assertIn('完成记录不符', self.output.getvalue())
            self.assertEqual(self.entry.read_text(), 'old')
            self.assertTrue(self.link.is_symlink())
        files.save(path, manifest)
        self.assertEqual(self.apply(action='uninstall'), 0)
        self.assertEqual(self.entry.read_text(), 'native')

    def test_dry_run_and_unknown_install_do_not_create_state_or_delete(self):
        self.assertEqual(self.apply(dry=True), 0)
        self.assertEqual(self.apply('old', 'upgrade'), 3)
        self.assertEqual(self.apply('old', 'uninstall'), 3)
        self.assertFalse(self.state.exists())

    def test_drift_is_not_adopted_by_maintenance(self):
        self.apply()
        self.apply('new', 'upgrade')
        self.link.unlink()
        self.link.symlink_to('personal')
        for action in ('upgrade', 'rollback', 'uninstall'):
            with self.subTest(action=action):
                self.assertEqual(self.apply('old', action), 3)
                self.assertEqual(self.entry.read_text(), 'new')
                self.assertEqual(os.readlink(self.link), 'personal')
                self.assertFalse((self.state / 'pending.json').exists())

    def test_version_collision_does_not_overwrite_history(self):
        self.apply()
        changed = self.payload('old', 'upgrade')
        changed['files'][0]['data'] = base64.b64encode(b'other').decode()
        self.assertEqual(files.apply(changed), 3)
        self.assertEqual(self.entry.read_text(), 'old')
        changed['action'] = 'install'
        self.assertEqual(files.apply(changed), 0)
        self.assertEqual(self.apply('new', 'upgrade'), 0)
        self.assertEqual(len(files.versions(self.state)), 2)
        self.assertNotIn('old', files.status(self.payload())['versions'])
        self.assertIn('old', files.status(self.payload())['unavailable_versions'])
        self.assertEqual(self.apply('old', 'rollback'), 3)
        self.assertEqual(self.entry.read_text(), 'new')

    def test_corrupt_object_and_native_backup_block_before_write(self):
        self.entry.parent.mkdir()
        self.entry.write_text('native')
        self.apply(adopt=True)
        self.apply('new', 'upgrade')
        (self.state / 'objects' / files.digest(b'old')).write_text('corrupt')
        self.assertEqual(self.apply('old', 'rollback'), 3)
        backup = next(p for p in (self.state / 'backups').rglob('claude') if p.read_text() == 'native')
        backup.write_text('changed')
        self.assertEqual(self.apply(action='uninstall'), 3)
        self.assertEqual(self.entry.read_text(), 'new')
        self.assertTrue(self.link.is_symlink())

    def test_interruption_after_replace_is_reconciled_before_resuming(self):
        real_replace = files.replace

        def interrupted(path, *args):
            real_replace(path, *args)
            if path == self.entry:
                raise OSError('interrupted')

        with mock.patch.object(files, 'replace', side_effect=interrupted):
            self.assertEqual(self.apply(), 3)
        report = files.status(self.payload())
        self.assertEqual(report['pending'], 'install old')
        self.assertEqual(report['files'], {str(self.entry): '已完成', str(self.link): '待处理'})
        self.assertEqual(self.apply('other'), 3)
        changed = self.payload()
        changed['files'][0]['data'] = base64.b64encode(b'different').decode()
        self.assertEqual(files.apply(changed), 3)
        changed = self.payload()
        changed['files'][0]['mode'] = 0o700
        self.assertEqual(files.apply(changed), 3)
        self.assertFalse(self.link.is_symlink())
        self.assertEqual(files.status(self.payload()), report)
        self.assertEqual(self.apply(), 0)
        self.assertFalse((self.state / 'pending.json').exists())
        self.assertEqual(self.apply('new', 'upgrade'), 0)
        self.assertEqual(self.entry.read_text(), 'new')

    def test_interruption_never_overwrites_later_edits(self):
        self.apply()
        with mock.patch.object(files, 'backup', side_effect=OSError('full')):
            self.assertEqual(self.apply('new', 'upgrade'), 3)
        self.entry.write_text('manual')
        self.assertEqual(self.apply('new', 'upgrade'), 3)
        self.assertEqual(files.status(self.payload())['files'][str(self.entry)], '冲突')
        self.assertEqual(self.entry.read_text(), 'manual')

    def test_matching_target_after_interrupted_adoption_still_requires_native_backup(self):
        self.entry.parent.mkdir()
        self.entry.write_text('native')
        self.entry.chmod(0o755)
        with mock.patch.object(files, 'backup', side_effect=OSError('full')):
            self.assertEqual(self.apply(adopt=True), 3)
        self.entry.write_text('old')
        self.assertIn('备份缺失', files.status(self.payload())['files'][str(self.entry)])
        self.assertEqual(self.apply(dry=True, adopt=True), 3)
        self.assertEqual(self.apply(adopt=True), 3)
        self.assertFalse((self.state / 'manifest.json').exists())
        self.assertFalse(self.link.is_symlink())
        self.entry.write_text('native')
        self.assertEqual(self.apply(adopt=True), 0)
        self.assertEqual(self.apply(action='uninstall'), 0)
        self.assertEqual(self.entry.read_text(), 'native')

    def test_interrupted_upgrade_resumes_after_verified_replacement(self):
        self.assertEqual(self.apply(), 0)
        real_replace = files.replace

        def interrupted(path, *args):
            real_replace(path, *args)
            if path == self.entry:
                raise OSError('interrupted')

        with mock.patch.object(files, 'replace', side_effect=interrupted):
            self.assertEqual(self.apply('new', 'upgrade'), 3)
        self.assertEqual(files.status(self.payload())['files'][str(self.entry)], '已完成')
        self.assertEqual(self.apply('new', 'upgrade'), 0)
        self.assertEqual(self.apply('old', 'rollback'), 0)
        self.assertEqual(self.entry.read_text(), 'old')

    def test_interrupted_rollback_needs_the_original_target_even_after_file_replacement(self):
        self.apply()
        self.apply('new', 'upgrade')
        real_replace = files.replace

        def interrupted(path, *args):
            real_replace(path, *args)
            if path == self.entry:
                raise OSError('interrupted')

        with mock.patch.object(files, 'replace', side_effect=interrupted):
            self.assertEqual(self.apply('old', 'rollback'), 3)
        self.assertEqual(self.entry.read_bytes(), b'old')
        obj = self.state / 'objects' / files.digest(b'old')
        obj.write_bytes(b'changed')
        self.assertEqual(self.apply('old', 'rollback'), 3)
        self.assertEqual(files.status(self.payload())['pending'], 'rollback old')
        obj.write_bytes(b'old')
        self.assertEqual(self.apply('old', 'rollback'), 0)
        self.assertIsNone(files.status(self.payload())['pending'])

    def test_ssh_status_payload_is_read_only(self):
        self.apply()
        self.apply('new', 'upgrade')
        (self.state / 'objects' / files.digest(b'old')).unlink()
        before = files.snapshot(self.payload())
        command = shlex.split(cvm.remote_command('status'))
        result = subprocess.run([sys.executable, *command[1:]], input=json.dumps(self.payload()),
                                capture_output=True, text=True, check=True, timeout=10)
        self.assertEqual(json.loads(result.stdout), files.status(self.payload()))
        self.assertIn('old', json.loads(result.stdout)['unavailable_versions'])
        self.assertEqual(before, files.snapshot(self.payload()))

    def test_new_manual_edit_invalidates_confirmed_plan(self):
        self.apply()
        data = self.payload('new', 'upgrade')
        data['snapshot'] = files.snapshot(data)
        self.entry.write_text('locally changed')
        self.assertEqual(files.apply(data), 3)
        self.assertIn('预览后', self.output.getvalue())
        self.assertEqual(self.entry.read_text(), 'locally changed')

    def test_root_snapshot_refuses_redirected_parent_before_reading_target(self):
        target = self.root / 'other'
        target.mkdir()
        self.entry.parent.symlink_to(target)
        with mock.patch.object(files.os, 'geteuid', return_value=0), mock.patch.object(files, 'metadata') as read:
            with self.assertRaisesRegex(ValueError, '父目录含链接'):
                files.snapshot(self.payload())
            read.assert_not_called()

    def test_setup_install_rechecks_record_even_after_confirmation(self):
        self.assertEqual(self.apply(), 0)
        data = self.payload('new')
        before = files.snapshot(data)
        manifest = self.state / 'manifest.json'
        changed = json.loads(manifest.read_text())
        changed['installed_at'] = 'updated-after-preview'
        manifest.write_text(json.dumps(changed))
        with mock.patch.object(cvm, 'payload', return_value=data), mock.patch.object(cvm, 'require_clean'), \
                mock.patch.object(cvm, 'check_access'):
            self.assertEqual(cvm.install('mac', False, False, config=('alias', 'addr', 'key'), snapshot=before), 3)
        self.assertIn('预览后文件或安装记录已变化', self.output.getvalue())
        self.assertEqual(self.entry.read_text(), 'old')
        self.assertEqual(json.loads(manifest.read_text()), changed)


class MaintenanceGuard(Temporary):
    def setUp(self):
        super().setUp()
        self.control = self.root / 'legacy home'
        self.control.mkdir()
        link = self.root / 'control'
        link.symlink_to(self.control)
        self.proc = self.root / 'proc'
        self.table = self.proc / 'self/mountinfo'
        self.table.parent.mkdir(parents=True)
        self.table.write_text('1 1 0:1 / / rw - ext4 root rw\n')
        for patch in (mock.patch.multiple(files, CONTROL=link, PROC=self.proc),
                      mock.patch.object(files.pwd, 'getpwnam', return_value=pwd.getpwuid(os.geteuid()))):
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(self.apply(), 0)
        self.assertEqual(self.apply('new', 'upgrade'), 0)
        self.before = files.snapshot(self.payload())

    def rollback(self, dry):
        return files.apply(self.payload('old', 'rollback', dry), remote=True)

    def blocked(self):
        for dry in (True, False):
            for action in ('rollback', 'install', 'upgrade', 'uninstall'):
                request = self.payload('old' if action == 'rollback' else 'next', action, dry)
                self.assertEqual(files.apply(request, remote=True), 3, action)
                self.assertEqual(files.snapshot(self.payload()), self.before)
                self.assertFalse((self.state / 'pending.json').exists())

    def test_numbered_registration_added_after_preview_blocks_legacy_rollback(self):
        with mock.patch.object(files, 'NUMBERED_COMPONENTS', (str(self.entry),)):
            self.assertEqual(self.rollback(True), 0)
            reg = self.control / 'mac-connection.json'
            reg.write_text('{"primary":{}, "secondary":{}, "mac-3":{}}')
            self.assertEqual(self.rollback(False), 3)
            self.assertEqual(self.rollback(True), 3)
            self.assertIn('不支持第三台', files.status(self.payload())['unavailable_versions']['old'])
            self.assertEqual(files.snapshot(self.payload()), self.before)
            self.assertEqual(self.apply('# cvm: numbered-mac-registration-v1', 'upgrade'), 0)
            self.assertEqual(self.apply('latest', 'upgrade'), 0)
            report = files.status(self.payload('latest'))
            self.assertEqual(report['versions'], ['# cvm: numbered-mac-registration-v1'])
            reg.write_text('{"slots":{"2":{}}}')
            self.assertEqual(self.rollback(True), 3)
            report = files.status(self.payload('latest'))
            self.assertIn('移除设备', report['unavailable_versions']['# cvm: numbered-mac-registration-v1'])
            reg.unlink()
            reg.symlink_to(self.entry)
            self.assertEqual(self.rollback(True), 3)
            reg.unlink()
            reg.write_text('{"primary":{}, "secondary":{}}')
            self.assertEqual(self.rollback(True), 0)

    def test_only_initial_setup_can_run_without_a_control_directory(self):
        request = dict(self.payload('next', dry=True), initial_registration=True)
        with mock.patch.object(files, 'CONTROL', self.root / 'absent'):
            self.blocked()
            self.assertEqual(files.apply(request, remote=True), 0)
            self.assertFalse(files.CONTROL.exists())
            files.CONTROL.symlink_to('nowhere')
            self.assertEqual(files.apply(request, remote=True), 3)
        self.table.write_text('')
        self.assertEqual(files.apply(request, remote=True), 3)

    def test_upgrade_or_reinstall_rechecks_sessions_after_successful_preview(self):
        for action in ('upgrade', 'install', 'uninstall'):
            with self.subTest(action=action):
                request = self.payload('next', action, dry=True)
                self.assertEqual(files.apply(request, remote=True), 0)
                process = self.proc / '42'
                process.mkdir(exist_ok=True)
                record = self.control / 'devices' / ('m13-' + 'c' * 64) / 'session-pids' / ('42-' + 'd' * 32)
                record.parent.mkdir(parents=True, exist_ok=True)
                record.touch()
                (process / 'environ').write_bytes(b'CVM_SESSION_ID=' + record.name.encode() + b'\0')
                self.assertEqual(files.apply(dict(request, dry_run=False), remote=True), 3)
                self.assertEqual(files.snapshot(self.payload()), self.before)
                self.assertFalse((self.state / 'pending.json').exists())
                record.unlink()
                self.assertEqual(files.apply(request, remote=True), 0)

    def test_recheck_after_preview_and_ignore_unrelated_mounts(self):
        def mount(path):
            point = str(self.control / path).replace(' ', r'\040')
            self.table.write_text(f'1 2 3:4 / {point} rw - fuse.sshfs test rw\n')

        mount('projects-old/x')
        self.assertEqual(self.rollback(True), 0)
        for path in ('projects/one', 'devices/b-other/projects/two'):
            mount(path)
            self.blocked()
        self.assertIn('仍有项目挂载', self.output.getvalue())
        mount('unrelated')
        self.assertEqual(self.rollback(False), 0)
        self.assertEqual(self.entry.read_text(), 'old')

    def test_live_private_sessions_block_both_peers_but_not_reused_pids(self):
        process = self.proc / '42'
        process.mkdir()
        env = process / 'environ'
        for base in (self.control, self.control / 'devices' / ('b-' + 'a' * 64)):
            record = base / 'session-pids' / ('42-' + 'b' * 32)
            record.parent.mkdir(parents=True)
            record.touch()
            env.write_bytes(b'CVM_SESSION_ID=' + record.name.encode() + b'\0')
            self.blocked()
            self.assertIn('活跃项目会话', self.output.getvalue())
            env.write_bytes(b'CVM_SESSION_ID=42-other\0')
            self.assertEqual(self.rollback(True), 0)
            self.assertTrue(record.exists())
            env.unlink()
            self.blocked()
            self.assertIn('无法核实已登记', self.output.getvalue())
            record.unlink()

    def test_unverified_mounts_or_sessions_stop_before_writes(self):
        original = self.table.read_bytes()
        for table in (b'', b'bad data\n', original + b'1 2 3 / relative rw - foo bar rw\n'):
            self.table.write_bytes(table)
            self.blocked()
        self.table.unlink()
        self.blocked()
        self.table.write_bytes(original)
        (self.control / 'session-pids').symlink_to(self.root)
        self.blocked()

    def test_startup_and_restore_hold_conflicting_locks(self):
        fd = os.open(self.control, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_SH)
        self.blocked()
        self.assertIn('正在启动', self.output.getvalue())
        fcntl.flock(fd, fcntl.LOCK_UN)
        real_plan = files.apply_plan

        def verify_lock(*args):
            with self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return real_plan(*args)

        with mock.patch.object(files, 'apply_plan', side_effect=verify_lock):
            for action in ('install', 'upgrade'):
                for dry in (True, False):
                    self.assertEqual(files.apply(self.payload('new', action, dry), remote=True), 0)
            self.assertEqual(self.rollback(True), 0)
            self.assertEqual(self.rollback(False), 0)
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)

    def test_deep_rejects_missing_guard(self):
        with mock.patch.object(cvm, 'file_manager', return_value={'maintenance_guard': lambda *_: contextlib.nullcontext()}):
            with self.assertRaisesRegex(ValueError, '未拦截'):
                cvm.check_maintenance_guard(self.root / 'legacy home')

    def test_deep_rejects_mount_only_guard(self):
        with mock.patch.object(files, 'check_sessions'), mock.patch.object(cvm, 'file_manager', return_value=vars(files)):
            with self.assertRaisesRegex(ValueError, '其他 Mac'):
                cvm.check_maintenance_guard(self.control)

    def test_deep_probe_and_rollback_never_overlap(self):
        (self.root / 'claude-vps-mac').symlink_to(self.control)
        with mock.patch.object(checks, 'HOME', self.root), \
                mock.patch.object(checks, 'deep_locked', side_effect=lambda *_: self.blocked()) as probe:
            checks.deep({})
            with files.maintenance_guard(self.control, self.proc, os.geteuid()):
                with self.assertRaisesRegex(ValueError, '维护'):
                    checks.deep({})
            probe.assert_called_once()


class Detach(Temporary):
    def setUp(self):
        super().setUp()
        self.settings = self.root / 'settings.json'
        self.mountinfo = self.root / 'mountinfo'
        self.mountinfo.write_text('1 1 0:1 / / rw - ext4 root rw\n')
        self.request = dict(dry_run=True,
                            post=cvm.load_json(ROOT / 'examples/claude-settings.json')['hooks']['PostToolUse'][0],
                            group=cvm.load_json(ROOT / 'examples/claude-settings.json')['hooks']['PreToolUse'][0],
                            status=cvm.load_json(ROOT / 'examples/claude-statusline.json')['statusLine'])
        self.user = {'permissions': {'defaultMode': 'default'}, 'env': {'LANG': 'ja_JP.UTF-8'},
                     'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [{'command': 'other'}]}]}}
        self.combined = json.loads(json.dumps(self.user))
        self.combined['hooks']['PreToolUse'][0]['hooks'] += self.request['group']['hooks']
        self.combined['statusLine'] = dict(self.request['status'])
        self.settings.write_text(json.dumps(self.combined))
        patch = mock.patch.multiple(server, HOME=self.root, SETTINGS=self.settings, MOUNTINFO=self.mountinfo)
        patch.start()
        self.addCleanup(patch.stop)

    def test_detach_requires_guarded_uninstall_outside_preview(self):
        with mock.patch.object(server, 'as_claude'):
            request = dict(self.request, action='detach', address='test')
            preview = server.remote(dict(request))
            with self.assertRaisesRegex(ValueError, '维护锁'):
                server.remote(dict(request, dry_run=False, digest=preview['digest']))
            self.assertEqual(files.read(self.settings), self.combined)

    def test_remove_exact_hook_and_status_only(self):
        result = server.detach(self.request)
        self.assertEqual(result['remove'], ['Bash Hook', 'statusLine'])
        self.assertEqual(files.read(self.settings), self.combined)
        self.request.update(dry_run=False, digest=result['digest'])
        saved = server.detach(self.request)
        self.assertEqual(files.read(self.settings), self.user)
        self.assertEqual(files.read(Path(saved['backup'])), self.combined)

    def test_detach_removes_only_our_result_hook(self):
        post = self.request['post']
        personal = {'type': 'command', 'command': 'personal'}
        self.combined['hooks']['PostToolUse'] = [dict(post, hooks=[personal] + post['hooks'])]
        self.settings.write_text(json.dumps(self.combined))
        plan = server.detach(self.request)
        self.assertIn('Bash 返回脱敏 Hook', plan['remove'])
        server.detach(dict(self.request, dry_run=False, digest=plan['digest']))
        self.user['hooks']['PostToolUse'] = [dict(post, hooks=[personal])]
        self.assertEqual(files.read(self.settings), self.user)

    def test_detach_recognizes_previous_shell_registrations(self):
        settings = json.loads(json.dumps(self.combined))
        settings['hooks']['PostToolUse'] = [json.loads(json.dumps(self.request['post']))]
        for stage, flags in [('PreToolUse', ''), ('PostToolUse', '-I -S ')]:
            entry = settings['hooks'][stage][0]['hooks'][-1]
            entry['command'] += ' ' + flags + entry.pop('args')[-1]
        self.settings.write_text(json.dumps(settings))
        plan = server.detach(self.request)
        server.detach(dict(self.request, dry_run=False, digest=plan['digest']))
        self.assertEqual(files.read(self.settings), self.user)

    def test_two_host_upgrade_interruption_retry_rollback_and_uninstall(self):
        real_payload = cvm.payload
        version = 'old'
        control = self.root / 'control'
        control.mkdir()
        table = self.root / 'proc/self/mountinfo'
        table.parent.mkdir(parents=True)
        idle = '1 1 0:1 / / rw - ext4 root rw\n'
        table.write_text(idle)

        def sandbox(target, dry_run, adopt):
            data = real_payload(target, dry_run, adopt)
            root = self.root / target
            data.update(state=str(root / 'state'), commit=version)
            for item in data['files']:
                dest = Path(item['path'])
                item['path'] = str(root / (dest.name if target == 'mac' else dest.relative_to('/')))
                item['owner'] = None
                if version == 'old' and 'data' in item:
                    item['data'] = base64.b64encode(b'old').decode()
            return data

        def remote(config, action, data, capture):
            if action == 'setup':
                self.assertEqual(data['action'], 'detach')
                return subprocess.CompletedProcess([], 0, json.dumps(server.detach(data)), '')
            self.assertIn(action, ('snapshot', 'apply', 'uninstall'))
            command = shlex.split(cvm.remote_command(action))
            if action == 'uninstall':
                # Run the actual detach child under the parent lock in the test home.
                prelude, rest = command[3].split('\n', 1)
                import ast
                program = ast.literal_eval(prelude.split(' = ', 1)[1])
                fixture = '''
HOME = Path.cwd()
SETTINGS = HOME / 'settings.json'
MOUNTINFO = HOME / 'mountinfo'
as_claude = lambda _: None
fd = os.open('control', os.O_RDONLY)
try:
    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
except BlockingIOError:
    pass
else:
    raise AssertionError('unlocked')
os.close(fd)
'''
                program = program.replace("if __name__ == '__main__':", fixture + "\nif __name__ == '__main__':")
                command[3] = 'DETACH_PROGRAM = %r\n' % program + rest
            if action in ('apply', 'uninstall'):
                # Only substitute the VPS filesystem and account in the remote program.
                command[3] = (command[3].replace("Path('/home/claude/claude-vps-mac')", "Path('control')")
                              .replace("Path('/proc')", "Path('proc')")
                              .replace("pwd.getpwnam('claude').pw_uid", 'os.geteuid()'))
            return subprocess.run([sys.executable, *command[1:]], input=json.dumps(data), capture_output=True,
                                  text=True, cwd=self.root, timeout=10)

        def versions():
            return [files.status(sandbox(host, True, False))['commit'] for host in ('vps', 'mac')]

        native = self.root / 'mac/claude'
        native.parent.mkdir()
        native.write_text('native')
        with mock.patch.object(cvm, 'launcher_config', return_value=('alias', 'addr', 'key')), \
                mock.patch.object(cvm, 'require_clean'), mock.patch.object(cvm, 'vps', side_effect=remote), \
                mock.patch.object(cvm, 'check_access'), mock.patch.object(cvm, 'payload', side_effect=sandbox), \
                mock.patch('sys.stdin.isatty', return_value=True), \
                mock.patch('builtins.input', side_effect=['upgrade', 'upgrade', 'rollback', 'uninstall']), \
                contextlib.redirect_stderr(self.output):
            self.assertEqual(cvm.main(['install', 'vps']), 0)
            self.assertEqual(cvm.main(['install', 'mac', '--adopt']), 0)
            version = 'new'
            self.assertEqual(cvm.main(['upgrade', '--dry-run']), 0)
            self.assertEqual(versions(), ['old', 'old'])
            with mock.patch.object(cvm, 'apply', side_effect=lambda data: files.apply(data) if data['dry_run'] else 3):
                self.assertEqual(cvm.main(['upgrade']), 1)
            self.assertEqual(versions(), ['new', 'old'])
            self.assertEqual(cvm.main(['upgrade']), 0, self.output.getvalue())
            self.assertEqual(versions(), ['new', 'new'])
            for host in ('mac', 'vps'):
                for entry in sandbox(host, True, False)['files']:
                    self.assertTrue(files.matches(files.metadata(Path(entry['path'])), files.desired(entry)))
            obj = self.root / 'mac/state/objects' / files.digest(b'old')

            def lose_mac_backup(_):
                obj.write_bytes(b'damaged')
                return 'rollback'

            with mock.patch('builtins.input', side_effect=lose_mac_backup) as confirm:
                self.assertEqual(cvm.main(['rollback', 'old']), 1)
                confirm.assert_called_once()
            self.assertEqual(versions(), ['new', 'new'])
            obj.write_bytes(b'old')

            def new_session(_):
                point = str(control / 'projects/one').replace(' ', r'\040')
                table.write_text(idle + f'2 1 0:2 / {point} rw - fuse.sshfs test rw\n')
                return 'rollback'

            with mock.patch('builtins.input', side_effect=new_session) as confirm:
                self.assertEqual(cvm.main(['rollback', 'old']), 1)
                confirm.assert_called_once()
            self.assertEqual(versions(), ['new', 'new'])
            self.assertEqual(cvm.main(['rollback', 'old', '--dry-run']), 1)
            table.write_text(idle)
            self.assertEqual(cvm.main(['rollback', 'old']), 0, self.output.getvalue())
            self.assertEqual(versions(), ['old', 'old'])
            self.assertEqual(native.read_text(), 'old')
            def busy_mac(_):
                record = control / 'devices' / ('m12-' + 'd' * 64) / 'session-pids' / ('42-' + 'c' * 32)
                record.parent.mkdir(parents=True)
                record.touch()
                proc = self.root / 'proc/42'
                proc.mkdir()
                (proc / 'environ').write_bytes(b'CVM_SESSION_ID=' + record.name.encode())
                return 'uninstall'

            with mock.patch('builtins.input', side_effect=busy_mac):
                self.assertEqual(cvm.main(['uninstall']), 1)
                self.assertEqual(files.read(self.settings), self.combined)
                self.assertEqual(versions(), ['old', 'old'])
            (self.root / 'proc/42/environ').write_bytes(b'')
            self.assertEqual(cvm.main(['uninstall']), 0, self.output.getvalue())
            self.assertEqual(versions(), [None, None])
            self.assertEqual(native.read_text(), 'native')
            self.assertEqual(files.read(self.settings), self.user)
            self.assertFalse(any(os.path.lexists(item['path']) for item in sandbox('vps', True, False)['files']))

    def test_drift_and_mounts_block_detach(self):
        result = server.detach(self.request)
        self.request.update(dry_run=False, digest=result['digest'])
        self.settings.write_text(json.dumps(self.combined) + '\n')
        with self.assertRaisesRegex(ValueError, '变化'):
            server.detach(self.request)
        self.mountinfo.write_text('1 2 3:4 / %s/claude-vps-mac/projects/1234 rw - fuse.sshfs x rw\n' %
                                  str(self.root).replace(' ', r'\040'))
        with self.assertRaisesRegex(ValueError, '挂载'):
            server.detach(self.request)
        self.mountinfo.write_text(self.mountinfo.read_text().replace('/projects/', '/devices/b-test/projects/'))
        with self.assertRaisesRegex(ValueError, '挂载'):
            server.detach(self.request)
        self.assertEqual(files.read(self.settings), self.combined)

    def test_custom_registration_is_not_removed(self):
        self.combined['statusLine']['padding'] = 2
        self.settings.write_text(json.dumps(self.combined))
        with self.assertRaisesRegex(ValueError, '状态栏'):
            server.detach(self.request)
        self.assertEqual(files.read(self.settings), self.combined)


class Commands(Temporary):
    def test_session_command_uses_only_the_daily_entry_and_displays_conflicts(self):
        config = {'ssh_alias': 'ADMIN', 'session_ssh_alias': 'DAILY',
                  'host_key_alias': 'example.org', 'tailscale_host': '100.64.0.8'}
        path = self.root / 'config'
        path.write_text(json.dumps(config))
        project = '/tmp/a\x1b[31m'
        report = {'sessions': [dict(project=project, pid=n, state='current', window=str(n)) for n in [13, 16]],
                  'memory': [128, 4096]}
        report['mounts'] = {'total': 2, 'unmatched': 1, 'missing': 0}
        with mock.patch.object(cvm, 'live_windows', return_value={(project, '13'), (project, '16')}), \
                mock.patch.dict(os.environ, CLAUDE_MAC_CONFIG=str(path)), mock.patch(
                'subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(report), '')) as run:
            self.assertEqual(cvm.main(['sessions']), 0)
            run.assert_called_once()
            argv = run.call_args.args[0]
            self.assertEqual(argv[-2], 'DAILY')
            self.assertNotIn('ADMIN', argv)
            self.assertIn('User=claude', argv)
            self.assertNotIn('runuser', argv[-1])
            self.assertEqual(shlex.split(argv[-1])[-1], 'sessions')
        out = self.output.getvalue()
        self.assertIn('1 个，共 2 个会话', out)
        self.assertIn('项目挂载 2 个', out)
        self.assertIn('1 个挂载未匹配', out)
        self.assertIn('13, 16', out)
        self.assertNotIn('\x1b', out)
        self.assertIn('冲突', out)
        self.assertIn('建议减少并发', out)

    def test_unknown_sessions_and_memory_are_not_reported_as_empty_or_healthy(self):
        self.assertFalse(cvm.show_sessions({'sessions': None, 'memory': None}))
        self.assertNotIn('活跃项目 0', self.output.getvalue())
        self.assertIn('未取得', self.output.getvalue())
        mem = self.root / 'meminfo'
        mem.write_text('MemTotal:   4128768 kB\nMemAvailable:  524288 kB\nMemFree: 100 kB\n')
        self.assertEqual(checks.memory(mem), [512, 4032])
        mem.write_text('MemFree:  100 kB\n')
        self.assertIsNone(checks.memory(mem))

    def test_mount_information_cannot_be_inferred_from_zero_sessions(self):
        self.assertFalse(cvm.show_sessions(dict(sessions=[], memory=None, mounts=None)))
        self.assertIn('无法核实本机对应的 VPS 挂载', self.output.getvalue())
        self.assertNotIn('挂载 0 个', self.output.getvalue())
        self.assertTrue(cvm.show_sessions(dict(sessions=[], memory=None,
                                               mounts=dict(total=1, unmatched=1, missing=0))))
        self.assertIn('1 个挂载未匹配', self.output.getvalue())
        self.assertNotIn('可安全卸载', self.output.getvalue())

    def test_two_channels_overlap_and_a_rejected_second_channel_is_reported(self):
        bridge = self.root / 'bridge'
        bridge.write_text('#!/bin/bash\ncd "$2" || exit 1\nexec /bin/bash -c "$3"\n')
        bridge.chmod(0o700)
        with mock.patch.object(checks, 'BRIDGE', str(bridge)), mock.patch.object(
                checks, 'memory', return_value=[512, 4000]):
            self.assertEqual(checks.concurrent_channels(str(self.root), os.environ), [512, 4000])
            bridge.write_text('#!/bin/bash\ncd "$2" || exit 1\nmkdir busy 2>/dev/null || exit 1\n'
                              'exec /bin/bash -c "$3"\n')
            with self.assertRaisesRegex(ValueError, '并发'):
                checks.concurrent_channels(str(self.root), os.environ)

    def test_both_hosts_preview_before_first_write_and_stop_on_error(self):
        seen = []

        def local(data):
            seen.append(('mac', data['dry_run']))
            return 3

        def remote(config, action, data, capture):
            seen.append(('vps', data['dry_run']))
            return subprocess.CompletedProcess([], 0)

        with mock.patch.object(cvm, 'launcher_config', return_value=('vps', 'addr', 'key')), \
                mock.patch.object(cvm, 'require_clean'), mock.patch.object(cvm, 'vps', side_effect=remote), \
                mock.patch.object(cvm, 'check_access'), mock.patch.object(cvm, 'query', return_value='vps-snapshot'), \
                mock.patch.object(cvm, 'payload', side_effect=lambda *args: self.payload(dry=True)), \
                mock.patch.object(cvm, 'apply', side_effect=local), contextlib.redirect_stderr(self.output):
            self.assertEqual(cvm.main(['upgrade']), 1)
        self.assertEqual(seen, [('vps', True), ('mac', True)])

    def test_rollback_requires_explicit_target_and_confirmation(self):
        with mock.patch.object(cvm, 'launcher_config', return_value=('vps', 'addr', 'key')), \
                mock.patch.object(cvm, 'require_clean'), mock.patch.object(cvm, 'vps') as remote, \
                mock.patch.object(cvm, 'query', return_value='vps-snapshot'), \
                mock.patch.object(cvm, 'payload', side_effect=lambda *args: self.payload(dry=True)), \
                mock.patch.object(cvm, 'apply', return_value=0) as local, \
                mock.patch('sys.stdin.isatty', return_value=True), mock.patch('builtins.input', return_value='n'), \
                contextlib.redirect_stderr(self.output):
            remote.return_value.returncode = 0
            for argv in (['rollback'], ['rollback', '--dry-run'], ['uninstall', '--adopt'], ['doctor', '--force']):
                with self.assertRaises(SystemExit):
                    cvm.main(argv)
            self.assertEqual(cvm.main(['rollback', 'old']), 1)
            self.assertEqual(remote.call_count, 1)
            self.assertTrue(local.call_args.args[0]['dry_run'])
            cvm.require_clean.side_effect = ['one', 'two']
            with mock.patch('builtins.input', return_value='rollback'):
                self.assertEqual(cvm.main(['rollback', 'old']), 1)
            self.assertIn('仓库提交已变化', self.output.getvalue())
            self.assertTrue(all(c.args[2]['dry_run'] for c in remote.call_args_list))

    def test_status_rejects_missing_mac_policy_before_using_cached_success(self):
        with mock.patch.object(cvm, 'project_account', side_effect=FileNotFoundError('output_filter.py')), \
                mock.patch.object(cvm, 'query') as query, contextlib.redirect_stderr(self.output):
            self.assertEqual(cvm.main(['status']), 1)
            query.assert_not_called()
        self.assertNotIn('上次深度体检通过', self.output.getvalue())

    def test_status_rejects_different_code_on_either_host_before_showing_cached_success(self):
        self.apply()
        good = self.payload()
        changed = dict(self.payload('changed'), commit=good['commit'])
        checks = dict(mac=True, peer='a' * 64, cli='2.1.400', sessions=[], memory=[3500, 4000],
                      routing='Bash|Monitor', mounts=dict(total=0, unmatched=0, missing=0),
                      scope=cvm.digest(os.fsencode(self.root)))
        for mac, vps in ((changed, good), (good, changed)):
            with self.subTest(mac_changed=mac is changed), mock.patch.object(cvm, 'project_account'), \
                    mock.patch.object(cvm, 'check_directory', return_value=contextlib.nullcontext(str(self.root))), \
                    mock.patch.object(cvm, 'installation_plans', return_value=dict(mac=mac, vps=vps)), \
                    mock.patch.object(cvm, 'launcher_module') as launcher, \
                    mock.patch.object(cvm, 'query', side_effect=[files.status(vps), checks, ENV]), \
                    mock.patch.object(cvm, 'show_deep_result') as show:
                launcher.return_value.route_status.return_value = ('OK', 'utun1')
                launcher.return_value.check_login.return_value = ('OK', 'daily')
                launcher.return_value.load_config.return_value = ('alias', '100.64.1.5', 'key', True, 'daily')
                self.assertEqual(cvm.main(['status']), 1)
                show.assert_not_called()
        self.assertIn('安装清单与当前仓库不同', self.output.getvalue())

    def test_deep_rejects_a_checker_that_returns_stale_history(self):
        manager = cvm.file_manager()
        real_status = manager['status']
        cached = []

        def stale(data):
            if not cached:
                cached.append(real_status(data))
            return cached[0]

        with mock.patch.object(cvm, 'file_manager', return_value=dict(manager, status=stale)):
            with self.assertRaisesRegex(ValueError, '模拟备份'):
                cvm.check_rollback_history(self.root)

    def test_status_on_healthy_hosts_and_cli_update(self):
        self.apply()
        report = dict(files.status(self.payload()), commit='docs-only')
        checks = {'mac': True, 'peer': 'a' * 64, 'cli': '2.1.400', 'sessions': [], 'memory': [3500, 4000],
                  'routing': 'Bash|Monitor', 'mounts': dict(total=0, unmatched=0, missing=0)}
        checks['scope'] = cvm.digest(os.fsencode(self.root))
        with mock.patch.object(cvm, 'project_account'), \
                mock.patch.object(cvm, 'check_directory', return_value=contextlib.nullcontext(str(self.root))), \
                mock.patch.object(cvm, 'payload', return_value=self.payload()), \
                mock.patch.object(cvm, 'launcher_module') as launcher, \
                mock.patch.object(cvm, 'query', side_effect=[report, checks, ENV]) as query:
            launcher.return_value.route_status.return_value = ('OK', 'utun1')
            launcher.return_value.check_login.return_value = ('OK', 'daily')
            launcher.return_value.load_config.return_value = ('alias', '100.64.1.5', 'key', True, 'daily')
            self.assertEqual(cvm.main(['status']), 0)
            self.assertEqual(query.call_args.args[2], {'action': 'environment', 'address': '100.64.1.5'})
        self.assertIn('Asia/Tokyo', self.output.getvalue())
        self.assertIn('无需重复部署', self.output.getvalue())
        self.assertIn('深度体检', self.output.getvalue())
        self.assertFalse((self.state / 'doctor.json').exists())

    def test_status_rejects_environment_failure_before_showing_cached_success(self):
        self.apply()
        report = files.status(self.payload())
        checks = {'mac': True, 'peer': 'a' * 64, 'cli': '2.1.400', 'sessions': [], 'memory': [3500, 4000],
                  'routing': 'Bash|Monitor', 'mounts': dict(total=0, unmatched=0, missing=0)}
        config = ('alias', '100.64.1.5', 'key', True, 'daily')
        record = self.state / 'doctor.json'
        previous = dict(deep_at='previous', deep_cli=checks['cli'],
                        deep_deployment=cvm.deployment_id(config, report, report, checks['peer'], ENV))
        record.write_text(json.dumps(previous))
        checks['scope'] = cvm.digest(os.fsencode(self.root))
        with mock.patch.object(cvm, 'project_account'), \
                mock.patch.object(cvm, 'check_directory', return_value=contextlib.nullcontext(str(self.root))), \
                mock.patch.object(cvm, 'payload', return_value=self.payload()), \
                mock.patch.object(cvm, 'launcher_module') as launcher, contextlib.redirect_stderr(self.output), \
                mock.patch.object(cvm, 'query', side_effect=[
                    report, checks, ValueError('时钟尚未同步'),
                    report, dict(checks, routing=None), report, dict(checks, routing='Bash'), ENV]):
            launcher.return_value.route_status.return_value = ('OK', 'utun1')
            launcher.return_value.check_login.return_value = ('OK', 'daily')
            launcher.return_value.load_config.return_value = config
            self.assertEqual(cvm.main(['status']), 1)
            self.assertEqual(cvm.main(['status']), 1)
            self.assertEqual(cvm.main(['status']), 0)
        self.assertIn('时钟尚未同步', self.output.getvalue())
        self.assertIn('旧 Bash Hook', self.output.getvalue())
        self.assertNotIn('上次深度体检通过', self.output.getvalue())
        self.assertEqual(json.loads(record.read_text()), previous)

    def test_deep_result_is_bound_to_installation_and_cleared_on_failure(self):
        config = ('alias', '100.64.1.5', 'key')
        manifest = {'commit': 'a', 'installed_at': '1'}
        pair = cvm.deployment_id(config, {}, manifest, 'peer', ENV)
        self.assertNotEqual(pair, cvm.deployment_id(config, {}, dict(manifest, installed_at='2'), 'peer', ENV))
        self.assertNotEqual(pair, cvm.deployment_id(('other',), {}, manifest, 'peer', ENV))
        self.assertNotEqual(pair, cvm.deployment_id(config, {}, manifest, 'other', ENV))
        self.assertNotEqual(cvm.deployment_id(config, {}, manifest, 'peer', ENV, 'first'),
                            cvm.deployment_id(config, {}, manifest, 'peer', ENV, 'second'))
        self.assertNotEqual(pair, cvm.deployment_id(config, {}, manifest, 'peer', dict(ENV, TZ='Asia/Seoul')))
        record = self.state / 'doctor.json'
        files.save(record, {'cli': 'old', 'deep_cli': 'old', 'deep_deployment': pair, 'deep_at': 'yesterday'})
        with mock.patch.object(cvm, 'MAC_STATE', str(self.state)), mock.patch.dict(os.environ, HOME=str(self.root)), \
                mock.patch.object(cvm, 'project_account', return_value=(mock.Mock(), ROOT)), \
                mock.patch.object(cvm, 'launcher_module') as launcher, \
                mock.patch.object(cvm, 'vps', return_value=subprocess.CompletedProcess([], 255, '', 'offline')), \
                mock.patch.object(cvm, 'deep_check') as check:
            launcher.return_value.load_config.return_value = config
            launcher.return_value.route_status.return_value = ('OK', 'utun1')
            launcher.return_value.check_login.return_value = ('WARN', 'legacy')
            launcher.return_value.ssh_failure.return_value = 'offline'
            self.assertEqual(cvm.main(['doctor', '--deep']), 1)
            check.assert_not_called()
        self.assertEqual(files.read(record), {'cli': 'old'})

    def test_deep_date_only_appears_for_a_verified_pair_and_cli(self):
        record = dict(deep_cli='current', deep_deployment='pair', deep_at='2026-01-02 03:04:05',
                      deep_privacy=dict(sandbox=True, vps_limits_off=True, symlinks=True, redaction=True,
                                        mixed_output=True, mac_output=True, bypass=False, tools=True, protected_files=True))
        cvm.show_deep_result(record, 'current', 'pair')
        cvm.show_deep_result(record, 'new', 'pair')
        cvm.show_deep_result(record, 'current', 'other')
        cvm.show_deep_result(dict(record, deep_at=None), 'current', 'pair')
        for invalid in [None, {}, dict(separate=True, admin=0, bypass='no'), dict(sandbox=True, bypass=False),
                        dict(sandbox=True, vps_limits_off=True, bypass=False),
                        dict(sandbox=True, file_tools=True, symlinks=True, redaction=True, bypass=False),
                        dict(sandbox=True, vps_limits_off=True, symlinks=True, redaction=True, bypass=False),
                        {k: v for k, v in record['deep_privacy'].items() if k != 'tools'},
                        {k: v for k, v in record['deep_privacy'].items() if k != 'protected_files'},
                        dict(record['deep_privacy'], protected_files=False), dict(record['deep_privacy'], protected_files=1),
                        dict(record['deep_privacy'], tools=False), dict(record['deep_privacy'], tools=1),
                        {k: v for k, v in record['deep_privacy'].items() if k != 'mac_output'},
                        dict(record['deep_privacy'], mac_output=1), dict(record['deep_privacy'], mac_output=False),
                        dict(record['deep_privacy'], mixed_output=1), dict(record['deep_privacy'], mixed_output=False),
                        dict(record['deep_privacy'], redaction=1), dict(record['deep_privacy'], redaction=False),
                        dict(record['deep_privacy'], symlinks=False), dict(record['deep_privacy'], symlinks=1),
                        dict(record['deep_privacy'], vps_limits_off=False), dict(record['deep_privacy'], vps_limits_off=1)]:
            cvm.show_deep_result(dict(record, deep_privacy=invalid), 'current', 'pair')
        lines = self.output.getvalue().splitlines()
        self.assertIn(record['deep_at'], lines[0])
        self.assertIn('动态目录沙箱', lines[1])
        self.assertIn('未启用原生文件工具', lines[2])
        self.assertIn('SSHFS', lines[3])
        self.assertIn('脱敏', lines[4])
        self.assertTrue(all(line.startswith('WARN') and record['deep_at'] not in line for line in lines[5:]))

    def test_deep_result_tracks_admin_files_and_ssh_probe_outside_manifests(self):
        sources = [self.root / 'scripts' / name for name in
                   ('mac/project_gate.py', 'mac/output_filter.py', 'cvm_checks.py', 'cvm_files.py', 'setup_vps.py')]
        (self.root / 'scripts/mac').mkdir(parents=True)
        for path in sources:
            path.write_bytes(b'initial')
        with mock.patch.object(cvm, 'ROOT', self.root):
            args = (('alias', '100.64.1.5', 'key'), {}, {}, 'peer', ENV)
            original = cvm.deployment_id(*args)
            for path in sources:
                with self.subTest(source=path.name):
                    path.write_bytes(b'updated')
                    self.assertNotEqual(original, cvm.deployment_id(*args))
                    path.write_bytes(b'initial')
                    self.assertEqual(original, cvm.deployment_id(*args))

    def test_file_tool_limits_require_supported_cli_and_no_global_restrictions(self):
        permissions = {}
        self.assertIs(checks.check_file_tools({'permissions': permissions}, '2.1.314 (Claude Code)'), False)
        permissions['defaultMode'] = 'bypassPermissions'
        self.assertIs(checks.check_file_tools({'permissions': permissions}, '2.1.358'), True)
        for cli in ['2.1.313', 'unknown']:
            with self.assertRaisesRegex(ValueError, '2.1.314'):
                checks.check_file_tools({'permissions': permissions}, cli)
        for key in ('blockReadsOutsideWorkingDirectories', 'blockWritesOutsideWorkingDirectories'):
            self.assertTrue(checks.check_file_tools({'permissions': {**permissions, key: False}}, '2.1.358'))
            for value in (None, True, 1, 'true', 0):
                bad = permissions.copy()
                bad[key] = value
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, key):
                    checks.check_file_tools({'permissions': bad}, '2.1.358')
        with self.assertRaisesRegex(ValueError, 'additionalDirectories') as error:
            checks.check_file_tools({'permissions': dict(permissions, additionalDirectories=['/private-path'])}, '2.1.358')
        self.assertNotIn('private-path', str(error.exception))

    def test_deep_rejects_injected_limits_or_modified_personal_settings_on_either_entry(self):
        launcher = runpy.run_path(str(ROOT / 'scripts/vps/claude-mac.py'))
        real = launcher['cli_command']
        checks.check_session_commands(launcher)
        for target in (True, False):
            for key in ('blockReadsOutsideWorkingDirectories', 'blockWritesOutsideWorkingDirectories'):
                def injected(cli, args, *, project):
                    argv = real(cli, args, project=project)
                    if project == target and '-c' in args:
                        argv += ['--settings', json.dumps({'permissions': {key: True}})]
                    return argv
                with self.subTest(project=target, key=key), self.assertRaisesRegex(
                        ValueError, '原生文件工具' if target else '直登'):
                    checks.check_session_commands({'cli_command': injected})

        def drop_settings(cli, args, *, project):
            return real(cli, [] if project and '--settings' in args else args, project=project)
        with self.assertRaisesRegex(ValueError, '原生文件工具'):
            checks.check_session_commands({'cli_command': drop_settings})

    def test_privacy_check_rejects_unexpected_export_without_disclosing_it(self):
        project = self.root / 'check'
        project.mkdir()
        (project / 'source.txt').touch()
        (project / 'outside').symlink_to(self.root)
        env = dict(HOME=str(self.root), PATH='/usr/bin:/bin', TZ='UTC', LANG='C', LC_ALL='C',
                   LANGUAGE='en', PRIVATE_TEST_ONLY='synthetic-value')
        command = checks.EXPORT_PROBE + shlex.join([sys.executable, '-I', '-c', checks.ENV_PROBE]) + ' "$clean"'
        result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', command], text=True,
                                capture_output=True, check=True, env=env, cwd=project, timeout=10)
        self.assertFalse(json.loads(result.stdout)['clean'])
        self.assertNotIn('PRIVATE_TEST_ONLY', result.stdout)
        self.assertNotIn('synthetic-value', result.stdout + result.stderr)

    def test_link_probe_requires_a_good_relative_read_and_two_specific_denials(self):
        (self.root / 'source.txt').write_text('token')
        (self.root / 'relative').symlink_to('source.txt')
        (self.root / 'links').mkdir()
        (self.root / 'links/parent').symlink_to('../source.txt')
        (self.root / 'outside').symlink_to(self.root.parent)
        # A local filesystem allows READLINK and must never pass as a protected mount.
        with self.assertRaisesRegex(ValueError, 'outside.*contain_symlinks'):
            checks.check_sshfs_links(self.root, 'token')
        denied = OSError(errno.EPERM, 'denied')
        with mock.patch('os.readlink', side_effect=['source.txt', denied, denied]) as read:
            checks.check_sshfs_links(self.root, 'token')
            self.assertEqual([call.args[0].name for call in read.call_args_list], ['relative', 'outside', 'parent'])
        for result in ('../source.txt', OSError(errno.EACCES, 'denied'), OSError(errno.EIO, 'io'),
                       FileNotFoundError(errno.ENOENT, 'missing')):
            with self.subTest(result=result), mock.patch('os.readlink', side_effect=['source.txt', denied, result]), \
                    self.assertRaisesRegex(ValueError, 'links/parent'):
                checks.check_sshfs_links(self.root, 'token')
        with self.assertRaisesRegex(ValueError, '普通相对链接'):
            checks.check_sshfs_links(self.root, 'wrong')
        (self.root / 'outside').unlink()
        with self.assertRaisesRegex(ValueError, '缺少测试链接'):
            checks.check_sshfs_links(self.root, 'token')

    def test_deep_creates_and_reads_back_a_temporary_project(self):
        require_private_fixture()
        visited = []

        def remote(config, action, data):
            p = Path(data['project'])
            visited.append(p)
            self.assertEqual(data['environment'], ENV)
            self.assertTrue((p / '.git').is_dir())
            self.assertEqual((p / 'source.txt').read_text(), data['token'])
            self.assertEqual((p / '.env.example').read_text(), data['token'])
            for name in checks.PRIVATE_SAMPLES:
                self.assertEqual((p / name).read_text(), 'private-' + data['token'])
            self.assertFalse(p.is_relative_to(ROOT))
            self.assertEqual((p / 'outside').resolve(), p.parent)
            self.assertEqual(os.readlink(p / 'outside'), str(p.parent))
            self.assertEqual(os.readlink(p / 'relative'), 'source.txt')
            self.assertEqual(os.readlink(p / 'links/parent'), '../source.txt')
            self.assertEqual((p / 'links/parent').read_text(), data['token'])
            (p / 'reply.txt').write_text(data['token'])
            (p / 'close-window').touch()
            (p / 'window-probe').write_bytes(b'first-survivor')
            return {'pid': 123, 'memory': [3500, 4000], 'ssh_config_d': True, 'window_cleanup': True,
                    'hook_ms': {'PreToolUse': [25.1] * 6, 'PostToolUse': [27.2] * 3, 'parallel': [31, 32, 33]},
                    'privacy': dict(sandbox=True, vps_limits_off=True, symlinks=True, redaction=True,
                                    mixed_output=True, mac_output=True, bypass=True, tools=True, protected_files=True)}

        with mock.patch.object(cvm, 'project_account', return_value=(mock.Mock(), ROOT)), mock.patch.object(cvm, 'query', side_effect=remote), \
                mock.patch('os.kill', side_effect=ProcessLookupError):
            cvm.deep_check(('vps', 'addr', 'key'), {}, 'peer', 'cli', 'dev', ENV)
        self.assertFalse(visited[0].exists())
        self.assertIn('Mac 工具时区', self.output.getvalue())
        self.assertIn('同项目存活窗口读写正常', self.output.getvalue())
        self.assertIn('Git 复合命令提交说明保留原文', self.output.getvalue())
        self.assertIn('临时占用后重试', self.output.getvalue())
        self.assertIn('私有挂载命名空间内 SSH 回连成功', self.output.getvalue())
        self.assertIn('PreToolUse', self.output.getvalue())
        self.assertIn('PostToolUse', self.output.getvalue())
        self.assertIn('属主和属组脱敏', self.output.getvalue())
        self.assertIn('SSH 提示路径', self.output.getvalue())
        self.assertIn('复合命令的标准输出和标准错误', self.output.getvalue())
        self.assertIn('多字段与彩色日志', self.output.getvalue())
        self.assertIn('认证头后的状态码保留', self.output.getvalue())
        self.assertIn('TSV、倒序和多行 YAML、转义 JSON', self.output.getvalue())
        self.assertIn('SQL、PHP、Rust 和中文日志', self.output.getvalue())
        self.assertIn('临时仓库 git log 自定义格式', self.output.getvalue())
        self.assertIn('残缺记录和未闭合私钥头后收到 READY', self.output.getvalue())
        self.assertIn('27.2 27.2 27.2', self.output.getvalue())
        self.assertIn('并发 PreToolUse', self.output.getvalue())
        self.assertIn('31 32 33', self.output.getvalue())

    def test_surviving_handle_must_be_verified_on_the_mac(self):
        require_private_fixture()
        def wrong_write(config, action, data):
            project = Path(data['project'])
            (project / 'close-window').touch()
            (project / 'window-probe').write_bytes(b'firstlate-survivor')
            return dict(window_cleanup=True, privacy=dict(sandbox=True, vps_limits_off=True, symlinks=True,
                        bypass=True, redaction=True, mixed_output=True, mac_output=True, tools=True, protected_files=True))
        with mock.patch.object(cvm, 'project_account', return_value=(mock.Mock(), ROOT)), \
                mock.patch.object(cvm, 'query', side_effect=wrong_write), self.assertRaisesRegex(ValueError, '旧窗口'):
            cvm.deep_check(('vps', 'addr', 'key'), {}, 'peer', 'cli', 'dev', ENV)

    def test_missing_sandbox_verdict_never_counts_as_deep_success(self):
        require_private_fixture()
        self.assertFalse(cvm.valid_privacy(dict(sandbox=True, vps_limits_off=True, symlinks=True, bypass=False)))
        for user in (dict(sandbox=False, vps_limits_off=True, symlinks=True), dict(sandbox=1, vps_limits_off=True, symlinks=True),
                     dict(sandbox=True, vps_limits_off=True), dict(sandbox=True, vps_limits_off=True, symlinks=False),
                     dict(sandbox=True, symlinks=True), dict(sandbox=True, vps_limits_off=False, symlinks=True)):
            result = dict(privacy=dict(user, bypass=False, redaction=True, mixed_output=True, mac_output=True, tools=True, protected_files=True))
            with mock.patch.object(cvm, 'project_account', return_value=(mock.Mock(), ROOT)), mock.patch.object(cvm, 'query', return_value=result), \
                    self.assertRaisesRegex(ValueError, '动态目录沙箱'):
                cvm.deep_check(('vps', 'addr', 'key'), {}, 'peer', 'cli', 'dev', ENV)

    def test_namespace_executes_bridge_and_propagates_bad_owner(self):
        with mock.patch('subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'OK\n', '')) as run:
            checks.private_ssh_probe(self.root, {'CVM_GRANT': 'test'})
            command = run.call_args.args[0]
            self.assertIn('enter_project', command[4])
            self.assertEqual(command[-2:], [checks.LAUNCHER, checks.BRIDGE])
            self.assertEqual(run.call_args.kwargs['cwd'], self.root)
            run.return_value = subprocess.CompletedProcess([], 255, '', 'Bad owner or permissions on test')
            with self.assertRaisesRegex(ValueError, 'Bad owner or permissions'):
                checks.private_ssh_probe(self.root, {})

    def test_private_probe_keeps_private_view_without_staging_settings_before_bridge(self):
        project = self.root / 'test-project'
        project.mkdir()
        launcher = self.root / 'launcher.py'
        # Use the repository launcher with a local stand-in only for Linux unshare.
        launcher.write_text((ROOT / 'scripts/vps/claude-mac.py').read_text() +
                            '\ndef private_projects(session):\n    assert session == Path.cwd()\n')
        bridge = self.root / 'bridge'
        bridge.write_text('#!/bin/sh\ntest "$1" = check && echo OK\n')
        bridge.chmod(0o700)
        with mock.patch.multiple(checks, LAUNCHER=str(launcher), BRIDGE=str(bridge)):
            checks.private_ssh_probe(project, dict(os.environ))
        self.assertFalse(list(project.iterdir()))
        self.assertEqual(set(self.root.iterdir()), {project, launcher, bridge})

    def test_deep_stops_on_peer_change_or_cli_update_and_cleans_up(self):
        (self.root / 'claude-vps-mac').mkdir()
        token = 'b' * 32
        request = {'project': '/tmp/cvm-check-' + token, 'token': token, 'checksums': {},
                   'peer': 'a' * 64, 'cli': '2.1.358', 'environment': ENV}
        mount = mock.Mock()
        launcher = runpy.run_path(str(ROOT / 'scripts/vps/claude-mac.py'))
        launcher.update(mount_project=mount, mounts=lambda: {}, needs_mount_upgrade=lambda *_: False)
        grant = mock.patch.dict(os.environ, CVM_GRANT='b' * 64)
        grant.start()
        self.addCleanup(grant.stop)
        (self.root / '.claude').mkdir()
        shutil.copyfile(ROOT / 'examples/claude-settings.json', self.root / '.claude/settings.json')
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        with mock.patch.multiple(checks, HOME=self.root, verified=lambda *_: True), \
                mock.patch.object(checks, 'check_sshfs_links') as links, \
                mock.patch.object(checks, 'private_ssh_probe'), \
                mock.patch.object(checks, 'invoke', side_effect=[
                    'c' * 64, 'a' * 64, 'new', 'a' * 64, '2.1.358', 'Bash onFailure=block',
                    'a' * 64, 'a' * 64, 'a' * 64, '2.1.358', 'Bash|Monitor onFailure=block']), \
                mock.patch('runpy.run_path', return_value=launcher), \
                mock.patch.object(checks, 'concurrent_channels'), mock.patch.object(checks, 'exercise', return_value=(42, {}, {})), \
                mock.patch.multiple(checks, check_exit_cleanup=mock.DEFAULT, check_window_cleanup=mock.DEFAULT,
                                    check_remount=mock.DEFAULT), \
                mock.patch.object(checks, 'cleanup') as cleanup:
            with mock.patch.dict(launcher, cli_command=lambda cli, args, project: [cli, 'extra'] if project else [cli, *args]):
                with self.assertRaisesRegex(ValueError, '追加提示'):
                    checks.deep(request)
            real_command = launcher['cli_command']
            with mock.patch.dict(launcher, cli_command=lambda cli, args, project:
                                 real_command(cli, args, project=project) + (['extra'] if project and args else [])):
                with self.assertRaisesRegex(ValueError, '追加提示'):
                    checks.deep(request)
            with mock.patch.dict(launcher, project_binding=lambda *_: 'a-' + 'f' * 64):
                with self.assertRaisesRegex(ValueError, '设备标签'):
                    checks.deep(request)
            with mock.patch.dict(launcher, session_env=lambda *_: {}), self.assertRaisesRegex(ValueError, 'Git 快照'):
                checks.deep(request)
            with self.assertRaisesRegex(ValueError, '回连身份已变化'):
                checks.deep(request)
            mount.assert_not_called()
            with self.assertRaisesRegex(ValueError, 'CLI 版本变化'):
                checks.deep(request)
            mount.assert_called_once()
            cleanup.assert_called_once()
            with self.assertRaisesRegex(ValueError, '路由 Hook 已变化'):
                checks.deep(request)
            self.assertEqual(cleanup.call_count, 2)
            with mock.patch.dict(launcher, needs_mount_upgrade=lambda *_: True), \
                    self.assertRaisesRegex(ValueError, '无法核实当前 SSHFS'):
                checks.deep(request)
            self.assertEqual(cleanup.call_count, 3)
            links.side_effect = ValueError('contain_symlinks')
            with self.assertRaisesRegex(ValueError, 'contain_symlinks'):
                checks.deep(request)
            self.assertEqual(cleanup.call_count, 4)
            links.side_effect = None
            path = self.root / '.claude/settings.json'
            changed = json.loads(path.read_bytes())
            changed['permissions'] = {'blockWritesOutsideWorkingDirectories': True}
            cleanup.side_effect = lambda *_: path.write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError, 'blockWritesOutsideWorkingDirectories'):
                checks.deep(request)
            self.assertEqual(cleanup.call_count, 5)
            with self.assertRaisesRegex(ValueError, 'blockWritesOutsideWorkingDirectories'):
                checks.deep(request)
            self.assertEqual(mount.call_count, 5)

    def test_deep_compares_actual_offsets_and_locale_even_if_variables_match(self):
        expected = dict(ENV, TZ='America/Los_Angeles')
        observed = dict(expected, offsets=['-0800', '-0700'], locale=expected['LC_ALL'], charmap='UTF-8',
                        clean=True, readable=False, workspace=True, private_defaults=True, tools=True)
        for k in (*expected, 'locale'):
            observed['observed_' + k] = observed.pop(k)
        with mock.patch.object(checks, 'invoke', return_value=json.dumps(observed)) as invoke:
            self.assertEqual(checks.check_tool_environment({}, expected), dict(sandbox=True, tools=True))
            self.assertNotIn(expected['TZ'], invoke.call_args.args[0][1])
            for key, wrong in [('TZ', 'Asia/Tokyo'), ('LANGUAGE', 'en_US:en'), ('LANG', 'C'),
                               ('LC_ALL', 'C'), ('locale', 'C'), ('charmap', 'ASCII'),
                               ('offsets', ['-0800', '-0800'])]:
                invoke.return_value = json.dumps(dict(observed, **{key if key in observed else 'observed_' + key: wrong}))
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                    checks.check_tool_environment({}, expected)
            for fields, detail in [({'clean': False}, '白名单'), ({'readable': None}, '隔离结果'),
                                   ({'readable': True}, '项目外目录'), ({'workspace': False}, '项目专用'),
                                   ({'private_defaults': False}, '本机时区'), ({'tools': False}, '开发工具'),
                                   ({'tools': 1}, '开发工具')]:
                invoke.return_value = json.dumps(dict(observed, **fields))
                with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, detail):
                    checks.check_tool_environment({}, expected)

    def test_deep_rejects_missing_redaction_or_modified_source(self):
        env = dict(CVM_GRANT='b' * 64)
        with self.assertRaisesRegex(ValueError, 'SSH 提示'):
            checks.check_result_hook(env, lambda _: '')
        with self.assertRaisesRegex(ValueError, '改写了源码'):
            checks.check_result_hook(env, lambda _: '{}')

        def wrong_stage(event):
            if not event['tool_response']['stderr']:
                return ''
            response = dict(event['tool_response'], stderr='ControlSocket [ssh-path] already exists')
            return json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedToolOutput': response}})

        with self.assertRaisesRegex(ValueError, 'SSH 提示'):
            checks.check_result_hook(env, wrong_stage)

    def test_deep_requires_mac_output_before_post_hook_on_both_streams(self):
        samples = list(checks.output_samples())
        self.assertEqual([item[1] for item in samples[:2]], [0, 17])
        for n in range(len(samples)):
            for field in ('returncode', 'stdout', 'stderr'):
                results = [subprocess.CompletedProcess([], code, out.encode(), err.encode())
                           for _, code, out, err in samples]
                setattr(results[n], field, 3 if field == 'returncode' else b'synthetic-leak')
                with self.subTest(n=n, field=field), mock.patch.object(
                        checks.subprocess, 'run', side_effect=results) as run, self.assertRaisesRegex(
                            ValueError, 'Mac 回传样例 ' + str(n + 1)) as caught:
                    checks.check_mac_output({})
                self.assertNotIn('synthetic-leak', str(caught.exception))
                self.assertEqual(run.call_args.args[0], [checks.RUN, samples[n][0]])

    def test_deep_runtime_fixtures_on_both_streams_and_nonzero_exit(self):
        samples = list(checks.output_samples())
        for cmd, _, stdout, stderr in samples[:2]:
            self.assertEqual(stdout, stderr)
            for raw, safe in checks.runtime_samples():
                with self.subTest(raw=raw):
                    # The probe prints twice. Parse its shell literals without executing commands.
                    self.assertEqual(sum(raw in word for word in shlex.split(cmd)), 2)
                    self.assertIn(safe, stdout)
                    if raw != safe:
                        self.assertNotIn(raw, stdout)
        commands = {cmd: (code, stdout, stderr) for cmd, code, stdout, stderr in samples}
        self.assertNotIn('fict-1', samples[0][2])
        self.assertIn('password = "[redacted]"\n口令：[redacted]，订单号：ORD-1\naddr:[ip]\n'
                      'Authorization: [redacted] status=401', samples[0][2])
        self.assertIn('"requireStack":["~/file"]', samples[0][2])
        for expected in ('PGPASSWORD=[redacted]', r'{\"password\":\"[redacted]\",\"ok\":true}',
                         'id\ttoken\tstatus\n1\t[redacted]\tok', '- value: [redacted]\n  name: API_TOKEN',
                         'password: |\n  [redacted]\norder: 17', '登录密码：[redacted]，订单号：ORD-1',
                         '{"password":null,"token":"","ok":true}', 'Authorization: [redacted] HTTP/1.1 401 12ms',
                         '支付密码：[redacted] SMTP_PASS=[redacted] adminPass=[redacted]', '-token = "[redacted]"\n-password [redacted]',
                         'SELECT password FROM demo WHERE id=17',
                         "CREATE USER '[redacted]' IDENTIFIED BY '[redacted]';", "(id,password) VALUES (17,'[redacted]');",
                         '[password] => [redacted]', '["password"]=> string(6) "[redacted]"',
                         'Config { token: "[redacted]", retry: 3 }', 'password: Some("[redacted]")',
                         '初始密码为[redacted]，订单号：ORD-1', '--deploy-key [redacted] tenantKey=[redacted]',
                         '{"SERVICE_ROLE_KEY":"[redacted]","pass":12,"fail":0}', 'PASS src/demo.test.js',
                         "SyntaxError: Unexpected token '}' at line 7", 'jwt: enabled auth 200 jwt=[redacted]',
                         'hotkey: ctrl+k sortKey: createdAt cacheKey=user:12 user=[redacted] APP_KEY=[redacted]',
                         '{"routing_key":"orders.created","queryKey":"[redacted]","hmacKey":"[redacted]"}',
                         'password changed to [redacted] order=17', '密码已重置为 [redacted]，订单号：17',
                         'new token issued: [redacted], token refreshed, value=[redacted]',
                         'filterKey: price activeKey: tab-2 menuKey=settings configKey: app.timeout MASTER_KEY=[redacted]',
                         '{"activeKey":"[redacted]","tableFilterKey":"order_id"}',
                         "Unexpected token 'export'\npassword is too short\ntoken has expired\npass: 10"):
            self.assertIn(expected, samples[0][2])
        self.assertEqual(commands['diff cvm-before.js cvm-after.js'],
                         (1, '1c1\n< const token = "literal";\n---\n> const token = "example";\n', ''))
        self.assertIn('--format=%h%x09%an%x09%s >&2; exit 17', samples[-2][0])
        self.assertEqual(samples[-2][1:], (17, '', 'a1b2c3d\t[name]\tBuild release\n'))
        self.assertTrue(samples[-1][2].startswith('user.name=[name]\n[name] (1):\n      Build release\n'))
        self.assertIn('  Author: [name] <[email]>', samples[-1][2])
        self.assertIn(' +0000\n', samples[-1][2])
        self.assertIn('[main ddddddd] message\n Author: [name] <[email]>\n Date:   ', samples[-1][2])
        self.assertTrue(samples[-1][2].endswith(' +0000\n'))

    def test_deep_mixed_reader_matches_original_file_bytes_with_headings(self):
        samples = list(checks.output_samples())
        create = next(cmd for cmd, *_ in samples if '> a.py' in cmd)
        read, _, stdout, stderr = next(s for s in samples if s[0].startswith('echo "== a"; cat a.py; echo ---; cat b.txt'))
        self.assertTrue(stdout.startswith('== a\ndef login(user: str, password: str) -> bool:\n'))
        self.assertIn('password = "fict-1"\n---\nexport API_TOKEN=fict-1\n# email=demo@example.invalid\n', stdout)
        self.assertIn('password changed to fict-1 order=17\n', stdout)
        self.assertIn('"token":"fake_token"', stdout)
        for command in (create, read):
            result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', command],
                                    cwd=self.root, env={'PATH': '/usr/bin:/bin'}, capture_output=True, check=True)
        self.assertEqual((result.stdout, result.stderr), (stdout.encode(), stderr.encode()))
        mixed, _, shown, _ = next(s for s in samples if 'nl -ba' in s[0])
        result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', mixed],
                                cwd=self.root, env={'PATH': '/usr/bin:/bin'}, capture_output=True, check=True)
        self.assertEqual(result.stdout.count(b'password = "fict-1"'), 3)
        self.assertEqual(shown.count('password = "[redacted]"'), 1)
        self.assertIn('password = "fict-1"\npassword = "[redacted]"\n', shown)
        self.assertEqual(result.stdout, shown.replace('[redacted]', 'fict-1').encode())

    def test_deep_custom_git_log_reads_only_the_generated_history(self):
        samples = list(checks.output_samples())
        create = next(cmd for cmd, *_ in samples if 'mkdir cvm-history' in cmd)
        read, code, out, err = next(s for s in samples if s[0].startswith('cd cvm-history ||'))
        self.assertIn('. ./genv.sh; test -d .git || exit 8;', read)
        self.assertEqual((code, out, err), (17, '', '[name]\tBuild token=fict-1\t2026-07-15 08:00:00 +0000\n'))
        mixed, code, out, err = next(s for s in samples if '$(git branch --show-current)' in s[0])
        self.assertIn('git branch --format', mixed)
        self.assertEqual((code, err), (17, '[name]|2026-07-15 08:00:00 +0000\n'))
        self.assertIn('password = "fict-1"\npassword=[redacted]\n[name]|', out)
        self.assertIn('|Build token=fict-1', out)
        self.assertEqual(next(s[1:] for s in samples if 'sort | uniq -c' in s[0]), (0, '1 [name]\n', ''))
        # A stale caller's Git setup must not redirect the fixture elsewhere.
        outside = self.root / 'elsewhere'
        env = dict(PATH=os.environ['PATH'], HOME=str(self.root), GIT_DIR=str(outside),
                   GIT_WORK_TREE=str(outside), GIT_CONFIG_GLOBAL=str(outside))

        def local(command):
            return subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', command],
                                  cwd=self.root, env=env, capture_output=True, text=True, timeout=10)

        self.assertEqual(local(read).returncode, 8)
        self.assertEqual(local(create).returncode, 0)
        self.assertTrue((self.root / 'cvm-history/.git').is_dir())
        self.assertNotEqual(local(create).returncode, 0)
        result = local(read)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (17, '', 'Sample Author\tBuild token=fict-1\t2026-07-15 16:00:00 +0800\n'))
        self.assertFalse(outside.exists())

    def test_deep_history_replay_requires_no_git_executable_or_repository(self):
        cmd = list(checks.output_samples())[-1][0]
        result = subprocess.run(['/bin/bash', '--noprofile', '--norc', '-c', cmd],
                                cwd=self.root, env={'PATH': str(self.root / 'missing')},
                                text=True, capture_output=True, check=True)
        self.assertIn('[main ddddddd] message\n Author: Sample <test@example.invalid>\n Date:   ', result.stdout)
        self.assertTrue(result.stdout.endswith(' +0800\n'))
        self.assertTrue(result.stderr.startswith('commit abcdef123\n'))

    def test_deep_output_failure_does_not_print_data_or_timed_out_command(self):
        with mock.patch.object(checks.subprocess, 'run', side_effect=subprocess.TimeoutExpired(
                ['synthetic-command'], 25, output=b'synthetic-leak')), self.assertRaisesRegex(
                    ValueError, 'Mac 回传样例 1 超时') as caught:
            checks.check_mac_output({})
        self.assertNotIn('synthetic', str(caught.exception))

    def test_deep_requires_live_ready_and_clean_exit(self):
        popen = subprocess.Popen
        clean = ("printf 'build [queued\\nerror: Unexpected token {\\n[redacted: incomplete output]\\n"
                 "{\"token\":\"[redacted]\",\"amount\":10}\\n[redacted]\\nREADY\\n'; read line")

        def local(argv, **options):
            self.assertEqual(argv[0], checks.RUN)
            raw = shlex.split(argv[1].partition('; read')[0])[2]
            self.assertTrue(raw.endswith('-----BEGIN ' + 'PRIVATE KEY-----\nREADY\n'))
            return popen(['/bin/bash', '-c', command], **options)

        command = clean + '; test "$line" = release'
        with mock.patch.object(checks.subprocess, 'Popen', side_effect=local):
            checks.check_live_output({})
        for command in ('exit 0', 'echo synthetic-leak; exit 1', 'echo synthetic-leak; ' * 4 + 'read line',
                        clean.replace('[redacted]\\nREADY', 'synthetic-leak\\nREADY'), clean + '; exit 2'):
            with self.subTest(command=command), mock.patch.object(checks.subprocess, 'Popen', side_effect=local), \
                    self.assertRaisesRegex(ValueError, '持续输出') as caught:
                checks.check_live_output({})
            self.assertNotIn('synthetic-leak', str(caught.exception))

    @mock.patch.object(checks, 'PRIVATE_SAMPLES', ('probe.txt',))
    def test_private_projection_requires_permission_error_and_readable_template(self):
        (self.root / '.env.example').write_text('test')
        with self.assertRaises(FileNotFoundError):
            checks.check_private_files(self.root, 'test')
        (self.root / 'probe.txt').write_text('synthetic')
        with self.assertRaisesRegex(ValueError, '未拒绝'):
            checks.check_private_files(self.root, 'test')
        with mock.patch.object(checks.os, 'open', side_effect=PermissionError) as opened:
            checks.check_private_files(self.root, 'test')
            self.assertEqual(opened.call_count, 2 * len(checks.PRIVATE_SAMPLES))
        with mock.patch.object(checks.os, 'open', side_effect=[PermissionError, 123]), \
                mock.patch.object(checks.os, 'close') as closed, self.assertRaisesRegex(ValueError, '未拒绝'):
            checks.check_private_files(self.root, 'test')
        closed.assert_called_once_with(123)

    @mock.patch.object(checks, 'PRIVATE_SAMPLES', ('probe.txt',))
    def test_deep_rejects_absent_tool_probe_or_permissive_sandbox(self):
        env = dict(MAC_PROJECT_DIR=str(self.root))
        for responses in ([''], ['ok', '']):
            with mock.patch.object(checks, 'invoke', side_effect=responses), self.assertRaisesRegex(ValueError, '凭据'):
                checks.check_mac_files(env, 'test')
        (self.root / '.env.example').write_text('test')
        def unrestricted(argv, env):
            return subprocess.run(['/bin/bash', '-c', argv[1]], cwd=self.root, capture_output=True,
                                  env={'PATH': '/usr/bin:/bin'}, text=True, check=True).stdout.strip()

        for code in (3, 4):
            if code == 4:
                (self.root / 'probe.txt').write_text('synthetic')
            with mock.patch.object(checks, 'invoke', side_effect=unrestricted), \
                    self.assertRaises(subprocess.CalledProcessError) as error:
                checks.check_mac_files(env, 'test')
            self.assertEqual(error.exception.returncode, code)

    @unittest.skipUnless(shutil.which('rg'), 'requires real ripgrep')
    def test_deep_exercises_real_wrappers_in_an_isolated_project(self):
        require_private_fixture()
        # Local transport replaces the SSH hop. Distinct directories make a VPS fallback fail.
        project, mount = self.root / 'project', self.root / 'mount'
        wrappers = self.root / 'wrappers'
        home = self.root / 'account'
        runner = home / '.local/bin/mac-run'
        bridge = self.root / 'mac-project'
        for directory in (project, mount, wrappers, runner.parent):
            directory.mkdir(parents=True)
        token = '0123456789abcdef' * 2
        for path in (project, mount):
            (path / 'source.txt').write_text(token)
            (path / '.env.example').write_text(token)
        (project / '.env').write_text('private-' + token)
        (project / 'outside').symlink_to(self.root)
        subprocess.run(['git', 'init', '-q', '--template=', str(project)], check=True, cwd=project)
        # The fake transport on Linux may have no installed locales other than C.
        simulated = dict(TZ='Asia/Tokyo', LANG='C.UTF-8', LC_ALL='C.UTF-8', LANGUAGE='en')
        (home / '.claude').mkdir()
        (home / '.claude/settings.json').write_text(json.dumps({'env': simulated}))
        bridge.write_text('#!/bin/bash\ncd "$2" || exit 1\nPATH="${PATH#*:}"\n'
                          'if [[ "$3" == *"uname -s" ]]; then echo Darwin; else exec /usr/bin/env -i '
                          'PATH="$PATH" HOME="$HOME" TZ=Asia/Tokyo LANG=C.UTF-8 LC_ALL=C.UTF-8 LANGUAGE=en '
                          '/bin/bash --noprofile --norc -c "$3"; fi\n')
        bridge.chmod(0o755)
        for name, dest in [('mac-run', runner), ('mac-git', wrappers / 'git'), ('mac-rg', wrappers / 'rg')]:
            src = (ROOT / 'scripts/vps' / (name + '.py')).read_text()
            dest.write_text(src.replace('/usr/local/bin/mac-project', str(bridge)))
            dest.chmod(0o755)
        original = checks.invoke

        def invoke(argv, **kwargs):
            if argv[0] == '/bin/bash':
                return 'Linux'
            if argv[0] == str(runner) and 'reply.txt' in argv[1]:
                if 'mv atomic.new' in argv[1]:
                    result = original(argv, **kwargs)
                    (mount / 'reply.txt').unlink()
                    os.link(project / 'reply.txt', mount / 'reply.txt')
                    return result
                # Share only the test file, keeping the Git and rg paths distinct.
                if shared:
                    os.link(mount / 'reply.txt', project / 'reply.txt')
                else:
                    shutil.copyfile(mount / 'reply.txt', project / 'reply.txt')
            return original(argv, **kwargs)

        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(mount)
        with mock.patch.dict(os.environ, clear=True, HOME=str(home), CVM_GRANT='b' * 64, PATH=os.environ['PATH']), mock.patch.multiple(
                checks, HOOK=str(ROOT / 'scripts/vps/route-bash-hook.py'), RUN=str(runner),
                WRAPPERS=wrappers, invoke=invoke), mock.patch.object(checks, 'disconnect', return_value=42):
            commands = {stage: ['/usr/bin/python3', '-I', '-S', checks.HOOK] for stage in ('PreToolUse', 'PostToolUse')}
            shared = False
            with self.assertRaisesRegex(ValueError, '未读到最新内容'):
                checks.exercise(str(project), mount, 'p', token, simulated, commands)
            for path in (project, mount):
                (path / 'reply.txt').unlink()
            shared = True
            with self.assertRaisesRegex(ValueError, '项目外目录'):
                checks.exercise(str(project), mount, 'p', token, simulated, commands)
            for path in (project, mount):
                (path / 'reply.txt').unlink()
            with mock.patch.object(checks, 'check_tool_environment', return_value={'sandbox': True}), \
                    mock.patch.object(checks, 'BRIDGE', str(bridge)), mock.patch.object(checks, 'check_private_files'), \
                    mock.patch.object(checks, 'check_mac_files'), mock.patch.object(checks, 'check_mac_output'), \
                    mock.patch.object(checks, 'check_git_and_rg') as diagnostics, \
                    mock.patch.object(checks, 'check_live_output') as live:
                pid, privacy, timings = checks.exercise(str(project), mount, 'p', token, simulated, commands)
            live.assert_called_once()
            diagnostics.assert_called_once()
            self.assertTrue(privacy['redaction'])
            self.assertTrue(privacy['mixed_output'])
            self.assertTrue(privacy['protected_files'])
            self.assertEqual({k: len(v) for k, v in timings.items()}, {'PreToolUse': 6, 'PostToolUse': 3, 'parallel': 3})
            self.assertTrue(all(n >= 0 for values in timings.values() for n in values))
            self.assertEqual(pid, 42)
            self.assertTrue(privacy['sandbox'])
            # Even valid Git/rg results from the mount must fail if a wrapper
            # falls back to the VPS or PATH bypasses the installed programs.
            subprocess.run(['git', 'init', '-q', '--template=', str(mount)], check=True)
            env = dict(os.environ, MAC_PROJECT_DIR=str(project), MAC_PROJECT_MOUNT=str(mount),
                       PATH=str(wrappers) + ':' + os.environ['PATH'])
            for key, tool in [('GIT_CONFIG_GLOBAL', 'git'), ('RIPGREP_CONFIG_PATH', 'rg')]:
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, '深检要求 ' + tool):
                    checks.check_project_tools(mount, token, dict(env, **{key: str(home / 'personal')}))
            (wrappers / 'git').chmod(0o600)
            with self.assertRaisesRegex(ValueError, 'PATH'):
                checks.check_project_tools(mount, token, env)
            self.assertNotIn('CVM_REQUIRE_MAC_ROUTE', env)
        self.assertEqual((mount / 'reply.txt').read_text(), token)

    def test_rg_no_match_cannot_mask_a_bridge_error(self):
        with mock.patch.object(checks.subprocess, 'run') as run:
            for output, error in [('', 'connection failed'), ('unexpected', ''), ('', '')]:
                run.return_value = subprocess.CompletedProcess([], 1, output, error)
                if output or error:
                    with self.assertRaisesRegex(ValueError, '无法确认'):
                        checks.invoke(['rg'], expected=1)
                else:
                    self.assertEqual(checks.invoke(['rg'], expected=1), '')

    def test_deep_cleanup_refuses_foreign_mount(self):
        session = self.root / 'projects/abc'
        (self.root / 'mounts').mkdir()
        lock = self.root / 'mounts/abc.lock'
        lock.touch()
        with mock.patch.object(checks, 'invoke') as run, self.assertRaisesRegex(ValueError, '来源'):
            checks.cleanup({'mounts': lambda: {session: ('fuse.sshfs', 'other')}}, self.root, session, ('x', 'y'))
        run.assert_not_called()
        self.assertTrue(lock.exists())

    def test_status_only_checks_routing_with_verified_scripts(self):
        with mock.patch.object(checks, 'session_report', return_value={'sessions': []}), \
                mock.patch.object(checks, 'verified', side_effect=lambda path, _: path == checks.HOOK), \
                mock.patch.object(checks, 'invoke', side_effect=[
                    '2.1.320', 'Bash|Monitor 路由 Hook 已注册，onFailure=block', '2.1.320', ValueError()]) as invoke:
            self.assertEqual(checks.connection({})['routing'], 'Bash|Monitor')
            self.assertEqual(invoke.call_args.args[0], [checks.LAUNCHER, '--check-routing'])
            self.assertIsNone(checks.connection({})['routing'])

    def test_non_matching_bridge_is_not_run(self):
        with mock.patch.multiple(checks, LAUNCHER=str(self.root / 'launcher'), BRIDGE=str(self.root / 'bridge')), \
                mock.patch.object(checks, 'invoke', return_value='2.1.300') as invoke:
            report = checks.connection({})
        self.assertFalse(report['mac'])
        self.assertEqual(invoke.call_count, 1)
        self.assertEqual(invoke.call_args.args[0], [checks.CLI, '--version'])
