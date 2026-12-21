import importlib
import json
import unittest
from pathlib import Path

from ats_modules import review_handoff
from ats_modules.handover import (HandoverError, VERSION, build, check, untrusted_note, upgrade,
                                  validate)
from ats_modules.handover.schema import load_schema
from handover_fixtures import BASE, HEAD, make

validate_module = importlib.import_module("ats_modules.handover.validate")
ROOT = Path(__file__).resolve().parents[1]


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.good = make("api")

    def test_checked_in_example_validates(self):
        example = json.loads((ROOT / "contracts" / "examples" / "handover.v1.example.json").read_text(encoding="utf-8"))
        self.assertEqual(validate(example), [])
        self.assertEqual(check(example)["producer"]["node_id"], "api")

    def test_schema_file_matches_version_and_uses_only_supported_keywords(self):
        schema = load_schema(VERSION)
        self.assertEqual(schema["version"], VERSION)
        self.assertEqual(schema["properties"]["handover_version"]["const"], VERSION)

        def keywords(node):
            found = set(node)
            for key in ("properties", "$defs"):
                for child in node.get(key, {}).values():
                    found |= keywords(child)
            for child in ([node["items"]] if "items" in node else []) + node.get("anyOf", []):
                found |= keywords(child)
            return found
        self.assertLessEqual(keywords(schema), validate_module.KEYWORDS)

    def test_every_content_field_is_required_in_the_schema(self):
        from ats_modules.handover.schema import CONTENT_FIELDS
        required = set(load_schema(VERSION)["required"])
        self.assertTrue(set(CONTENT_FIELDS) - {"commits"} <= required)
        self.assertIn("commits", required)

    def test_errors_are_specific_and_list_every_problem(self):
        bad = dict(self.good, head_commit="nothex", task_received="", work_done="text", surprise=1)
        del bad["blockers"]
        problems = validate(bad)
        joined = "\n".join(problems)
        for expected in ("head_commit: has an invalid format", "task_received: must not be empty",
                         "work_done: expected array, got str", "unknown field 'surprise'",
                         "missing required field 'blockers'"):
            self.assertIn(expected, joined)
        with self.assertRaises(HandoverError) as raised:
            check(bad)
        self.assertIn("invalid handover", str(raised.exception))

    def test_nested_paths_enums_and_alternatives(self):
        bad = dict(self.good,
                   interfaces=[{"contract": "orders_schema", "role": "owner"}],
                   test_results=[{"command": "x", "status": "maybe"}],
                   blockers=[{"id": "b", "text": "t", "status": "open", "paths": [""]}],
                   created_at="yesterday")
        joined = "\n".join(validate(bad))
        self.assertIn("interfaces[0].role: must be one of 'provided', 'required'", joined)
        self.assertIn("interfaces[0]: must satisfy one of", joined)
        self.assertIn("test_results[0].status", joined)
        self.assertIn("blockers[0].paths[0]: must not be empty", joined)
        self.assertIn("created_at: must be an ISO 8601 date-time", joined)

    def test_not_a_mapping_and_booleans_are_rejected(self):
        self.assertEqual(validate([]), ["$: handover must be a JSON object"])
        self.assertTrue(validate(dict(self.good, task_id=True)))

    def test_naive_timestamps_are_rejected(self):
        problems = validate(dict(self.good, created_at="2026-12-21T09:00:00"))
        self.assertTrue(any("created_at" in p and "UTC offset" in p for p in problems))
        self.assertEqual(validate(dict(self.good, created_at="2026-12-21T09:00:00Z")), [])

    def test_unknown_version_is_rejected_everywhere(self):
        future = dict(self.good, handover_version="ats.handover.v2")
        self.assertIn("unsupported version", validate(future)[0])
        for call in (check, upgrade):
            with self.assertRaises(HandoverError):
                call(future)
        with self.assertRaises(HandoverError):
            check({})

    def test_migration_hook_upgrades_older_versions(self):
        def v0_to_v1(old):
            new = dict(old, handover_version=VERSION)
            new["task_received"] = new.pop("task")
            return new
        legacy = dict(self.good, handover_version="ats.handover.v0", task="legacy task")
        del legacy["task_received"]
        self.assertTrue(validate(legacy))
        validate_module.register_migration("ats.handover.v0", VERSION, v0_to_v1)
        try:
            self.assertEqual(check(legacy)["task_received"], "legacy task")
            validate_module.register_migration("ats.handover.v0", VERSION, lambda old: old)
            with self.assertRaises(HandoverError):
                upgrade(legacy)   # a migration must produce the version it promised
        finally:
            validate_module.MIGRATIONS.pop("ats.handover.v0", None)

    def test_size_is_bounded_by_field_and_in_total(self):
        self.assertTrue(any("too long" in p for p in validate(dict(self.good, work_done=["x" * 401]))))
        self.assertTrue(any("too many" in p for p in validate(dict(self.good, work_done=["x"] * 21))))
        big = dict(self.good, work_done=["w" * 400] * 20, assumptions=["a" * 400] * 20,
                   files_changed=["f" * 200] * 60,
                   decisions=[{"topic": "t" * 120, "decision": "d" * 400}] * 20)
        self.assertTrue(any("too large" in p for p in validate(big)))


