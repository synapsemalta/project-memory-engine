# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
"""6.6.5: the engine recognizes Setup's Windows hook and status-line commands.

On Windows Setup writes every hook and the status line as
powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand <base64>
(pmsetup.integrations.hook_command). The fingerprint read only the visible text,
so Project Memory's own hooks and status line looked absent on Windows. Only Setup's exact form decodes; anything else stays opaque.
"""
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'codex-skills-folder/project-memory/scripts'
sys.path.insert(0, str(SCRIPTS))

import memory_v65_fingerprint as fingerprint  # noqa: E402
import memory_v65_claude_fingerprint as claude  # noqa: E402

PREFIX = 'powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand '


def setup_wrapper(parts, *, head="$ErrorActionPreference = 'Stop'; & ", tail='; exit $LASTEXITCODE'):
    # The Setup contract (pmsetup.integrations.hook_command), written out here.
    quoted = ["'" + str(value).replace("'", "''") + "'" for value in parts]
    script = head + ' '.join(quoted) + tail
    return PREFIX + base64.b64encode(script.encode('utf-16le')).decode('ascii')


HOOK = [r'C:\Users\alex\AppData\Local\Project Memory\releases\6.6.5\python\python.exe',
        r'C:\Users\alex\AppData\Local\Project Memory\releases\6.6.5\app\hook.py', '--host', 'codex']


class DecodeTests(unittest.TestCase):
    def test_setup_hook_command_decodes_to_its_exact_argv(self):
        self.assertEqual(fingerprint.setup_powershell_argv(setup_wrapper(HOOK)), HOOK)

    def test_quotes_and_spaces_inside_values_round_trip(self):
        parts = [r"C:\Users\alex\Seán O'Brien\Project Memory\python.exe", "it's", "two  spaces", "'"]
        self.assertEqual(fingerprint.setup_powershell_argv(setup_wrapper(parts)), parts)

    def test_decoded_hook_shape_is_complete_and_marked_as_the_setup_wrapper(self):
        shape = fingerprint.command_shape(setup_wrapper(HOOK))
        self.assertTrue(shape['available'], shape)
        self.assertEqual(shape['tokens'][0], {'wrapper': 'setup_powershell'})
        self.assertEqual(shape['tokens'][1:3], [{'program': HOOK[0]}, {'program': HOOK[1]}])
        self.assertEqual(shape['tokens'][3:], ['--host', 'codex'])

    def test_project_memory_marker_is_found_inside_the_wrapper(self):
        command = setup_wrapper(HOOK)
        self.assertNotIn('project memory', command.lower())
        self.assertIn('project memory', fingerprint.visible_command(command).lower())

    def test_posix_commands_are_unchanged(self):
        command = '/Users/alex/Library/Application\\ Support/Project\\ Memory/python3 /x/hook.py --host codex'
        self.assertIsNone(fingerprint.setup_powershell_argv(command))
        self.assertEqual(fingerprint.visible_command(command), command)
        self.assertNotIn({'wrapper': 'setup_powershell'}, fingerprint.command_shape(command).get('tokens', []))


