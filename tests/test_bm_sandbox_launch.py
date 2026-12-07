"""Offline tests for the sandbox launcher. Kodi is never launched; Operations is faked."""
import hashlib
import inspect
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import bm_sandbox_launch as L

EXE = L.TARGET_EXE
POLICY = Path(L.REVIEWED_PROFILE).read_bytes()
PID = 4242
START = 'Mon Nov 24 10:00:00 2026'
EXE_ID = L.FileId('e' * 64, 10, 1, 2, 3)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeOps(L.Operations):
    def __init__(self, **kw):
        self.adm = L.Admission('profile-A', L.PINNED_POLICY_SHA256, EXE_ID.sha256)
        self.policy = POLICY
        self.ids = {EXE: EXE_ID, L.SANDBOX_EXEC: L.FileId('s' * 64, 1, 1, 1, 1)}
        self.stopped = True
        self.spawn_error = False
        self.exe = EXE
        self.argv_ = (EXE, '-p')
        self.start = {PID: START}
        self.sandbox = {PID: True, 4300: True}
        self.children = []                 # [(pid, exe, start)]
        self.spawned = []
        self.exec_after = 0
        self.root_in_census = True
        self.__dict__.update(kw)

    def admission(self, prior=None): return self.adm
    def read_policy(self): return self.policy
    def file_id(self, path): return self.ids.get(path)

    def preflight_stopped(self):
        if not self.stopped:
            raise RuntimeError('running')

    def spawn(self, argv):
        self.spawned.append(tuple(argv))
        if self.spawn_error:
            raise OSError('x')
        return PID

    def executable(self, pid):
        if pid != PID:
            return None
        if self.exec_after > 0:
            self.exec_after -= 1
            return '/usr/bin/sandbox-exec'
        return self.exe

    def argv(self, pid): return self.argv_
    def start_time(self, pid): return self.start.get(pid)
    def sandboxed(self, pid): return self.sandbox.get(pid)

    def census(self, root):
        base = [(PID, self.exe, self.start.get(PID, START))] if self.root_in_census else []
        return base + list(self.children)


def go(ops, **kw):
    c = Clock()
    return L.launch(ops, clock=c, sleep=c.sleep, **kw)


class AdmissionTests(unittest.TestCase):
    def test_production_refuses_without_trusted_verifier_and_never_spawns(self):
        from tools import bm_redlight_admission as bridge
        with patch.object(subprocess, 'Popen') as popen, \
                patch.object(bridge, 'production_isolation', side_effect=RuntimeError('no real profile access')):
            r = L.launch(L.ProductionOperations('a' * 32, 'uuid'))
        self.assertEqual((r.status, r.code), ('STOP', 'ADMISSION_UNAVAILABLE'))
        popen.assert_not_called()

    def test_caller_cannot_supply_admission_or_policy_or_profile(self):
        params = inspect.signature(L.launch).parameters
        self.assertEqual(set(params), {'ops', 'prior', 'clock', 'sleep'})
        with self.assertRaises(TypeError):
            L.launch(FakeOps(), {'verified_independently': True})
        with self.assertRaises(TypeError):
            L.launch(FakeOps(), admission={}, profile='/tmp/x.sb')

    def test_admission_must_match_pinned_policy_and_measured_executable(self):
        self.assertEqual(go(FakeOps(adm=None)).code, 'ADMISSION_UNAVAILABLE')
        self.assertEqual(go(FakeOps(adm={'verified': True})).code, 'ADMISSION_UNAVAILABLE')
        self.assertEqual(go(FakeOps(adm=L.Admission('p', '0' * 64, EXE_ID.sha256))).code, 'ADMISSION_MISMATCH')
        self.assertEqual(go(FakeOps(adm=L.Admission('p', L.PINNED_POLICY_SHA256, '1' * 64))).code,
                         'ADMISSION_MISMATCH')

    def test_unissued_prior_is_refused_before_the_verifier_is_consulted(self):
        class Spy(FakeOps):
            consulted = False

            def admission(self, prior=None):
                Spy.consulted = True
                return self.adm
        r = go(Spy(), prior=L.LaunchRecord(profile_identity='x', executable_sha256='y'))
        self.assertEqual(r.code, 'RELAUNCH_NOT_ADMITTED')
        self.assertFalse(Spy.consulted)

    def test_relaunch_needs_a_record_this_module_issued_with_matching_continuity(self):
        first = go(FakeOps())
        self.assertEqual(first.status, 'OK')
        for forged in ({'pid': 1}, L.LaunchRecord(profile_identity='profile-A', executable_sha256=EXE_ID.sha256)):
            ops = FakeOps()
            self.assertEqual(go(ops, prior=forged).code, 'RELAUNCH_NOT_ADMITTED')
            self.assertEqual(ops.spawned, [])
        self.assertEqual(go(FakeOps(adm=L.Admission('profile-B', L.PINNED_POLICY_SHA256, EXE_ID.sha256)),
                            prior=first.record).code, 'RELAUNCH_PROFILE_MISMATCH')
        self.assertEqual(go(FakeOps(stopped=False), prior=first.record).code, 'PREFLIGHT_FAILED')
        self.assertEqual(go(FakeOps(), prior=first.record).status, 'OK')


