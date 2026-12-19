import contextlib
import io
import json
import os
import unittest
from unittest import mock

import ats


class ClaudeExtraArgsTests(unittest.TestCase):
    def command(self, value, read_only=False):
        env = {k: v for k, v in os.environ.items() if k != 'ATS_CLAUDE_EXTRA_ARGS'}
        if value is not None:
            env['ATS_CLAUDE_EXTRA_ARGS'] = value
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err):
            return ats.agent_cli_command('claude', read_only=read_only), err.getvalue()

    def test_absent_adds_nothing(self):
        command, err = self.command(None)
        self.assertNotIn('--append-system-prompt-file', command)
        self.assertEqual(err, '')

    def test_valid_list_is_appended_before_allowed_tools(self):
        command, err = self.command(json.dumps(['--append-system-prompt-file', 'rules.md', '--agents', 'a.json']))
        self.assertEqual(err, '')
        index = command.index('--append-system-prompt-file')
        self.assertEqual(command[index:index + 4], ['--append-system-prompt-file', 'rules.md', '--agents', 'a.json'])
        self.assertLess(index, command.index('--allowedTools'))

    def test_invalid_values_are_ignored_with_warning(self):
        for raw in ('not json', '{"a": 1}', '["ok", 3]', '"--x"'):
            with self.subTest(raw=raw):
                command, err = self.command(raw)
                self.assertNotIn('ok', command)
                self.assertNotIn('--x', command)
                self.assertIn('ATS_CLAUDE_EXTRA_ARGS', err)

    def test_review_call_is_untouched(self):
        command, err = self.command(json.dumps(['--agents', 'a.json']), read_only=True)
        self.assertIn('--safe-mode', command)
        self.assertNotIn('--agents', command)
        self.assertEqual(err, '')


if __name__ == '__main__':
    unittest.main()
