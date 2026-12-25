# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.0: the older suites assert that follow-up jobs stay queued after a save
(they were written before automatic housekeeping). They run with housekeeping
off; the 6.6.0 tests switch it on explicitly. run_acceptance_tests.py sets the
same default for unittest runs.

6.6.8 (F61): hooks and tool calls start background chores in a detached process;
no test may start one by accident (it would write into a store a test is about to
delete), so they are off here too. The 6.6.8 background tests switch them on."""
import os

os.environ.setdefault('PROJECT_MEMORY_HOUSEKEEPING', '0')
os.environ.setdefault('PROJECT_MEMORY_BACKGROUND', '0')
# 7.0.2: no test writes __pycache__ into the release tree (child processes inherit this), as
# run_acceptance_tests.py already sets for unittest runs; the package check refuses a tree with caches.
os.environ.setdefault('PYTHONDONTWRITEBYTECODE', '1')