class PolicyAndExecutableTests(unittest.TestCase):
    def test_pinned_digest_is_the_reviewed_policy(self):
        self.assertEqual(hashlib.sha256(POLICY).hexdigest(), L.PINNED_POLICY_SHA256)

    def test_spawn_consumes_the_verified_bytes_not_a_path(self):
        ops = FakeOps()
        go(ops)
        self.assertEqual(ops.spawned, [(L.SANDBOX_EXEC, '-p', POLICY.decode(), EXE, '-p')])
        self.assertNotIn('-f', ops.spawned[0])

    def test_substituted_policy_is_refused_before_spawn(self):
        ops = FakeOps(policy=POLICY.replace(b'(deny network-outbound)', b'(allow network-outbound)'))
        self.assertEqual(go(ops).code, 'POLICY_INVALID')
        self.assertEqual(go(FakeOps(policy=None)).code, 'POLICY_INVALID')
        self.assertEqual(ops.spawned, [])

    def test_missing_target_or_sandbox_exec_refuses(self):
        ops = FakeOps(); del ops.ids[EXE]
        self.assertEqual(go(ops).code, 'TARGET_INVALID')
        ops = FakeOps(); del ops.ids[L.SANDBOX_EXEC]
        self.assertEqual(go(ops).code, 'TARGET_INVALID')
        self.assertEqual(L.TARGET_EXE, '/Applications/Kodi Build Manager Test.app/Contents/MacOS/Kodi')
        self.assertEqual(L.TARGET_ARGS, ('-p',))

    def test_executable_swapped_during_launch_is_detected_not_prevented(self):
        ops = FakeOps()
        calls = []
        real = ops.file_id

        def changing(path):
            if path == EXE:
                calls.append(1)
                return EXE_ID if len(calls) == 1 else L.FileId('e' * 64, 10, 1, 99, 3)
            return real(path)
        ops.file_id = changing
        self.assertEqual(go(ops).code, 'IDENTITY_MISMATCH')

    def test_running_executable_mismatch_is_a_stop(self):
        for kw in (dict(exe='/Applications/Kodi.app/Contents/MacOS/Kodi'), dict(argv_=(EXE,)),
                   dict(argv_=(EXE, '-p', '--x'))):
            self.assertEqual(go(FakeOps(**kw)).code, 'IDENTITY_MISMATCH')


