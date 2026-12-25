# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Read-guard lifecycle regressions, run on both hook and MCP interpreters."""
import sqlite3
from types import SimpleNamespace
import unittest

from test_v620_m1 import M1Fixture


class ReadPhaseRuntimeTests(M1Fixture):
    def connection(self):
        f=self.fixture()
        class Connection(sqlite3.Connection):
            pass
        conn=sqlite3.connect(':memory:',factory=Connection)
        conn.row_factory=sqlite3.Row
        self.addCleanup(conn.close)
        conn.execute('CREATE TABLE evidence(value INTEGER)')
        conn.execute('INSERT INTO evidence VALUES (1)')
        conn.pm_read_phase_code=f.module.load_module('runtime_phase_fixture','memory_v62_phase.py')
        core=SimpleNamespace(remaining=lambda:None,_writer_protocol=2)
        return f.module,core,conn

    def test_successful_phase_restores_connection_and_expires_borrowed_view(self):
        module,core,conn=self.connection()
        with module.read_phase(core,conn) as view:
            self.assertEqual(view.execute('SELECT value FROM evidence').fetchone()['value'],1)
        with self.assertRaises(RuntimeError):
            view.execute('SELECT value FROM evidence')
        # The surrounding owner can continue its transaction after phase exit.
        conn.execute('UPDATE evidence SET value=2')
        self.assertEqual(conn.execute('SELECT value FROM evidence').fetchone()[0],2)
        with module.read_phase(core,conn) as next_view:
            self.assertEqual(next_view.execute('SELECT value FROM evidence').fetchone()['value'],2)

    def test_rejected_write_stays_rejected_and_next_phase_reinstalls_guard(self):
        module,core,conn=self.connection()
        with module.read_phase(core,conn) as view:
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute('UPDATE evidence SET value=2')
        self.assertEqual(conn.execute('SELECT value FROM evidence').fetchone()[0],1)
        with self.assertRaises(RuntimeError):
            view.execute('SELECT value FROM evidence')
        with module.read_phase(core,conn):
            with self.assertRaises(sqlite3.DatabaseError):
                conn.execute('DELETE FROM evidence')
        self.assertEqual(conn.execute('SELECT count(*) FROM evidence').fetchone()[0],1)


if __name__=='__main__':
    unittest.main()
