# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""8.0.0: a rule that accepts only the release versions it knows must know this release.

Twice a new first number stopped such a rule (7.0.0, then 8.0.0): the adapter activation record's version rule
accepted 6.5 to 7.x, so every adapter update and repair of an 8.0.0 release was refused with "Invalid adapter release
version". The rule stays a rule (a version it does not know is still refused); this release's own version is held
against it here, so the next first number fails in one named test.
"""
import re
import sys
import unittest
import uuid

from test_v620_m1 import SCRIPTS

sys.path.insert(0, str(SCRIPTS))
import memory_v65_adapter_state as state  # noqa: E402

VERSION = re.search(r"^VERSION\s*=\s*'([0-9]+\.[0-9]+\.[0-9]+)'", (SCRIPTS / 'memory_v62.py').read_text(encoding='utf-8'),
                    re.M).group(1)


def record(release_version, kind='project'):
    host = sorted(state.PROJECT_FILES)[0]
    return {'format': 1, 'kind': kind, 'phase': 'ready', 'operation_id': str(uuid.uuid4()), 'hosts': {host: {
        'generation': str(uuid.uuid4()), 'release_version': release_version, 'adapter_version': '1',
        'files': {state.main_path(kind, host): '0' * 64}}}}


class AdapterVersionRuleTests(unittest.TestCase):
    def test_an_activation_recorded_under_this_release_is_readable(self):
        state.validate(record(VERSION + '-adapter.1'), 'project')

    def test_activations_of_earlier_releases_stay_readable(self):
        for earlier in ('6.5.8', '6.7.5', '7.0.0', '7.8.0', '7.12.3'):
            with self.subTest(earlier):
                state.validate(record(earlier + '-adapter.1'), 'project')

    def test_a_version_the_rule_does_not_know_is_still_refused(self):
        first = int(VERSION.split('.')[0])
        for unknown in (f'{first + 1}.0.0-adapter.1', '6.4.2-adapter.1', VERSION, VERSION + '-', 'x' + VERSION + '-adapter.1'):
            with self.subTest(unknown):
                with self.assertRaisesRegex(ValueError, 'Invalid adapter release version'):
                    state.validate(record(unknown), 'project')


if __name__ == '__main__':
    unittest.main()