class ProcessIdentityTests(unittest.TestCase):
    def test_root_disappearing_during_enumeration_is_not_ok(self):
        class Vanish(FakeOps):
            def census(self, root):
                self.exe = None
                self.start = {}
                return []
        r = go(Vanish())
        self.assertEqual(r.status, 'STOP')

    def test_root_missing_from_census_or_duplicated_is_a_stop(self):
        self.assertEqual(go(FakeOps(root_in_census=False)).code, 'ROOT_MISSING')
        dup = FakeOps(children=[(PID, EXE, START)])
        self.assertEqual(go(dup).code, 'ROOT_MISSING')

    def test_pid_reuse_or_changed_start_time_is_a_stop(self):
        class Reuse(FakeOps):
            def start_time(self, pid):
                self.n = getattr(self, 'n', 0) + 1
                return START if self.n <= 2 else 'Mon Nov 24 10:00:09 2026'
        self.assertEqual(go(Reuse()).status, 'STOP')

    def test_child_vanishing_or_changing_during_checks_is_a_stop(self):
        ops = FakeOps(children=[(4300, '/x/helper', 'Mon Nov 24 10:00:01 2026')])
        ops.start[4300] = 'Mon Nov 24 10:00:05 2026'          # census says one identity, process another
        self.assertEqual(go(ops).code, 'IDENTITY_MISMATCH')
        ops = FakeOps(children=[(4300, '/x/helper', 'S')])
        ops.start[4300] = None
        self.assertEqual(go(ops).code, 'IDENTITY_MISMATCH')

    def test_census_changing_between_looks_is_a_stop(self):
        class Grow(FakeOps):
            def census(self, root):
                self.n = getattr(self, 'n', 0) + 1
                extra = [(4300 + self.n, '/x/h', 'S')]
                for p in (4301, 4302, 4303):
                    self.sandbox[p] = True; self.start[p] = 'S'
                return super().census(root) + (extra if self.n % 2 == 0 else [])
        self.assertEqual(go(Grow()).status, 'STOP')

    def test_census_is_bounded(self):
        kids = [(5000 + i, '/x/h', 'S') for i in range(L.MAX_CENSUS + 1)]
        self.assertEqual(go(FakeOps(children=kids)).code, 'CENSUS_TOO_LARGE')

    def test_missing_failed_or_unverifiable_sandbox_status_is_a_stop(self):
        self.assertEqual(go(FakeOps(sandbox={})).code, 'SANDBOX_UNVERIFIED')
        self.assertEqual(go(FakeOps(sandbox={PID: False})).code, 'SANDBOX_UNVERIFIED')
        for state in (False, None):
            ops = FakeOps(children=[(4300, '/x/helper', 'S')], sandbox={PID: True, 4300: state})
            ops.start[4300] = 'S'
            r = go(ops)
            self.assertEqual((r.status, r.code), ('STOP', 'UNSANDBOXED_PROCESS'))
            self.assertFalse(r.record.sandbox_status_observed)
        ops = FakeOps(children=[(4300, '?', 'S')]); ops.start[4300] = 'S'
        self.assertEqual(go(ops).code, 'PROCESS_LISTING_FAILED')

    def test_listing_failure_and_preflight_and_spawn_failures_are_stops(self):
        ops = FakeOps(); ops.census = lambda root: (_ for _ in ()).throw(RuntimeError('ps'))
        self.assertEqual(go(ops).code, 'PROCESS_LISTING_FAILED')
        self.assertEqual(go(FakeOps(stopped=False)).code, 'PREFLIGHT_FAILED')
        self.assertEqual(go(FakeOps(spawn_error=True)).code, 'SPAWN_FAILED')
        self.assertEqual(go(FakeOps(start={})).code, 'SPAWN_FAILED')

    def test_success_records_stable_identity_and_leaves_enforcement_unassessed(self):
        ops = FakeOps(children=[(4300, '/x/helper', 'S')]); ops.start[4300] = 'S'
        r = go(ops)
        self.assertEqual((r.status, r.code), ('OK', 'OK'))
        self.assertEqual(r.network_enforcement_demonstrated, 'NOT_ASSESSED')
        self.assertEqual(r.record.start, START)
        self.assertIn((PID, EXE, START), r.record.processes)
        self.assertEqual(len(ops.spawned), 1)


class Scripted(FakeOps):
    """Census behaviour per call: 'ok', 'raise', 'child' (with a helper), 'malformed'. Records call times."""
    HELPER = (4300, '/x/helper', 'S')

    def __init__(self, clock, script, default='ok', **kw):
        super().__init__(**kw)
        self.clock, self.script, self.default, self.calls, self.failed_at = clock, list(script), default, 0, []
        self.start[4300] = 'S'

    def census(self, root):
        self.calls += 1
        step = self.script.pop(0) if self.script else self.default
        if callable(step):
            step = step(self)
        if step == 'raise':
            self.failed_at.append(self.clock.t)
            raise RuntimeError('ps')
        if step == 'malformed':
            self.failed_at.append(self.clock.t)
            return super().census(root) + [(4301, '?', 'S')]
        if step == 'child':
            return super().census(root) + [self.HELPER]
        return super().census(root)


def run_scripted(script, default='ok', **kw):
    c = Clock()
    ops = Scripted(c, script, default, **kw)
    issued = len(L._ISSUED)
    r = L.launch(ops, clock=c, sleep=c.sleep)
    return r, ops, c, len(L._ISSUED) - issued


