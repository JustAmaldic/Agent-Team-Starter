"""Context engine: pinned content, dedup, log summaries, staleness, cache, budgets, role profiles and the
integration switch (off = the old prompts, engine failure = the old prompts)."""
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import ats
from ats_modules import context_engine as ce
from ats_modules.context_engine import engine, files, integration, logs, textutil

POLICY = ('Follow POLICY.md; it takes precedence. The essentials:\n- Never commit, push, merge or deploy.\n'
          '- Add or update tests for behaviour changes; keep changes minimal and in the existing style.\n')
TASK = 'Add a cache to review_handoff.relevant_findings. Acceptance: output unchanged; tests added.'
SAFETY = '- [rule] Never push to main: Agents never push or merge into main; a human merges. (evidence: POLICY.md) [K:safe0001]'
LESSON = '- [lesson] Cache keys: A review_handoff cache must be keyed by history. (evidence: tests/test_x.py) [K:aaaa0001]'
NOISE = '- [lesson] Button colours: Primary buttons use the btn-primary class in app.css. (evidence: app.css) [K:bbbb0002]'


def git(folder, *args):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=folder,
                          capture_output=True, text=True, check=True).stdout


def sections(task_section=True):
    items = [engine.Section('policy', POLICY, 'policy', pinned=True),
             engine.Section('task', 'Task: ' + TASK + '\n', 'task', pinned=True),
             engine.Section('knowledge', '\nRelevant vetted learnings (cite K refs):\n'
                            + '\n'.join([SAFETY, LESSON, NOISE]), 'knowledge')]
    return items


class PinnedTests(unittest.TestCase):
    def test_pinned_text_survives_a_tiny_budget_unchanged_and_the_overrun_is_reported(self):
        for budget in (0, 1, 5):
            result = engine.assemble('implementer', sections(), task=TASK, budget=budget)
            self.assertIn(POLICY, result.text)
            self.assertIn('Task: ' + TASK + '\n', result.text)
            self.assertIn(SAFETY, result.text)          # safety rule among the learnings is pinned
            self.assertNotIn('K:aaaa0001', result.text)  # the rest gave way to the budget
            self.assertTrue(result.report['pinned_overrun'])
            self.assertGreater(result.report['overrun_tokens'], 0)

    def test_everything_fits_with_a_generous_budget(self):
        result = engine.assemble('implementer', sections(), task=TASK, budget=5000)
        self.assertIn('K:aaaa0001', result.text)
        self.assertFalse(result.report['pinned_overrun'])
        self.assertEqual(result.report['overrun_tokens'], 0)

    def test_pinned_duplicates_are_both_kept(self):
        pinned = [engine.Section('a', POLICY, 'policy', pinned=True), engine.Section('b', POLICY, 'policy', pinned=True)]
        self.assertEqual(engine.assemble('reviewer', pinned, budget=1).text, POLICY * 2)

    def test_every_rule_learning_is_pinned_not_only_safety_ones(self):
        plain = '- [rule] Name tests after the module: Use test_<module>.py for new tests. (evidence: x) [K:rrrr0001]'
        other = '- [lesson] Something else: unrelated lesson text here. (evidence: x) [K:llll0002]'
        result = engine.assemble('reviewer', [engine.Section('k', '\nLearnings:\n' + plain + '\n' + other, 'knowledge')],
                                 task='totally different words', budget=0)
        self.assertIn(plain, result.text)
        self.assertNotIn('K:llll0002', result.text)

    def test_project_style_notes_are_pinned_in_the_prefix_even_with_a_tiny_budget(self):
        notes = '\nProject style notes: Use British spelling.\nNever use tabs in Python files.'
        style = '\nMATCH THE EXISTING STYLE. Lead.\nStyle sources in this project: AGENTS.md.\nFonts in use: Arial.' + notes
        result = integration.build_prefix('implementer', POLICY, '', style, '', '', '', task='fix parser',
                                          conf={'context_budget': 1})
        self.assertIn(notes, result.text)
        self.assertNotIn('Fonts in use', result.text)

    def test_pin_lines_protects_only_the_lead(self):
        style = '\nMATCH THE EXISTING STYLE. Follow conventions.\nStyle sources: AGENTS.md, CLAUDE.md.\nDesign tokens in x.css: --a: 1.'
        result = engine.assemble('implementer', [engine.Section('style', style, 'style', pin_lines=1)],
                                 task='fix python parser', budget=0)
        self.assertIn('MATCH THE EXISTING STYLE. Follow conventions.', result.text)
        self.assertNotIn('Design tokens', result.text)   # no UI in the task


