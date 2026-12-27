"""Platform checks that must run on the named CI host, without skips."""
import sys
import unittest


REQUIRED = {
    'darwin': (
        'test_project_gate.MacProfile.test_simultaneous_projects_cannot_read_each_other_with_commands_or_sftp',
        'test_project_gate.MacProfile.test_live_windows_share_only_until_last_exit_then_reject_old_tools_and_sftp',
        'test_project_gate.MacProfile.test_actual_sftp_reads_and_writes_only_inside',
    ),
    'linux': (
        'test_exit_cleanup.ExitCleanup.test_two_exec_processes_release_only_after_last_exit',
        'test_exit_cleanup.ExitCleanup.test_deep_receipt_comes_from_detached_waiter_after_unlock',
    ),
}


def main(platform):
    if platform != sys.platform or platform not in REQUIRED:
        sys.exit('Expected %s, found %s' % (platform, sys.platform))
    names = REQUIRED[platform]
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful() or result.skipped or result.testsRun != len(names):
        sys.exit('Required platform checks failed or were skipped')


if __name__ == '__main__':
    main(sys.argv[1])