class BuildTests(unittest.TestCase):
    def test_build_truncates_text_and_lists_instead_of_failing(self):
        built = make("api", work_done=["x" * 900] * 30, task_received="y" * 5000,
                     files_changed=["p/" * 300] * 70)
        self.assertEqual(validate(built), [])
        self.assertEqual(len(built["work_done"]), 20)
        self.assertEqual(len(built["work_done"][0]), 400)
        self.assertTrue(built["work_done"][0].endswith("\u2026"))
        self.assertEqual(len(built["task_received"]), 1000)

    def test_build_keeps_total_under_the_bound(self):
        built = make("api", work_done=["w" * 400] * 20, assumptions=["a" * 400] * 20,
                     files_changed=["f" * 200] * 60,
                     decisions=[{"topic": "t" * 120, "decision": "d" * 400}] * 20)
        self.assertLessEqual(len(json.dumps(built, ensure_ascii=False)), load_schema(VERSION)["x-max-json-chars"])
        self.assertEqual(validate(built), [])

    def test_dropped_entries_are_counted_in_omitted(self):
        built = make("api", work_done=["x"] * 25, files_changed=["f.py"] * 3)
        self.assertEqual(built["omitted"], {"work_done": 5})
        self.assertEqual(validate(built), [])
        self.assertNotIn("omitted", make("api"))
        big = make("api", work_done=["w" * 400] * 20, assumptions=["a" * 400] * 20, files_changed=["f" * 200] * 60,
                   decisions=[{"topic": "t" * 120, "decision": "d" * 400}] * 20)
        dropped = sum(big["omitted"].values())
        self.assertGreater(dropped, 0)
        self.assertEqual(dropped, 20 + 20 + 60 + 20 - sum(len(big[k]) for k in
                                                          ("work_done", "assumptions", "files_changed", "decisions")))
        self.assertTrue(validate(dict(built, omitted={"work_done": 0})))
        self.assertTrue(validate(dict(built, omitted={"work_done": "5"})))

    def test_build_accepts_plain_strings_for_risks_and_follow_ups_and_drops_empties(self):
        built = make("api", open_risks=["slow query"], follow_ups=["add index"], assumptions=["", "kept"])
        self.assertEqual(built["open_risks"], [{"text": "slow query"}])
        self.assertEqual(built["follow_ups"], [{"text": "add index"}])
        self.assertEqual(built["assumptions"], ["kept"])

    def test_build_rejects_what_clipping_cannot_repair(self):
        with self.assertRaises(HandoverError):
            make("api", head_commit="HEAD")

    def test_commit_refs_and_envelope(self):
        built = make("api", commits=[HEAD])
        self.assertEqual((built["base_commit"], built["head_commit"], built["commits"]), (BASE, HEAD, [HEAD]))
        self.assertEqual(built["handover_version"], "ats.handover.v1")
        self.assertEqual(built["producer"], {"node_id": "api", "agent": "codex"})

    def test_untrusted_wording_matches_review_handoff(self):
        note = untrusted_note("- [api] work_done: x")
        reviewer_note = review_handoff.handoff_note([{"severity": "MAJOR", "summary": "s"}])
        for phrase in ("untrusted context", "verify", "current code", "do not expand file ownership"):
            self.assertIn(phrase, note.replace("verify it against", "verify"))
            self.assertIn(phrase, reviewer_note.replace("verify against", "verify"))
        self.assertEqual(untrusted_note(""), "")


if __name__ == "__main__":
    unittest.main()
