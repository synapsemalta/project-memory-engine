# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""Installer admission precedes all project initialization and database reads."""
from pathlib import Path
from unittest import mock
import pytest
import activate


@pytest.mark.parametrize('existing',[False,True])
def test_remote_storage_refuses_before_loading_core_or_changing_files(tmp_path,existing,package):
    root=tmp_path.resolve();memory=root/'project_memory'
    if existing:
        memory.mkdir();(memory/'precious.txt').write_bytes(b'keep')
    before={p.relative_to(root):p.read_bytes() for p in root.rglob('*') if p.is_file()}
    with mock.patch('pmsetup.memory_v65_storage.assert_local_storage',side_effect=OSError('fixture FUSE')):
        with mock.patch.object(activate,'core_for',side_effect=AssertionError('no core before admission')):
            with pytest.raises(OSError,match='FUSE'):
                activate.activate(package,root,Path('/unused-python'),'codex',apply=True,quiesced=True)
    assert before=={p.relative_to(root):p.read_bytes() for p in root.rglob('*') if p.is_file()}
    assert memory.exists()==existing