class DedupTests(unittest.TestCase):
    def test_learning_that_repeats_the_policy_is_dropped_but_the_policy_stays(self):
        copy = ('- [lesson] Tests: Add or update tests for behaviour changes; keep changes minimal and in the '
                'existing style. (evidence: AGENTS.md) [K:cccc0003]')
        result = engine.assemble('implementer', sections() + [engine.Section('more', copy, 'knowledge')],
                                 task=TASK, budget=5000)
        self.assertNotIn('K:cccc0003', result.text)
        self.assertEqual(result.text.count('Add or update tests for behaviour changes'), 1)
        self.assertGreaterEqual(result.report['dropped']['dup'], 1)

    def test_exact_repeat_between_unpinned_sections_keeps_the_first(self):
        a = engine.Section('a', 'Header A\n- Handoff notes stay bounded for review_handoff prompts.', 'knowledge')
        b = engine.Section('b', 'Header B\n- Handoff notes stay bounded for review_handoff prompts.', 'repo')
        result = engine.assemble('reviewer', [a, b], task='review_handoff', budget=5000)
        self.assertEqual(result.text.count('Handoff notes stay bounded'), 1)

    def test_normalisation_ignores_kind_evidence_and_reference(self):
        x = textutil.word_set(LESSON)
        y = textutil.word_set(LESSON.replace('[lesson]', '[pattern]').replace('K:aaaa0001', 'K:zzzz9999'))
        self.assertTrue(textutil.near_duplicate(x, y))
        self.assertFalse(textutil.near_duplicate(x, textutil.word_set(NOISE)))


class IrrelevanceTests(unittest.TestCase):
    def test_learning_without_connection_to_the_task_is_dropped(self):
        result = engine.assemble('implementer', sections(), task=TASK, budget=5000)
        self.assertNotIn('K:bbbb0002', result.text)
        self.assertEqual(result.report['dropped']['irrelevant'], 1)

    def test_long_folder_list_shows_only_task_folders(self):
        repo = ('\nRepository map:\n- Folders (files): ' + ', '.join(f'dir{n}/ ({n})' for n in range(20))
                + ', ats_modules/ (3)')
        result = engine.assemble('implementer', [engine.Section('repo', repo, 'repo')], task='change ats_modules code',
                                 paths=('ats_modules/x.py',), budget=5000)
        self.assertIn('ats_modules/ (3)', result.text)
        self.assertNotIn('dir7/', result.text)
        self.assertIn('more not shown', result.text)

    def test_planner_keeps_the_whole_repository_map(self):
        repo = '\nRepository map:\n- Key files: README.md, setup.cfg'
        result = engine.assemble('planner', [engine.Section('repo', repo, 'repo')], task='unrelated words here',
                                 budget=5000)
        self.assertIn('Key files', result.text)