class TransientListingRecoveryTests(unittest.TestCase):
    def assertRecovered(self, r, ops, c, issued):
        self.assertEqual((r.status, r.code), ('OK', 'OK'))
        self.assertEqual(len(ops.spawned), 1)
        self.assertEqual(issued, 1)
        self.assertTrue(ops.failed_at)
        # a fresh, uninterrupted window after the LAST failure
        self.assertGreaterEqual(c.t - ops.failed_at[-1], L.MIN_STABLE_SECONDS)

    def test_first_census_call_failing_once_recovers_with_one_spawn_and_one_record(self):
        self.assertRecovered(*run_scripted(['raise']))

    def test_second_census_read_failing_once_recovers(self):
        self.assertRecovered(*run_scripted(['ok', 'raise']))

    def test_census_changing_during_child_startup_recovers_once_stable(self):
        r, ops, c, issued = run_scripted(['ok', 'child'], default='child')    # looks disagree, then settle
        self.assertEqual((r.status, r.code, issued, len(ops.spawned)), ('OK', 'OK', 1, 1))
        self.assertIn(Scripted.HELPER[0], [x[0] for x in r.record.processes])
        self.assertGreaterEqual(c.t, L.MIN_STABLE_SECONDS)

    def test_malformed_child_entry_that_becomes_readable_recovers(self):
        self.assertRecovered(*run_scripted(['malformed', 'malformed'], default='child'))

    def test_a_failure_just_before_the_window_closes_restarts_the_whole_window(self):
        # stable for ~1.75 s, one failure, then stable again: OK only after a fresh full window
        script = ['ok'] * 7 + ['raise']          # two census reads per look: 3.5 looks stable
        r, ops, c, issued = run_scripted(script)
        self.assertRecovered(r, ops, c, issued)
        self.assertGreaterEqual(c.t, ops.failed_at[0] + L.MIN_STABLE_SECONDS)

    def test_failures_more_frequent_than_the_window_never_pass(self):
        def flaky(ops):
            return 'raise' if ops.calls % 5 == 0 else 'ok'
        r, ops, c, issued = run_scripted([], default=flaky)
        self.assertEqual(r.status, 'STOP')
        self.assertIn(r.code, ('PROCESS_LISTING_FAILED', 'VERIFY_TIMEOUT'))
        self.assertEqual((len(ops.spawned), issued), (1, 0))
        self.assertGreaterEqual(c.t, L.VERIFY_DEADLINE_SECONDS)

    def test_repeated_listing_failures_exhaust_the_deadline_without_a_record(self):
        r, ops, c, issued = run_scripted([], default='raise')
        self.assertEqual((r.status, r.code), ('STOP', 'PROCESS_LISTING_FAILED'))
        self.assertEqual((len(ops.spawned), issued), (1, 0))
        self.assertGreaterEqual(c.t, L.VERIFY_DEADLINE_SECONDS)
        self.assertFalse(r.record.sandbox_status_observed)

    def test_a_never_stabilizing_or_oscillating_census_stops(self):
        r, ops, c, issued = run_scripted([], default=lambda o: 'child' if o.calls % 3 else 'ok')
        self.assertEqual(r.status, 'STOP')
        self.assertEqual((len(ops.spawned), issued), (1, 0))

    def test_substantive_failures_after_a_transient_one_are_not_retried(self):
        def flip(attr, value):
            def step(ops):
                setattr(ops, attr, value)
                return 'ok'
            return step
        cases = {
            'start time changes': (['raise', flip('start', {PID: 'Tue Nov 25 10:00:00 2026'})], 'IDENTITY_MISMATCH'),
            'root vanishes': (['raise', flip('root_in_census', False)], 'ROOT_MISSING'),
            'sandbox lost': (['raise', flip('sandbox', {PID: False})], 'SANDBOX_UNVERIFIED'),
            'sandbox unknown': (['raise', flip('sandbox', {})], 'SANDBOX_UNVERIFIED'),
            'oversized census': (['raise', flip('children', [(5000 + i, '/x/h', 'S') for i in range(L.MAX_CENSUS + 1)])],
                                 'CENSUS_TOO_LARGE'),
        }
        for label, (script, code) in cases.items():
            with self.subTest(label):
                r, ops, c, issued = run_scripted(script)
                self.assertEqual((r.status, r.code), ('STOP', code))
                self.assertEqual((len(ops.spawned), issued), (1, 0))
                self.assertLess(c.t, L.VERIFY_DEADLINE_SECONDS)          # refused at once, not retried to the deadline

    def test_unsandboxed_child_after_a_transient_failure_refuses(self):
        r, ops, c, issued = run_scripted(['raise'], default='child', sandbox={PID: True, 4300: False})
        self.assertEqual((r.status, r.code, issued), ('STOP', 'UNSANDBOXED_PROCESS', 0))

    def test_wrong_executable_or_argv_after_a_successful_look_is_not_retried(self):
        class Swap(Scripted):
            def argv(self, pid):
                return (EXE, '-p') if self.calls < 2 else (EXE, '-p', '--other')
        c = Clock()
        ops = Swap(c, [], 'ok')
        r = L.launch(ops, clock=c, sleep=c.sleep)
        self.assertEqual((r.status, r.code), ('STOP', 'IDENTITY_MISMATCH'))
        self.assertEqual(len(ops.spawned), 1)

    def test_wrong_program_is_never_retried_after_a_listing_recovery(self):
        class Wrong(Scripted):
            def executable(self, pid):
                return '/usr/bin/sandbox-exec' if self.calls >= 2 else self.exe
        c = Clock()
        ops = Wrong(c, ['ok', 'raise'], 'ok')
        r = L.launch(ops, clock=c, sleep=c.sleep)
        self.assertEqual(r.status, 'STOP')
        self.assertNotEqual(r.code, 'OK')
        self.assertEqual(len(ops.spawned), 1)

    def test_pins_and_admission_are_unchanged_by_the_recovery_path(self):
        self.assertEqual(go(FakeOps(policy=b'x')).code, 'POLICY_INVALID')
        self.assertEqual(go(FakeOps(adm=L.Admission('p', L.PINNED_POLICY_SHA256, '1' * 64))).code, 'ADMISSION_MISMATCH')

    def test_a_stop_result_cannot_authorize_a_relaunch_and_a_fabricated_record_stays_invalid(self):
        r, ops, c, issued = run_scripted([], default='raise')
        self.assertEqual(r.status, 'STOP')
        again = go(FakeOps(), prior=r.record)
        self.assertEqual((again.status, again.code), ('STOP', 'RELAUNCH_NOT_ADMITTED'))
        fake = L.LaunchRecord(pid=PID, start=START, executable=EXE, executable_sha256=EXE_ID.sha256,
                              policy_sha256=L.PINNED_POLICY_SHA256, profile_identity='profile-A')
        self.assertEqual(go(FakeOps(), prior=fake).code, 'RELAUNCH_NOT_ADMITTED')

    def test_success_after_recovery_is_a_genuine_issued_record_usable_for_relaunch(self):
        r, ops, c, issued = run_scripted(['raise'])
        self.assertEqual(issued, 1)
        again = go(FakeOps(), prior=r.record)
        self.assertEqual((again.status, again.code), ('OK', 'OK'))


