"""Offline tests for zee's Friday close. All quote values below are invented."""
import json
import io
import os
import subprocess
from contextlib import chdir, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import unittest
from unittest.mock import patch

import weekly_close


CONTRACT = json.loads(Path(__file__).with_name('contract.json').read_text(encoding='utf-8'))
CHINA = timezone(timedelta(hours=8))
OBSERVED = datetime(2026, 12, 4, 16, 0, tzinfo=CHINA)
SOURCES = ('sina', 'tencent')


def synthetic_bodies(changes=None, omit=None):
    """Encode seven invented OHLC/volume/amount rows in each provider's wire units."""
    changes = changes or {}
    omit = omit or set()
    bodies = {}
    for source in SOURCES:
        lines = []
        for index, stock in enumerate(CONTRACT['stocks']):
            if (source, index) in omit:
                continue
            code = stock['symbol']
            symbol = ('sh' if stock['exchange'] == 'XSHG' else 'sz') + code
            last = 1250 + index
            prices = (last, last - 10, last - 5, last + 100, last - 100)
            shares = 20000
            yuan = last * shares
            if source == 'sina':
                fields = [''] * 33
                fields[0] = stock['name']
                price_positions = (3, 2, 1, 4, 5)
                fields[8:10] = [str(shares), str(yuan)]
                fields[30:33] = ['2026-12-04', '15:30:00', '00']
                prefix, separator = 'var hq_str_', ','
            else:
                fields = [''] * 49
                fields[1:3] = [stock['name'], code]
                price_positions = (3, 4, 5, 33, 34)
                fields[6] = fields[36] = str(shares // 100)
                fields[37] = str(yuan // 10000)
                fields[30], fields[48] = '20261204153000', 'CNY'
                prefix, separator = 'v_', '~'
            for pos, price in zip(price_positions, prices):
                fields[pos] = str(price)
            for pos, value in changes.get((source, index), {}).items():
                fields[pos] = value
            lines.append(f'{prefix}{symbol}="{separator.join(fields)}";')
        bodies[source] = '\n'.join(lines).encode('gb18030')
    return bodies


class CloseTest(unittest.TestCase):
    def check(self, **kwargs):
        return weekly_close.check_close(CONTRACT, synthetic_bodies(**kwargs), OBSERVED)

    def test_complete_closed_batches_at_1530(self):
        self.assertIsNone(self.check())

    def test_each_raw_price_must_match_exactly(self):
        for pos, value in zip((3, 4, 5, 33, 34), (1250, 1240, 1245, 1350, 1150)):
            with self.subTest(field=pos), self.assertRaises(ValueError):
                self.check(changes={('tencent', 0): {pos: str(Decimal(value) + Decimal('0.001'))}})

    def test_absolute_share_and_yuan_bounds(self):
        for sign in (-1, 1):
            boundary = {8: str(20000 + sign * 100), 9: str(25000000 + sign * 10000)}
            with self.subTest(sign=sign, case='inclusive'):
                self.assertIsNone(self.check(changes={('sina', 0): boundary}))
            for field, outside in ((8, str(20000 + sign * 101)),
                                   (9, str(Decimal(25000000) + sign * Decimal('10000.01')))):
                with self.subTest(sign=sign, field=field), self.assertRaises(ValueError):
                    self.check(changes={('sina', 0): {**boundary, field: outside}})

    def test_preclose_update_from_either_source_refuses_batch(self):
        for source, fields in [('sina', {31: '15:29:59'}), ('tencent', {30: '20261204152959'})]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.check(changes={(source, 6): fields})

    def test_both_sources_agreeing_on_older_session_is_rejected(self):
        changes = {(source, i): ({30: '2026-12-03'} if source == 'sina' else {30: '20261203153000'})
                   for source in SOURCES for i in range(7)}
        with self.assertRaises(ValueError):
            self.check(changes=changes)

    def test_seven_distinct_identities_in_each_response(self):
        for source in SOURCES:
            with self.subTest(source=source, case='six'), self.assertRaises(ValueError):
                self.check(omit={(source, 6)})
            bodies = synthetic_bodies()
            lines = bodies[source].splitlines()
            bodies[source] = b'\n'.join(lines[:-1] + lines[:1])
            with self.subTest(source=source, case='repeated'), self.assertRaises(ValueError):
                weekly_close.check_close(CONTRACT, bodies, OBSERVED)
            bodies[source] = b''
            with self.subTest(source=source, case='empty'), self.assertRaises(ValueError):
                weekly_close.check_close(CONTRACT, bodies, OBSERVED)

    def test_session_states_use_beijing_time_and_certified_calendars(self):
        for dt, expected in [(OBSERVED.astimezone(timezone.utc), 'ready'),
                             (OBSERVED - timedelta(minutes=1), 'outside_window'),
                             (OBSERVED - timedelta(days=1), 'outside_window'),
                             (datetime(2026, 10, 2, 16, tzinfo=CHINA), 'holiday'),
                             (datetime(2027, 1, 4, 9, tzinfo=CHINA), 'calendar_unavailable')]:
            with self.subTest(observed=dt):
                self.assertEqual(weekly_close.session_state(CONTRACT, dt), expected)


class RunAdmissionTest(unittest.TestCase):
    def test_only_first_default_branch_live_attempt_may_fetch(self):
        env = dict(GITHUB_REPOSITORY=weekly_close.REPO, GITHUB_REF='refs/heads/main',
                   GITHUB_EVENT_NAME='schedule', GITHUB_RUN_ID='2', GITHUB_RUN_ATTEMPT='1')
        for overrides in ({'GITHUB_RUN_ATTEMPT': '2'}, {'GITHUB_REF': 'refs/heads/topic'},
                          {'GITHUB_EVENT_NAME': 'push'}, {'GITHUB_REPOSITORY': 'another/fork'}):
            with patch.dict(os.environ, env | overrides), patch.object(weekly_close, 'read_bounded') as read:
                self.assertFalse(weekly_close.eligible_run(CONTRACT, OBSERVED))
                read.assert_not_called()

    def test_recent_attempt_blocks_both_feeds_across_runners(self):
        env = dict(GITHUB_REPOSITORY=weekly_close.REPO, GITHUB_REF='refs/heads/main',
                   GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_RUN_ID='2', GITHUB_RUN_ATTEMPT='1')
        for age, allowed in ((299, False), (2399, False), (2401, True)):
            history = {'workflow_runs': [{'id': 1, 'status': 'completed',
                        'updated_at': (OBSERVED - timedelta(seconds=age)).isoformat()}]}
            with (patch.dict(os.environ, env),
                  patch.object(weekly_close, 'read_bounded', return_value=json.dumps(history).encode())):
                self.assertEqual(weekly_close.eligible_run(CONTRACT, OBSERVED), allowed)


class PublicOutputTest(unittest.TestCase):
    def run_offline(self, bodies, bad_source=None):
        """Exercise both CLI entry points without contacting either provider."""
        def private_worker(command, **options):
            source = command[-1]
            if source == bad_source:
                raise subprocess.TimeoutExpired(command, 1, output=b'private-timeout-payload-54321')
            self.assertEqual(options['stdout'], subprocess.DEVNULL)
            self.assertEqual(options['stderr'], subprocess.DEVNULL)
            with (chdir(options['cwd']), patch.dict(os.environ, options['env'], clear=True),
                  patch.object(weekly_close, 'read_bounded', return_value=bodies[source]),
                  redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
                code = weekly_close.main(command[-2:])
            if code:
                raise subprocess.CalledProcessError(code, command)
            return subprocess.CompletedProcess(command, code)

        output, errors = io.StringIO(), io.StringIO()
        with (patch.object(weekly_close, 'datetime', wraps=datetime) as clock,
              patch.object(weekly_close, 'eligible_run', return_value=True),
              patch.object(weekly_close.subprocess, 'run', side_effect=private_worker),
              redirect_stdout(output), redirect_stderr(errors)):
            clock.now.return_value = OBSERVED
            result = weekly_close.main([])
        return result, output.getvalue(), errors.getvalue()

    def test_verified_and_rejected_output_is_only_the_status(self):
        self.assertEqual(self.run_offline(synthetic_bodies()), (0, 'verified\n', ''))
        mismatched = synthetic_bodies(changes={('sina', 4): {2: '87777.77'}})
        self.assertEqual(self.run_offline(mismatched), (1, 'rejected\n', ''))

    def test_one_failed_provider_cannot_publish_a_result_or_raw_diagnostic(self):
        for source in SOURCES:
            with self.subTest(source=source):
                self.assertEqual(self.run_offline(synthetic_bodies(), bad_source=source),
                                 (1, source + '_unavailable\n', ''))


if __name__ == '__main__':
    unittest.main()
