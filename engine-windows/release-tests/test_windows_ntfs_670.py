# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.7.0 Windows build 2: native NTFS cases for W23, W25 and W25b. Windows only.

Disposable folders the test user owns; permissions are changed only with icacls on those
folders. A random S-1-5-21-a-b-c-d SID stands in for Codex's per-workspace capability SID
(Windows shows such SIDs as "Account Unknown"), listed in a disposable CODEX_HOME\\cap_sid
exactly as Codex records it.
"""
import importlib.util
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'


def load_backend():
    spec = importlib.util.spec_from_file_location('windows_670_case', SCRIPTS / 'memory_v62_fs.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GRANT = r"""
$item = Get-Item -LiteralPath $env:PM_ACL_PATH -Force
$acl = $item.GetAccessControl('Access')
$sid = New-Object System.Security.Principal.SecurityIdentifier $env:PM_ACL_SID
$flags = [System.Security.AccessControl.InheritanceFlags]$env:PM_ACL_INHERIT
$rule = New-Object System.Security.AccessControl.FileSystemAccessRule($sid, 'Modify', $flags, 'None', 'Allow')
$acl.AddAccessRule($rule)
$item.SetAccessControl($acl)
"""


def grant(path, sid, inherit):
    """Add an explicit Modify grant for a SID Windows cannot name. icacls refuses such SIDs
    (a hosted test run), so this uses .NET's SecurityIdentifier through Windows PowerShell."""
    flags = 'ContainerInherit, ObjectInherit' if inherit else 'None'
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', GRANT],
                            capture_output=True, text=True, timeout=60,
                            env={**os.environ, 'PM_ACL_PATH': str(path), 'PM_ACL_SID': sid, 'PM_ACL_INHERIT': flags})
    if result.returncode:
        raise AssertionError('grant failed: ' + result.stdout + result.stderr)


def listing(path):
    return subprocess.run(['icacls', str(path)], capture_output=True, text=True).stdout


class WindowsStorage670Tests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.name, 'nt', 'Native Windows is mandatory; never skip this gate.')
        self.fs = load_backend()
        self.fs.reset_codex_principals_admitted()
        self.root = self.fs.private_directory(Path(tempfile.mkdtemp(prefix='w670-')))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.codex_home = self.root / 'codex-home'
        self.codex_home.mkdir()
        previous = os.environ.get('CODEX_HOME')
        os.environ['CODEX_HOME'] = str(self.codex_home)
        self.addCleanup(lambda: os.environ.__setitem__('CODEX_HOME', previous) if previous is not None
                        else os.environ.pop('CODEX_HOME', None))
        self.sid = 'S-1-5-21-%d-%d-%d-%d' % tuple(random.randrange(1, 2 ** 31) for _ in range(4))
        self.project = self.root / 'project'
        self.project.mkdir()

    def codex_grant(self, folder):
        # What Codex's sandbox does to a workspace: an inheritable Modify grant for its SID.
        grant(folder, self.sid, inherit=True)

    def list_in_cap_sid(self):
        (self.codex_home / 'cap_sid').write_text(json.dumps({
            'workspace': 'S-1-5-21-1-1-1-1', 'readonly': 'S-1-5-21-2-2-2-2',
            'workspace_by_cwd': {str(self.project).lower(): self.sid}}), encoding='utf-8')

    def test_unknown_write_grant_on_the_project_is_refused_in_plain_words(self):
        self.codex_grant(self.project)
        with self.assertRaises(self.fs.WindowsStorageError) as caught:
            self.fs.validate_prefix(self.project / 'project_memory' / 'memory.sqlite')
        error = caught.exception
        self.assertEqual(error.reason, 'untrusted_principal')
        self.assertEqual(Path(error.path), self.project)
        self.assertIn(self.sid, error.principal)
        self.assertIn('no longer exists', error.principal)
        message, remedy = error.plain()
        self.assertIn(str(self.project), message)
        self.assertIn('Properties > Security', remedy)

    def test_codex_workspace_sid_is_allowed_above_the_notebook_and_named(self):
        self.codex_grant(self.project)
        self.list_in_cap_sid()
        self.fs.validate_prefix(self.project / 'project_memory' / 'memory.sqlite')
        self.assertEqual(self.fs.codex_principals_admitted(), ['Codex sandbox (' + self.sid + ')'])

    def test_codex_sid_is_never_allowed_on_a_private_file(self):
        self.list_in_cap_sid()
        notebook = self.fs.private_directory(self.project / 'project_memory')
        target = notebook / 'memory.sqlite'
        os.close(self.fs.create_private_fd(target))
        grant(target, self.sid, inherit=False)
        with self.assertRaises(self.fs.WindowsStorageError) as caught:
            self.fs.validate_private(target, directory=False)
        self.assertEqual(caught.exception.reason, 'untrusted_principal')

    def test_notebook_folder_that_only_inherited_the_grant_is_made_private_again(self):
        self.codex_grant(self.project)
        self.list_in_cap_sid()
        notebook = self.project / 'project_memory'
        notebook.mkdir()                       # as older Setups did: plain folder, inherits the grant
        (notebook / 'BOOT.md').write_text('boot', encoding='utf-8')
        with self.assertRaises(self.fs.WindowsStorageError):
            self.fs.validate_private(notebook, directory=True)
        self.assertEqual(self.fs.private_directory(notebook), notebook)
        self.fs.validate_private(notebook, directory=True)
        self.assertEqual(self.fs.private_repairs(), [str(notebook)])
        # What it holds now inherits only the private grants; the file's contents are untouched.
        self.assertEqual((notebook / 'BOOT.md').read_text(encoding='utf-8'), 'boot')
        self.assertNotIn(self.sid, listing(notebook / 'BOOT.md'))

    def test_an_explicit_grant_on_the_notebook_folder_is_never_removed(self):
        notebook = self.project / 'project_memory'
        notebook.mkdir()
        grant(notebook, self.sid, inherit=False)     # explicit, someone did this on purpose
        with self.assertRaises(self.fs.WindowsStorageError) as caught:
            self.fs.private_directory(notebook)
        self.assertEqual(caught.exception.reason, 'untrusted_principal')
        self.assertEqual(self.fs.private_repairs(), [])
        self.assertIn(self.sid, listing(notebook))

    def test_junction_is_refused_as_a_link(self):
        target = self.root / 'elsewhere'
        target.mkdir()
        link = self.root / 'linked'
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with self.assertRaises(self.fs.WindowsStorageError) as caught:
            self.fs.validate_prefix(link / 'project_memory' / 'memory.sqlite')
        self.assertEqual(caught.exception.reason, 'reparse')
        self.assertIn('OneDrive', ' '.join(caught.exception.plain()))


if __name__ == '__main__':
    unittest.main()