class Timed(FakeOps):
    """Observation time is spent INSIDE the fake operations (not only by sleep). Listing fails before ``ok_from``;
    ``costs`` maps an observation's start time to seconds its root sandbox check takes."""

    def __init__(self, clock, ok_from=0.0, costs=None, **kw):
        super().__init__(**kw)
        self.clock, self.ok_from, self.costs = clock, ok_from, dict(costs or {})
        self.starts, self._cost = [], 0.0

    def argv(self, pid):                                    # exactly once per observation
        self.starts.append(round(self.clock.t, 4))
        self._cost = self.costs.get(self.starts[-1], 0.0)
        return super().argv(pid)

    def census(self, root):
        if self.clock.t < self.ok_from:
            self.clock.t += 0.0
            raise RuntimeError('ps')
        return super().census(root)

    def sandboxed(self, pid):
        if pid == PID and self._cost:
            self.clock.t += self._cost                       # a time-consuming operation inside the observation
            self._cost = 0.0
        return super().sandboxed(pid)


def run_timed(**kw):
    c = Clock()
    ops = Timed(c, **kw)
    issued = len(L._ISSUED)
    r = L.launch(ops, clock=c, sleep=c.sleep)
    return r, ops, c, len(L._ISSUED) - issued


class DeadlineTests(unittest.TestCase):
    """The absolute 15 s deadline bounds the whole verification, including the duration of one observation."""

    def test_final_observation_finishing_after_the_deadline_is_a_stop_without_a_record(self):
        # listing fails until 13.00; stable from 13.00; the 14.75 look spends 0.50 s and ends at 15.25
        r, ops, c, issued = run_timed(ok_from=13.0, costs={14.75: 0.5})
        self.assertEqual((r.status, issued, len(ops.spawned)), ('STOP', 0, 1))
        self.assertEqual(r.code, 'VERIFY_TIMEOUT')
        self.assertGreater(c.t, L.VERIFY_DEADLINE_SECONDS)

    def test_a_complete_stable_window_finishing_exactly_at_the_deadline_is_ok(self):
        r, ops, c, issued = run_timed(ok_from=13.0, costs={14.75: 0.25})
        self.assertEqual((r.status, r.code, issued, len(ops.spawned)), ('OK', 'OK', 1, 1))
        self.assertEqual(c.t, L.VERIFY_DEADLINE_SECONDS)
        self.assertGreaterEqual(c.t - 13.0, L.MIN_STABLE_SECONDS)

    def test_just_before_exactly_and_just_after_the_deadline(self):
        # the first valid look ends at 12.99 / 13.00 / 13.01, the last ends 2 s later at 14.99 / 15.00 / 15.01
        cases = {'just before': (12.75, 0.24, 14.99, 'OK'), 'exactly': (13.0, 0.0, 15.0, 'OK'),
                 'just after': (12.75, 0.26, 15.01, 'STOP')}
        for label, (first_start, first_cost, last_end, want) in cases.items():
            with self.subTest(label):
                end_first = first_start + first_cost
                costs = {round(first_start, 4): first_cost}
                last_start = round(end_first + 0.25 * round((last_end - 0.25 - end_first) / 0.25), 4)
                costs[last_start] = round(last_end - last_start, 4)
                r, ops, c, issued = run_timed(ok_from=first_start, costs=costs)
                self.assertEqual(r.status, want if want == 'OK' else 'STOP')
                self.assertEqual((issued, len(ops.spawned)), (1 if want == 'OK' else 0, 1))
                if want == 'OK':
                    self.assertLessEqual(c.t, L.VERIFY_DEADLINE_SECONDS)

    def test_no_observation_begins_once_the_deadline_has_been_reached(self):
        class Slow(Timed):
            def census(self, root):
                self.clock.t += 0.6                          # every look is slow and fails
                raise RuntimeError('ps')
        c = Clock()
        ops = Slow(c)
        r = L.launch(ops, clock=c, sleep=c.sleep)
        self.assertEqual((r.status, r.code), ('STOP', 'PROCESS_LISTING_FAILED'))
        self.assertTrue(all(t < L.VERIFY_DEADLINE_SECONDS for t in ops.starts), ops.starts)
        self.assertEqual(len(ops.spawned), 1)

    def test_a_sleep_that_crosses_the_deadline_is_not_followed_by_another_look(self):
        c = Clock()
        ops = Timed(c, ok_from=10 ** 6)                      # always failing
        r = L.launch(ops, clock=c, sleep=lambda s: setattr(c, 't', c.t + 4.9))    # coarse sleeps
        self.assertEqual(r.status, 'STOP')
        self.assertTrue(all(t < L.VERIFY_DEADLINE_SECONDS for t in ops.starts), ops.starts)

    def test_failure_followed_by_a_valid_look_that_crosses_the_deadline_is_a_stop(self):
        r, ops, c, issued = run_timed(ok_from=14.5, costs={14.5: 0.75})
        self.assertEqual((r.status, issued), ('STOP', 0))

    def test_an_incomplete_stable_window_at_the_deadline_is_a_stop(self):
        r, ops, c, issued = run_timed(ok_from=14.0)
        self.assertEqual((r.status, issued, len(ops.spawned)), ('STOP', 0, 1))

    def test_hard_failures_near_the_deadline_keep_their_immediate_codes(self):
        r, ops, c, issued = run_timed(ok_from=13.0, sandbox={PID: False})
        self.assertEqual((r.status, r.code, issued), ('STOP', 'SANDBOX_UNVERIFIED', 0))
        ops = Timed(Clock(), ok_from=14.0, children=[(4300, '/x/h', 'S')], sandbox={PID: True, 4300: False})
        ops.start[4300] = 'S'
        c = ops.clock
        r = L.launch(ops, clock=c, sleep=c.sleep)
        self.assertEqual((r.status, r.code), ('STOP', 'UNSANDBOXED_PROCESS'))

    def test_failure_resets_the_window_and_normal_recovery_is_still_ok(self):
        r, ops, c, issued = run_timed(ok_from=11.0)
        self.assertEqual((r.status, issued), ('OK', 1))
        self.assertGreaterEqual(c.t - 11.0, L.MIN_STABLE_SECONDS)
        self.assertLess(c.t, L.VERIFY_DEADLINE_SECONDS)

    def test_stop_record_cannot_authorize_relaunch_but_the_exact_boundary_record_can(self):
        stop, *_ = run_timed(ok_from=13.0, costs={14.75: 0.5})
        self.assertEqual(go(FakeOps(), prior=stop.record).code, 'RELAUNCH_NOT_ADMITTED')
        ok, *_ = run_timed(ok_from=13.0, costs={14.75: 0.25})
        self.assertEqual(go(FakeOps(), prior=ok.record).status, 'OK')


