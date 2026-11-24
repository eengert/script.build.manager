"""Offline tests for the sandbox launcher. Kodi is never launched; Operations is faked."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tools import bm_sandbox_launch as L

PROFILE = L.REVIEWED_PROFILE
EXE = L.TARGET_EXE
PSHA = L._regular_file_sha(PROFILE)[0]


class FakeOps(L.Operations):
    def __init__(self, **kw):
        self.files = {PROFILE: (PSHA, 10), EXE: ('e' * 64, 10), L.SANDBOX_EXEC: ('s' * 64, 10)}
        self.stopped = True
        self.spawn_error = False
        self.pid = 4242
        self.exe = EXE
        self.argv_ = (EXE, '-p')
        self.sandbox = {4242: True}
        self.procs = []
        self.spawned = []
        self.exec_after = 0          # calls before the exec becomes visible
        self.__dict__.update(kw)

    def file_identity(self, path):
        return self.files.get(path)

    def preflight_stopped(self):
        if not self.stopped:
            raise RuntimeError('running')

    def spawn(self, argv):
        self.spawned.append(tuple(argv))
        if self.spawn_error:
            raise OSError('x')
        return self.pid

    def executable(self, pid):
        if self.exec_after > 0:
            self.exec_after -= 1
            return '/usr/bin/sandbox-exec'
        return self.exe

    def argv(self, pid):
        return self.argv_

    def sandboxed(self, pid):
        return self.sandbox.get(pid)

    def kodi_processes(self, root):
        return self.procs


ADM = {'kind': L.ADMISSION_KIND, 'verified_independently': True, 'profile_sha256': PSHA}


def readm(prior):
    return {'kind': L.RELAUNCH_KIND, 'verified_independently': True, 'profile_sha256': PSHA,
            'prior_launch_id': prior['launch_id']}


class LauncherTests(unittest.TestCase):
    def test_success_uses_exact_sandbox_exec_argv_and_records_identity(self):
        ops = FakeOps(procs=[(4300, '/x/helper')], sandbox={4242: True, 4300: True})
        r = L.launch(ops, ADM)
        self.assertEqual((r.status, r.code, r.pid), ('OK', 'OK', 4242))
        self.assertEqual(ops.spawned, [(L.SANDBOX_EXEC, '-f', PROFILE, EXE, '-p')])
        self.assertEqual(r.record['profile_sha256'], PSHA)
        self.assertTrue(r.record['sandbox_status_observed'])
        self.assertEqual(r.network_enforcement_demonstrated, 'NOT_ASSESSED')   # separate evidence
        self.assertEqual(r.record['processes'], [{'pid': 4300, 'executable': '/x/helper', 'sandboxed': True}])

    def test_missing_or_invalid_admission_refuses_without_spawn(self):
        for adm, code in ((None, 'ADMISSION_MISSING'), ({}, 'ADMISSION_INVALID'),
                          (dict(ADM, verified_independently=False), 'ADMISSION_INVALID'),
                          (dict(ADM, extra=1), 'ADMISSION_INVALID'),
                          (dict(ADM, kind='other'), 'ADMISSION_INVALID')):
            ops = FakeOps()
            r = L.launch(ops, adm)
            self.assertEqual((r.status, r.code), ('STOP', code))
            self.assertEqual(ops.spawned, [])

    def test_profile_missing_invalid_or_different_is_refused(self):
        ops = FakeOps(); del ops.files[PROFILE]
        self.assertEqual(L.launch(ops, ADM).code, 'PROFILE_INVALID')
        self.assertEqual(L.launch(FakeOps(), dict(ADM, profile_sha256='0' * 64)).code, 'PROFILE_MISMATCH')
        self.assertEqual(L.launch(FakeOps(), ADM, profile='relative.sb').code, 'PROFILE_INVALID')
        self.assertEqual(FakeOps().spawned, [])

    def test_wrong_target_or_missing_executables_are_refused(self):
        ops = FakeOps(); del ops.files[EXE]
        self.assertEqual(L.launch(ops, ADM).code, 'TARGET_INVALID')
        ops = FakeOps(); del ops.files[L.SANDBOX_EXEC]
        self.assertEqual(L.launch(ops, ADM).code, 'TARGET_INVALID')
        self.assertEqual(ops.spawned, [])
        self.assertEqual(L.TARGET_EXE, '/Applications/Kodi Build Manager Test.app/Contents/MacOS/Kodi')
        self.assertEqual(L.TARGET_ARGS, ('-p',))

    def test_running_or_inconclusive_state_refuses_without_spawn(self):
        ops = FakeOps(stopped=False)
        self.assertEqual(L.launch(ops, ADM).code, 'PREFLIGHT_FAILED')
        self.assertEqual(ops.spawned, [])

    def test_failed_spawn_is_a_stop(self):
        self.assertEqual(L.launch(FakeOps(spawn_error=True), ADM).code, 'SPAWN_FAILED')
        self.assertEqual(L.launch(FakeOps(pid=0), ADM).code, 'SPAWN_FAILED')

    def test_pid_executable_or_argv_mismatch_is_a_stop(self):
        self.assertEqual(L.launch(FakeOps(exe='/Applications/Kodi.app/Contents/MacOS/Kodi'), ADM).code,
                         'IDENTITY_MISMATCH')
        self.assertEqual(L.launch(FakeOps(argv_=(EXE,)), ADM).code, 'IDENTITY_MISMATCH')
        self.assertEqual(L.launch(FakeOps(argv_=(EXE, '-p', '--extra')), ADM).code, 'IDENTITY_MISMATCH')

    def test_exec_visibility_race_is_retried_but_bounded(self):
        self.assertEqual(L.launch(FakeOps(exec_after=3), ADM).status, 'OK')
        self.assertEqual(L.launch(FakeOps(exec_after=10 ** 6), ADM).code, 'IDENTITY_MISMATCH')

    def test_missing_or_failed_sandbox_verification_is_a_stop(self):
        self.assertEqual(L.launch(FakeOps(sandbox={}), ADM).code, 'SANDBOX_UNVERIFIED')
        self.assertEqual(L.launch(FakeOps(sandbox={4242: False}), ADM).code, 'SANDBOX_UNVERIFIED')

    def test_unsandboxed_or_unverifiable_child_is_a_stop_with_evidence(self):
        for state in (False, None):
            ops = FakeOps(procs=[(4300, '/x/helper')], sandbox={4242: True, 4300: state})
            r = L.launch(ops, ADM)
            self.assertEqual((r.status, r.code), ('STOP', 'UNSANDBOXED_PROCESS'))
            self.assertFalse(r.record['sandbox_status_observed'])
        ops = FakeOps(procs=[(4300, '?')], sandbox={4242: True, 4300: True})
        self.assertEqual(L.launch(ops, ADM).code, 'PROCESS_LISTING_FAILED')

    def test_listing_failure_is_a_stop(self):
        ops = FakeOps()
        ops.kodi_processes = lambda root: (_ for _ in ()).throw(RuntimeError('ps'))
        self.assertEqual(L.launch(ops, ADM).code, 'PROCESS_LISTING_FAILED')

    def test_no_unsandboxed_fallback_after_failure(self):
        ops = FakeOps(sandbox={})
        L.launch(ops, ADM)
        self.assertEqual(len(ops.spawned), 1)
        self.assertTrue(all(a[0] == L.SANDBOX_EXEC for a in ops.spawned))
        src = Path(L.__file__).read_text()
        self.assertNotIn('"/usr/bin/open"', src)

    def test_relaunch_requires_independent_admission_and_consistent_profile(self):
        first = L.launch(FakeOps(), ADM)
        prior = first.record
        self.assertEqual(L.launch(FakeOps(), ADM, prior_record=prior).code, 'RELAUNCH_NOT_ADMITTED')
        self.assertEqual(L.launch(FakeOps(), ADM, relaunch_admission=readm(prior)).code, 'RELAUNCH_NOT_ADMITTED')
        bad = dict(readm(prior), prior_launch_id='other')
        self.assertEqual(L.launch(FakeOps(), ADM, prior_record=prior, relaunch_admission=bad).code,
                         'RELAUNCH_NOT_ADMITTED')
        notind = dict(readm(prior), verified_independently=False)
        self.assertEqual(L.launch(FakeOps(), ADM, prior_record=prior, relaunch_admission=notind).code,
                         'RELAUNCH_NOT_ADMITTED')
        drift = dict(prior, profile_sha256='1' * 64)
        self.assertEqual(L.launch(FakeOps(), ADM, prior_record=drift, relaunch_admission=readm(prior)).code,
                         'RELAUNCH_PROFILE_MISMATCH')
        ok = L.launch(FakeOps(), ADM, prior_record=prior, relaunch_admission=readm(prior))
        self.assertEqual(ok.status, 'OK')
        running = FakeOps(stopped=False)
        self.assertEqual(L.launch(running, ADM, prior_record=prior, relaunch_admission=readm(prior)).code,
                         'PREFLIGHT_FAILED')

    def test_results_carry_only_fixed_codes(self):
        for code in ('ADMISSION_MISSING', 'SPAWN_FAILED', 'UNSANDBOXED_PROCESS'):
            self.assertIn(code, L.CODES)
        r = L.launch(FakeOps(sandbox={}), ADM)
        self.assertIn(r.code, L.CODES)
        self.assertNotIn('password', repr(r).lower())


@unittest.skipUnless(shutil.which('sandbox-exec') and sys.platform == 'darwin', 'macOS only')
class StatusProbeTests(unittest.TestCase):
    """The production sandbox-status probe on harmless NON-Kodi processes."""

    def test_status_distinguishes_sandboxed_and_plain_processes_and_children(self):
        ops = L.ProductionOperations()
        sleeper = 'import time; time.sleep(8)'
        sb = subprocess.Popen(['sandbox-exec', '-f', PROFILE, sys.executable, '-I', '-c', sleeper])
        plain = subprocess.Popen([sys.executable, '-I', '-c', sleeper])
        sh = subprocess.Popen(['sandbox-exec', '-f', PROFILE, '/bin/sh', '-c',
                               '%s -I -c "%s" & wait' % (sys.executable, sleeper)])
        try:
            time.sleep(1.5)
            self.assertIs(ops.sandboxed(sb.pid), True)
            self.assertIs(ops.sandboxed(plain.pid), False)
            kids = ops.descendants(sh.pid)
            self.assertTrue(kids)
            self.assertTrue(all(ops.sandboxed(k) is True for k in kids))
        finally:
            for p in (sb, plain, sh):
                p.kill(); p.wait()
            subprocess.run(['pkill', '-f', 'time.sleep\\(8\\)'])


if __name__ == '__main__':
    unittest.main()
