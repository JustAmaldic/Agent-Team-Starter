import subprocess
import tempfile
import unittest
from pathlib import Path

from ats_modules import checkpoints
from ats_modules.handover import find_contradictions, git_is_ancestor, stale_reasons
from ats_modules.handover import owner_mismatches, select
from ats_modules.handover.staleness import contract_registry, is_stale
from handover_fixtures import BASE, HEAD, PLAN, make

NEW = "c" * 40


def graph(*edges):
    """Injectable git: edges are (ancestor, descendant) pairs; unknown commits answer None."""
    known = {c for e in edges for c in e}

    def is_ancestor(a, b, folder=None):
        if a not in known or b not in known:
            return None
        return (a, b) in edges
    return is_ancestor


def codes(reasons):
    return sorted(r["code"] for r in reasons)


class StalenessTests(unittest.TestCase):
    def test_current_handover_has_no_reasons(self):
        h = make("api", head_commit=HEAD)
        self.assertEqual(stale_reasons(h, PLAN, current_base=HEAD, is_ancestor=graph((BASE, HEAD))), [])

    def test_older_commits_that_are_ancestors_are_current(self):
        h = make("api")
        self.assertEqual(stale_reasons(h, PLAN, current_base=NEW,
                                       is_ancestor=graph((BASE, NEW), (HEAD, NEW))), [])

    def test_base_that_is_no_longer_an_ancestor_is_stale(self):
        h = make("api")
        reasons = stale_reasons(h, PLAN, current_base=NEW, is_ancestor=graph((BASE, NEW), (NEW, HEAD)))
        self.assertEqual(codes(reasons), ["commit_not_in_history"])
        self.assertIn("head_commit", reasons[0]["detail"])
        self.assertTrue(is_stale(reasons))

    def test_unverifiable_git_is_only_a_warning(self):
        reasons = stale_reasons(make("api"), PLAN, current_base=NEW, is_ancestor=lambda *a: None)
        self.assertEqual(set(codes(reasons)), {"commit_unverifiable"})
        self.assertFalse(is_stale(reasons))

    def test_unmerged_head_can_be_skipped(self):
        reasons = stale_reasons(make("api"), PLAN, current_base=NEW, is_ancestor=graph((BASE, NEW), (NEW, HEAD)),
                                check_head=False)
        self.assertEqual(reasons, [])

    def test_git_is_called_with_the_folder(self):
        seen = []
        stale_reasons(make("api"), PLAN, current_base=NEW, folder="wt",
                      is_ancestor=lambda a, b, f: seen.append((a, b, f)) or True)
        self.assertEqual(seen, [(BASE, NEW, "wt"), (HEAD, NEW, "wt")])

    def test_changed_plan_and_changed_node(self):
        plan = {**PLAN, "tasks": [dict(n, title=n["title"] + " again") if n["id"] == "docs" else n
                                  for n in PLAN["tasks"]]}
        always = lambda *a: True
        self.assertEqual(codes(stale_reasons(make("api"), plan, current_base=HEAD, is_ancestor=always)),
                         ["plan_changed"])
        reasons = stale_reasons(make("docs"), plan, current_base=HEAD, is_ancestor=always)
        self.assertEqual(codes(reasons), ["node_changed"])
        self.assertTrue(is_stale(reasons))

    def test_node_missing_from_plan(self):
        h = make("api")
        plan = {**PLAN, "tasks": [n for n in PLAN["tasks"] if n["id"] != "api"]}
        self.assertEqual(codes(stale_reasons(h, plan, current_base=HEAD, is_ancestor=lambda *a: True)),
                         ["unknown_node"])

    def test_files_outside_owned_paths_warn(self):
        h = make("api", files_changed=["src/api/ok.py", "src/ui/stolen.py", "docs/x.md"])
        reasons = stale_reasons(h, PLAN, current_base=HEAD, is_ancestor=lambda *a: True)
        self.assertEqual(codes(reasons), ["outside_owned_paths"])
        self.assertIn("2 changed file", reasons[0]["detail"])
        self.assertFalse(is_stale(reasons))

    def test_glob_and_folder_ownership(self):
        h = make("ui", files_changed=["src/ui/a/b.js", "tests/test_ui_orders.py"])
        self.assertEqual(stale_reasons(h, PLAN, current_base=HEAD, is_ancestor=lambda *a: True), [])

    def test_contract_superseded_by_its_owner(self):
        old = make("contracts", created_at="2026-12-21T08:00:00+00:00",
                   interfaces=[{"contract": "orders_schema", "role": "provided", "version": "1.0.0", "digest": "aa11bb22"}])
        new = make("contracts", created_at="2026-12-21T10:00:00+00:00",
                   interfaces=[{"contract": "orders_schema", "role": "provided", "version": "1.1.0", "digest": "cc33dd44"}])
        consumer = make("api", interfaces=[{"contract": "orders_schema", "role": "required", "version": "1.0.0"}])
        registry = contract_registry([old, new, consumer], PLAN)
        self.assertEqual(registry["orders_schema"]["version"], "1.1.0")
        always = lambda *a: True
        for stale_one in (old, consumer):
            self.assertEqual(codes(stale_reasons(stale_one, PLAN, current_base=HEAD, registry=registry,
                                                 is_ancestor=always)), ["contract_superseded"])
        self.assertEqual(stale_reasons(new, PLAN, current_base=HEAD, registry=registry, is_ancestor=always), [])
        up_to_date = make("api", interfaces=[{"contract": "orders_schema", "role": "required", "version": "1.1.0"}])
        self.assertEqual(stale_reasons(up_to_date, PLAN, current_base=HEAD, registry=registry, is_ancestor=always), [])

    def test_consumer_cannot_supersede_a_contract(self):
        owner = make("contracts", interfaces=[{"contract": "orders_schema", "role": "provided", "version": "1.0.0"}])
        liar = make("api", created_at="2030-01-01T00:00:00+00:00",
                    interfaces=[{"contract": "orders_schema", "role": "required", "version": "9.9.9"}])
        self.assertEqual(contract_registry([owner, liar], PLAN)["orders_schema"]["version"], "1.0.0")

    def test_non_owner_claiming_provided_cannot_supersede_the_owner(self):
        owner = make("contracts", created_at="2026-12-21T08:00:00+00:00",
                     interfaces=[{"contract": "orders_schema", "role": "provided", "version": "1.0.0", "digest": "aa11bb22"}])
        api = make("api", interfaces=[{"contract": "orders_schema", "role": "required", "version": "1.0.0"}])
        liar = make("docs", created_at="2026-12-22T08:00:00+00:00",
                    interfaces=[{"contract": "orders_schema", "role": "provided", "version": "9.9.9"}])
        everything = [owner, api, liar]
        registry = contract_registry(everything, PLAN)
        self.assertEqual(registry["orders_schema"]["owner"], "contracts")
        self.assertEqual(registry["orders_schema"]["version"], "1.0.0")
        always = lambda *a: True
        for fine in (owner, api):
            self.assertEqual(stale_reasons(fine, PLAN, current_base=HEAD, registry=registry, is_ancestor=always), [])
        reasons = stale_reasons(liar, PLAN, current_base=HEAD, registry=registry, is_ancestor=always)
        self.assertEqual(codes(reasons), ["contract_owner_mismatch"])
        self.assertFalse(is_stale(reasons))
        self.assertEqual(owner_mismatches(everything, PLAN), [("docs", "orders_schema")])
        # the consumer's brief carries the real contract, never the false claim, and names the claim
        ui = select(PLAN, "ui", everything + [make("ui")], budget_chars=100000)
        brief = ui["brief"]
        self.assertIn("provided orders_schema 1.0.0", brief)
        self.assertNotIn("9.9.9", brief)
        self.assertIn("ignored: docs claims to provide orders_schema", brief)
        self.assertEqual(ui["owner_mismatches"], [["docs", "orders_schema"]])

    def test_timestamps_are_ordered_by_real_time_not_text(self):
        early = make("contracts", created_at="2026-12-21T10:00:00+02:00",   # 08:00 UTC
                     interfaces=[{"contract": "orders_schema", "role": "provided", "version": "1.0.0"}])
        late = make("contracts", created_at="2026-12-21T09:00:00+00:00",    # 09:00 UTC, sorts first as text
                    interfaces=[{"contract": "orders_schema", "role": "provided", "version": "1.1.0"}])
        self.assertEqual(contract_registry([late, early], PLAN)["orders_schema"]["version"], "1.1.0")

    def test_default_git_check_on_a_real_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            git = lambda *a: subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *a],
                                            cwd=tmp, capture_output=True, text=True, check=True).stdout.strip()
            try:
                git("init", "-q")
            except (OSError, subprocess.CalledProcessError):
                self.skipTest("git not available")
            Path(tmp, "f").write_text("1")
            git("add", "f"); git("commit", "-qm", "one"); first = git("rev-parse", "HEAD")
            Path(tmp, "f").write_text("2")
            git("commit", "-qam", "two"); second = git("rev-parse", "HEAD")
            self.assertTrue(git_is_ancestor(first, second, tmp))
            self.assertTrue(git_is_ancestor(first, first, tmp))
            self.assertFalse(git_is_ancestor(second, first, tmp))
            self.assertIsNone(git_is_ancestor("f" * 40, second, tmp))