class TimingTests(unittest.TestCase):
    def test_success_requires_a_real_stable_window(self):
        c = Clock()
        r = L.launch(FakeOps(), clock=c, sleep=c.sleep)
        self.assertEqual(r.status, 'OK')
        self.assertGreaterEqual(c.t, L.MIN_STABLE_SECONDS)

    def test_fast_burst_without_elapsed_time_does_not_pass(self):
        c = Clock()
        r = L.launch(FakeOps(), clock=c, sleep=lambda s: None)   # time never advances
        self.assertEqual((r.status, r.code), ('STOP', 'VERIFY_TIMEOUT'))

    def test_exec_visibility_is_retried_only_within_the_deadline(self):
        self.assertEqual(go(FakeOps(exec_after=3)).status, 'OK')
        self.assertEqual(go(FakeOps(exec_after=10 ** 6)).code, 'IDENTITY_MISMATCH')

    def test_production_defaults_are_real_monotonic_time_and_sleep(self):
        d = inspect.signature(L.launch).parameters
        self.assertIs(d['clock'].default, time.monotonic)
        self.assertIs(d['sleep'].default, time.sleep)
        self.assertGreaterEqual(L.VERIFY_DEADLINE_SECONDS, L.MIN_STABLE_SECONDS * 2)

    def test_no_launch_services_or_unsandboxed_fallback_exists(self):
        ops = FakeOps(sandbox={})
        go(ops)
        self.assertTrue(all(a[0] == L.SANDBOX_EXEC and a[3] == EXE for a in ops.spawned))
        self.assertNotIn('/usr/bin/open', Path(L.__file__).read_text())