class LogTests(unittest.TestCase):
    LOG = '\n'.join(['collecting ...'] + ['tests/test_a.py ....... [ 10%]'] * 200 + [
        'Traceback (most recent call last):',
        '  File "tests/test_x.py", line 10, in test_one', '    run()',
        '  File "app/core.py", line 7, in run', '    raise ValueError("boom")',
        'ValueError: boom'] + ['DEBUG heartbeat'] * 200 + [
        'FAILED tests/test_x.py::test_one - ValueError: boom', '1 failed, 199 passed in 3.2s'])

    def test_keeps_failing_test_error_frames_and_summary_but_not_the_noise(self):
        out = logs.summarize(self.LOG, max_chars=1200)
        self.assertLess(len(out), 1200)
        for needle in ('FAILED tests/test_x.py::test_one', 'ValueError: boom', 'app/core.py", line 7',
                       '1 failed, 199 passed'):
            self.assertIn(needle, out)
        self.assertNotIn('DEBUG heartbeat', out)
        self.assertIn('lines omitted', out)

    def test_short_log_is_untouched_and_repeated_errors_are_counted(self):
        self.assertEqual(logs.summarize('ok\nall good', 500), 'ok\nall good')
        noisy = '\n'.join(f'Error: cannot connect to host {n}' for n in range(300)) + '\n3 failed'
        out = logs.summarize(noisy, max_chars=400)
        self.assertIn('(x300)', out)
        self.assertLess(len(out), 400)

    def test_tap_keeps_not_ok_lines_and_drops_the_passing_ones(self):
        tap = '\n'.join(['TAP version 13'] + [f'ok {n} - case {n} passes' for n in range(1, 150)]
                        + ['not ok 150 - parser rejects empty input', '  message: expected 3 received 4',
                           '  at: test/parser.js:42:9'] + [f'ok {n} - later {n}' for n in range(151, 300)]
                        + ['1..299', '# tests 299', '# pass 298', '# fail 1'])
        out = logs.summarize(tap, 1000)
        for needle in ('not ok 150 - parser rejects empty input', 'expected 3 received 4', '# fail 1'):
            self.assertIn(needle, out)
        self.assertNotIn('ok 75 - case 75', out)
        self.assertLessEqual(len(out), 1100)

    def test_jest_keeps_the_failing_case_assertion_text_and_totals(self):
        jest = '\n'.join(['PASS src/a.test.js'] * 80 + [
            'FAIL src/parser.test.js', '  \u25cf parser \u203a rejects empty input', '',
            '    expect(received).toBe(expected)', '', '    Expected: 3', '    Received: 4', '',
            '      at Object.<anonymous> (src/parser.test.js:12:20)'] + ['console.log noise'] * 200
            + ['Tests:       1 failed, 79 passed, 80 total'])
        out = logs.summarize(jest, 1000)
        for needle in ('FAIL src/parser.test.js', 'rejects empty input', 'Expected: 3', 'Received: 4',
                       'src/parser.test.js:12:20', '1 failed, 79 passed'):
            self.assertIn(needle, out)
        self.assertNotIn('console.log noise', out)

    def test_unrecognised_format_falls_back_to_the_plain_tail(self):
        text = '\n'.join(f'line {n} of something else' for n in range(500))
        self.assertEqual(logs.summarize(text, 300), text[-300:])

    def test_kept_output_is_the_old_tail_with_the_engine_off_and_a_summary_with_it_on(self):
        from ats_modules import review_flow
        self.assertEqual(review_flow.kept_output(self.LOG, {}), self.LOG[-1000:])
        on = review_flow.kept_output(self.LOG, {'context_engine': True})
        self.assertIn('app/core.py", line 7', on)          # the tail alone loses the traceback
        self.assertNotIn('app/core.py", line 7', self.LOG[-1000:])
        self.assertIn('FAILED tests/test_x.py::test_one', on)
        self.assertLessEqual(len(on), 1100)
        with patch.object(integration.logs, 'summarize', side_effect=RuntimeError('boom')):
            self.assertEqual(review_flow.kept_output(self.LOG, {'context_engine': True}), self.LOG[-1000:])


class StaleTests(unittest.TestCase):
    def test_line_naming_only_missing_files_is_stale(self):
        existing = {'ats_modules/a.py', 'tests/test_a.py'}
        self.assertTrue(engine.is_stale_line('- [decision] x: see ats_modules/legacy.py:3', existing))
        self.assertFalse(engine.is_stale_line('- [decision] x: see a.py', existing))   # found by name
        self.assertFalse(engine.is_stale_line('- [lesson] no files named', existing))
        self.assertFalse(engine.is_stale_line('- [lesson] gone.py', set()))   # no tree: cannot tell

    def test_stale_learning_is_dropped_by_the_engine_and_reported(self):
        old = '- [decision] Old exporter: ats_modules/legacy_exporter.py writes CSV for the review_handoff. (evidence: ats_modules/legacy_exporter.py) [K:dddd0004]'
        result = engine.assemble('implementer', [engine.Section('k', '\nHeader\n' + old + '\n' + LESSON, 'knowledge')],
                                 task=TASK, existing={'ats_modules/review_handoff.py', 'tests/test_x.py'}, budget=5000)
        self.assertNotIn('K:dddd0004', result.text)
        self.assertIn('K:aaaa0001', result.text)
        self.assertEqual(result.report['dropped']['stale'], 1)

    def test_stale_records_by_missing_file_and_age(self):
        records = [{'id': '1', 'title': 't', 'observation': 'see gone/file.py', 'evidence': ['gone/file.py'],
                    'created_at': '2026-12-01T00:00:00+00:00'},
                   {'id': '2', 'title': 't', 'observation': 'old advice', 'evidence': ['x'],
                    'created_at': '2020-01-01T00:00:00+00:00'},
                   {'id': '3', 'title': 't', 'observation': 'see here/a.py', 'evidence': ['here/a.py'],
                    'created_at': '2026-12-01T00:00:00+00:00'}]
        stale = engine.stale_records(records, {'here/a.py'}, max_age_days=365)
        self.assertEqual([r['id'] for r in stale], ['1', '2'])