class ContradictionTests(unittest.TestCase):
    def found(self, *handovers):
        return [(c["code"], tuple(c["between"])) for c in find_contradictions(list(handovers))]

    def test_same_contract_version_with_different_digests(self):
        a = make("contracts", interfaces=[{"contract": "orders_schema", "role": "provided", "version": "1.0.0", "digest": "aa11bb22"}])
        b = make("api", created_at="2026-12-21T09:30:00+00:00",
                 interfaces=[{"contract": "orders_schema", "role": "required", "version": "1.0.0", "digest": "ee55ff66"}])
        self.assertEqual(self.found(a, b), [("contract_digest_mismatch", ("api", "contracts"))])
        same = make("api", interfaces=[{"contract": "orders_schema", "role": "required", "version": "1.0.0", "digest": "aa11bb22"}])
        self.assertEqual(self.found(a, same), [])
        newer = make("api", interfaces=[{"contract": "orders_schema", "role": "required", "version": "1.1.0", "digest": "ee55ff66"}])
        self.assertEqual(self.found(a, newer), [])   # a newer version is supersession, not a contradiction

    def test_tests_passed_and_failed_for_the_same_commit(self):
        passed = {"command": "unittest", "status": "passed", "commit": HEAD}
        failed = {"command": "unittest", "status": "failed", "commit": HEAD}
        self.assertEqual(self.found(make("api", test_results=[passed]), make("ui", test_results=[failed])),
                         [("test_result_conflict", ("api", "ui"))])
        other = {"command": "unittest", "status": "failed", "commit": NEW}
        self.assertEqual(self.found(make("api", test_results=[passed]), make("ui", test_results=[other])), [])
        skipped = {"command": "unittest", "status": "skipped", "commit": HEAD}
        self.assertEqual(self.found(make("api", test_results=[passed]), make("ui", test_results=[skipped])), [])

    def test_test_without_commit_uses_the_head_commit(self):
        a = make("api", test_results=[{"command": "unittest", "status": "passed"}])
        b = make("ui", test_results=[{"command": "unittest", "status": "failed"}])
        self.assertEqual(self.found(a, b), [("test_result_conflict", ("api", "ui"))])

    def test_blocker_resolved_by_one_and_open_by_another(self):
        a = make("api", blockers=[{"id": "db", "text": "no db", "status": "resolved"}])
        b = make("ui", created_at="2026-12-21T11:00:00+00:00", blockers=[{"id": "db", "text": "no db", "status": "open"}])
        conflicts = find_contradictions([a, b])
        self.assertEqual([c["code"] for c in conflicts], ["blocker_status_conflict"])
        self.assertIn("latest: ui", conflicts[0]["detail"])
        agree = make("ui", blockers=[{"id": "db", "text": "no db", "status": "open"}])
        self.assertEqual(self.found(make("api", blockers=[{"id": "db", "text": "x", "status": "open"}]), agree), [])

    def test_decisions_on_one_topic_that_differ(self):
        a = make("api", decisions=[{"topic": "Pagination", "decision": "cursor based"}])
        b = make("ui", decisions=[{"topic": "pagination ", "decision": "Offset based"}])
        self.assertEqual(self.found(a, b), [("decision_conflict", ("api", "ui"))])
        same = make("ui", decisions=[{"topic": "pagination", "decision": "Cursor  based"}])
        self.assertEqual(self.found(a, same), [])

    def test_each_disagreement_is_reported_once(self):
        a = make("api", decisions=[{"topic": "t", "decision": "x"}])
        b = make("ui", decisions=[{"topic": "t", "decision": "y"}])
        found = find_contradictions([a, b, b])
        self.assertEqual([c["code"] for c in found], ["decision_conflict"])


if __name__ == "__main__":
    unittest.main()