@unittest.skipUnless(shutil.which('sandbox-exec') and sys.platform == 'darwin', 'macOS only')
class StatusProbeTests(unittest.TestCase):
    """Production observation helpers on harmless NON-Kodi processes we own exclusively."""

    def setUp(self):
        self.owned = []
        self.addCleanup(self.cleanup)

    def spawn(self, argv):
        p = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.owned.append(p)                       # registered before anything else can fail
        return p

    def cleanup(self):
        for p in self.owned:
            try:
                pgid = os.getpgid(p.pid)
                if pgid == p.pid and pgid != os.getpgrp():    # only a group this test created
                    os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            p.wait()

    def test_status_start_time_and_descendants_on_owned_processes(self):
        ops = L.ProductionOperations('a' * 32, 'uuid')
        sleeper = 'import time; time.sleep(30)'
        sb = self.spawn(['sandbox-exec', '-p', POLICY.decode(), sys.executable, '-I', '-c', sleeper])
        plain = self.spawn([sys.executable, '-I', '-c', sleeper])
        sh = self.spawn(['sandbox-exec', '-p', POLICY.decode(), '/bin/sh', '-c',
                         '%s -I -c "%s" & wait' % (sys.executable, sleeper)])
        time.sleep(1.5)
        self.assertIs(ops.sandboxed(sb.pid), True)
        self.assertIs(ops.sandboxed(plain.pid), False)
        self.assertTrue(ops.start_time(sb.pid))
        kids = ops.descendants(sh.pid)
        self.assertTrue(kids)
        self.assertTrue(all(ops.sandboxed(k) is True for k in kids))

    def test_cleanup_signals_only_owned_groups(self):
        bystander = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)'])
        try:
            self.spawn([sys.executable, '-I', '-c', 'pass'])
            self.cleanup()
            self.assertIsNone(bystander.poll())
        finally:
            bystander.kill(); bystander.wait()


if __name__ == '__main__':
    unittest.main()