class RefusalTests(unittest.TestCase):
    def assertOpaque(self, command):
        self.assertIsNone(fingerprint.setup_powershell_argv(command))
        self.assertNotIn('project memory', fingerprint.visible_command(command).lower()
                         if 'project memory' not in command.lower() else '')

    def test_other_launchers_and_spellings_stay_opaque(self):
        good = setup_wrapper(HOOK)
        encoded = good[len(PREFIX):]
        for command in ('pwsh.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand ' + encoded,
                        'powershell.exe -NoProfile -NoLogo -NonInteractive -EncodedCommand ' + encoded,
                        'powershell -NoLogo -NoProfile -NonInteractive -EncodedCommand ' + encoded,
                        good + ' ', good + '\n', PREFIX + encoded.rstrip('=') ,
                        PREFIX + ' ' + encoded, PREFIX + encoded[:-4] + '!!!!', PREFIX):
            with self.subTest(command=command[:70]):
                self.assertIsNone(fingerprint.setup_powershell_argv(command))

    def test_extra_statements_or_other_scripts_stay_opaque(self):
        for head, tail in (("$ErrorActionPreference = 'Stop'; Remove-Item x; & ", '; exit $LASTEXITCODE'),
                           ("& ", '; exit $LASTEXITCODE'),
                           ("$ErrorActionPreference = 'Stop'; & ", '; exit 0'),
                           ("$ErrorActionPreference = 'Stop'; & ", '; exit $LASTEXITCODE; Remove-Item x')):
            with self.subTest(head=head, tail=tail):
                self.assertIsNone(fingerprint.setup_powershell_argv(setup_wrapper(HOOK, head=head, tail=tail)))

    def test_injected_quotes_cannot_add_statements(self):
        script = "$ErrorActionPreference = 'Stop'; & 'C:\\a.exe' 'x'; Remove-Item 'y'; exit $LASTEXITCODE"
        command = PREFIX + base64.b64encode(script.encode('utf-16le')).decode('ascii')
        self.assertIsNone(fingerprint.setup_powershell_argv(command))
        self.assertFalse(fingerprint.command_shape(command)['available'])

    def test_unbalanced_unquoted_or_empty_bodies_stay_opaque(self):
        for body in ("'a", "a 'b'", "'a'  'b'", "'a' ", "", "'a''", "'a'b'"):
            script = "$ErrorActionPreference = 'Stop'; & " + body + '; exit $LASTEXITCODE'
            command = PREFIX + base64.b64encode(script.encode('utf-16le')).decode('ascii')
            with self.subTest(body=body):
                self.assertIsNone(fingerprint.setup_powershell_argv(command))

    def test_values_with_line_breaks_or_nul_stay_opaque(self):
        for value in ('a\nb', 'a\rb', 'a\0b'):
            with self.subTest(value=repr(value)):
                self.assertIsNone(fingerprint.setup_powershell_argv(setup_wrapper(HOOK[:1] + [value])))

    def test_odd_byte_lengths_and_other_encodings_stay_opaque(self):
        script = "$ErrorActionPreference = 'Stop'; & 'a'; exit $LASTEXITCODE"
        for raw in (script.encode('utf-8'), script.encode('utf-16le') + b'\x00'):
            with self.subTest(raw=raw[:8]):
                self.assertIsNone(fingerprint.setup_powershell_argv(PREFIX + base64.b64encode(raw).decode('ascii')))

    def test_oversized_commands_stay_opaque(self):
        self.assertIsNone(fingerprint.setup_powershell_argv(setup_wrapper(HOOK[:1] + ['x' * 9000])))


class ClaudeStatusLineTests(unittest.TestCase):
    def test_setup_windows_status_line_is_recognized_with_its_pinned_descriptor(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name); home = root / 'home'; (home / '.claude').mkdir(parents=True)
            descriptor = root / 'status-lines' / 'previous.json'; descriptor.parent.mkdir()
            content = b'[]\n'; descriptor.write_bytes(content)
            sha = hashlib.sha256(content).hexdigest()
            command = setup_wrapper([str(root / 'python' / 'python.exe'), '-B', str(root / 'app' / 'statusline.py'),
                                     '--previous-argv-file', str(descriptor), '--previous-argv-sha256', sha])
            (home / '.claude/settings.json').write_text(json.dumps({'statusLine': {'type': 'command', 'command': command}}))
            result = claude.integration_config(root / 'project', home=home, environment={})
            self.assertTrue(result['statusline_entry_present'], result)
            self.assertTrue(result['integration_observation_complete'], result)

    def test_a_changed_descriptor_pin_inside_the_wrapper_is_still_refused(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name); home = root / 'home'; (home / '.claude').mkdir(parents=True)
            descriptor = root / 'previous.json'; descriptor.write_bytes(b'[]\n')
            command = setup_wrapper([str(root / 'python.exe'), '-B', str(root / 'statusline.py'),
                                     '--previous-argv-file', str(descriptor), '--previous-argv-sha256', 'b' * 64])
            (home / '.claude/settings.json').write_text(json.dumps({'statusLine': {'type': 'command', 'command': command}}))
            result = claude.integration_config(root / 'project', home=home, environment={})
            self.assertTrue(result['statusline_entry_present'])
            self.assertFalse(result['integration_observation_complete'])


if __name__ == '__main__':
    unittest.main()
