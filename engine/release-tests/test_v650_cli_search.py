# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Terminal recall on a 6.5 store is the same read-only API-2 search_memory.

Disposable fixtures only. The command needs no task, capture, form or write.
"""
import argparse
import os
import unittest
from test_v620_m1 import M1Fixture
import test_v620_m2_adapters_complete as adapter_cases


class CliSearchTests(M1Fixture):
    def run_search(self,f,query,**kw):
        h=adapter_cases.AdapterCompleteTests();self.addCleanup(h.doCleanups)
        args=argparse.Namespace(db_path=str(f.db),command='search',query=query,limit=kw.get('limit',5),direct_io=True)
        return h.adapter(f).legacy_dispatch(f.legacy,args)

    def test_terminal_search_inside_the_project_is_read_only_api2_search(self):
        f=self.fixture('local-direct');before=self.sqlstate(f)
        old=os.getcwd();os.chdir(f.root);self.addCleanup(os.chdir,old)
        out=self.run_search(f,'fixture')
        self.assertTrue(out['ok'],out);self.assertEqual(out['api_version'],2)
        self.assertIs(out['data']['read_only'],True);self.assertFalse(out['data']['mutation_ready'])
        self.assertEqual(out['data']['knowledge_kind'],'saved_knowledge')
        self.assertEqual(out['data']['scope']['worktree_id'],'WT-main')
        self.assertEqual(before,self.sqlstate(f))

    def test_single_worktree_project_searches_from_any_directory(self):
        f=self.fixture('local-direct');before=self.sqlstate(f)
        old=os.getcwd();os.chdir('/');self.addCleanup(os.chdir,old)
        out=self.run_search(f,'fixture')
        self.assertTrue(out['ok'],out);self.assertEqual(out['data']['scope']['worktree_id'],'WT-main')
        self.assertEqual(before,self.sqlstate(f))

if __name__=='__main__':unittest.main()