class CacheTests(unittest.TestCase):
    def test_same_input_is_served_from_the_cache_and_a_changed_blob_misses(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = pathlib.Path(temp)
            first = engine.assemble('reviewer', sections(), task=TASK, cache=cache, blobs={'a.py': 'b1'})
            second = engine.assemble('reviewer', sections(), task=TASK, cache=cache, blobs={'a.py': 'b1'})
            changed = engine.assemble('reviewer', sections(), task=TASK, cache=cache, blobs={'a.py': 'b2'})
            other_role = engine.assemble('implementer', sections(), task=TASK, cache=cache, blobs={'a.py': 'b1'})
        self.assertFalse(first.cached)
        self.assertTrue(second.cached)
        self.assertEqual(first.text, second.text)
        self.assertFalse(changed.cached)
        self.assertFalse(other_role.cached)

    def test_cache_stays_small(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = pathlib.Path(temp)
            with patch.object(engine, 'CACHE_KEEP', 3):
                for n in range(8):
                    engine.assemble('reviewer', sections(), task=TASK + str(n), cache=cache)
                    time.sleep(0.01)
            self.assertLessEqual(len(list(cache.glob('engine-*'))), 4)


class ProfileAndBudgetTests(unittest.TestCase):
    def test_budget_per_role_overrides_and_bad_values_fall_back(self):
        conf = {'context_budget': {'default': 3000, 'reviewer': 9000}}
        self.assertEqual(ce.budget_tokens(conf, 'reviewer'), 9000)
        self.assertEqual(ce.budget_tokens(conf, 'planner'), 3000)
        self.assertEqual(ce.budget_tokens({'context_budget': 1234}, 'planner'), 1234)
        self.assertEqual(ce.budget_tokens({'context_budget': 'x'}, 'planner'), 5000)
        self.assertEqual(ce.budget_tokens({}, 'planner'), 5000)

    def test_every_role_has_a_profile_and_unknown_roles_fall_back(self):
        for role in ('planner', 'implementer', 'part_agent', 'reviewer', 'integration_reviewer', 'reviser'):
            self.assertEqual(ce.profile(role).role, role)
        self.assertEqual(ce.profile('who').role, 'implementer')

    def test_unpinned_content_is_ordered_by_role_priority_under_a_tight_budget(self):
        part = engine.Section('part', 'Files for this part:\n- app/x.py\n    app/x.py:3 def handle_task(a)', 'part')
        repo = engine.Section('repo', 'Repository map:\n- Key files: handle_task docs, notes', 'repo')
        pinned = engine.Section('p', 'Pinned text of some length here.\n', 'policy', pinned=True)
        tight = textutil.tokens(pinned.text) + textutil.tokens(part.text) + 8
        impl = engine.assemble('part_agent', [pinned, part, repo], task='handle_task in app/x.py', budget=tight)
        self.assertIn('app/x.py:3', impl.text)
        self.assertNotIn('Key files', impl.text)

    def test_references_are_kept(self):
        result = engine.assemble('implementer', sections(), task=TASK, budget=5000)
        self.assertIn('[K:aaaa0001]', result.text)
        self.assertIn('[K:aaaa0001]', result.report['refs'])


class RepoFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)
        self.folder = self.root / 'repo'
        self.folder.mkdir()
        git(self.folder, 'init', '-q', '-b', 'main')
        contents = {
            'README.md': '# App\n',
            'app/core.py': 'import app.util\nfrom app import store\n\ndef run():\n    return store.load()\n\n'
                           + ''.join(f'def helper_{n}():\n    return {n}\n\n' for n in range(20))
                           + 'def special_cache():\n    return 1\n',
            'app/store.py': 'def load():\n    return 1\n',
            'app/util.py': 'def u():\n    return 2\n',
            'tests/test_core.py': 'from app.core import run\n',
            'tests/test_integration_flow.py': 'import app.store\n\ndef test_x():\n    pass\n'}
        for name, text in contents.items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        git(self.folder, 'add', '-A')
        git(self.folder, 'commit', '-q', '-m', 'init')
        self.tree = git(self.folder, 'rev-parse', 'HEAD^{tree}').strip()

    def tearDown(self):
        self.temp.cleanup()


class FilesTests(RepoFixture):
    def test_outline_has_path_line_references_tests_and_imports(self):
        text = files.part_section(self.folder, self.tree, ['app/core.py'], 'add special_cache')
        self.assertIn('app/core.py:4 def run', text)
        self.assertIn('app/core.py:', text)
        self.assertIn('special_cache', text)               # relevant def kept although the file has many
        self.assertIn('more definitions', text)
        self.assertIn('tests/test_core.py', text)           # by name
        self.assertIn('app/util.py:1', text)                # local import
        self.assertIn('app/store.py:1', text)

    def test_tests_that_import_the_module_are_found_without_a_matching_name(self):
        tests = files.tests_for(self.folder, ['tests/test_integration_flow.py', 'app/store.py'], ['app/store.py'])
        self.assertEqual(tests, ['tests/test_integration_flow.py'])

    def test_no_known_files_gives_nothing(self):
        self.assertEqual(files.part_section(self.folder, self.tree, ['nope/none.py'], 'x'), '')


class IntegrationTests(RepoFixture):
    def setUp(self):
        super().setUp()
        integration.reset()
        self.state = self.root / 'state' / 'data'
        self.patches = [patch.object(ats, 'state_directory', return_value=self.state),
                        patch.object(ats, 'task_knowledge', return_value='\n' + SAFETY + '\n' + LESSON + '\n' + NOISE),
                        patch.object(ats, '_repo_context', {}), patch.object(ats, '_screen_context', {}),
                        patch.dict(ats._run_flags, {'t1': {'task': TASK, 'paths': ['app/core.py']}})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        integration.reset()
        super().tearDown()

    def prefix(self, conf):
        return ats.shared_prefix(self.folder, conf, 't1')

    def test_flag_off_is_the_old_prefix_and_flag_on_is_shorter_with_the_essentials(self):
        off = self.prefix({})
        self.assertEqual(off, self.prefix({'context_engine': False}))
        self.assertIn('K:bbbb0002', off)
        on = self.prefix({'context_engine': True})
        self.assertLess(len(on), len(off))
        self.assertNotIn('K:bbbb0002', on)
        self.assertIn(ats.POLICY_ESSENTIALS, on)
        self.assertIn('K:safe0001', on)
        self.assertTrue(on.endswith('\n\n'))

    def test_the_prefix_is_identical_for_every_call_of_a_task_and_no_flow_passes_a_role(self):
        conf = {'context_engine': True}
        self.assertEqual(self.prefix(conf), self.prefix(conf))
        flows = pathlib.Path(ats.__file__).parent / 'ats_modules'
        for name in ('review_flow.py', 'part_flow.py', 'task_flow.py'):
            self.assertNotRegex((flows / name).read_text(encoding='utf-8'), r'(?<!def )shared_prefix\([^)]*role=')

    def test_engine_failure_falls_back_to_the_old_prefix(self):
        off = self.prefix({})
        with patch.object(integration, 'prefix', side_effect=RuntimeError('boom')):
            self.assertEqual(self.prefix({'context_engine': True}), off)

    def test_part_context_switch_and_fallback(self):
        old = ats.part_context(self.folder, {}, 'Core', ['app/core.py'])
        self.assertIn('Related tests', old)
        new = ats.part_context(self.folder, {'context_engine': True}, 'Core', ['app/core.py'])
        self.assertIn('app/core.py:4 def run', new)
        with patch.object(integration, 'part', side_effect=RuntimeError('boom')):
            self.assertEqual(ats.part_context(self.folder, {'context_engine': True}, 'Core', ['app/core.py']), old)

    def test_part_text_is_cached_by_tree_and_follows_a_changed_tree(self):
        conf = {'context_engine': True}
        first = ats.part_context(self.folder, conf, 'Core', ['app/core.py'])
        with patch.object(files, 'part_section', side_effect=AssertionError('rebuilt')):
            self.assertEqual(ats.part_context(self.folder, conf, 'Core', ['app/core.py']), first)
        (self.folder / 'app' / 'core.py').write_text('def changed_name():\n    return 3\n')
        again = ats.part_context(self.folder, conf, 'Core', ['app/core.py'])
        self.assertIn('changed_name', again)

    def test_context_package_off_still_wins(self):
        self.assertEqual(ats.part_context(self.folder, {'context_engine': True, 'context_package': False}, 'c',
                                          ['app/core.py']), '')

    def test_engine_off_by_default(self):
        self.assertFalse(ce.enabled({}))
        self.assertTrue(ce.enabled({'context_engine': True}))


if __name__ == '__main__':
    unittest.main()
