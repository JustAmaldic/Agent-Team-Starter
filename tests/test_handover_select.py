import unittest

from ats_modules.handover import relevant_items, select, stale_reasons
from ats_modules.handover.select import newest_per_node, upstream_depths
from handover_fixtures import HEAD, PLAN, make

PROVIDED = {"contract": "orders_schema", "role": "provided", "version": "1.0.0", "digest": "aa11bb22"}


def sample():
    return [
        make("contracts", interfaces=[PROVIDED, {"contract": "other", "role": "provided", "version": "3"}],
             decisions=[{"topic": "naming", "decision": "snake_case fields"}],
             test_results=[{"command": "unittest contracts", "status": "passed"}],
             files_changed=["src/contracts/orders.json"]),
        make("api", decisions=[{"topic": "pagination", "decision": "cursor based"}],
             assumptions=["ids are opaque"], files_changed=["src/api/orders.py", "src/ui/shared.js"],
             test_results=[{"command": "unittest api", "status": "failed", "summary": "1 failure"}],
             open_risks=[{"text": "no rate limit", "paths": ["src/api/orders.py"]}],
             blockers=[{"id": "b1", "text": "staging db missing", "status": "open"},
                       {"id": "b2", "text": "old blocker", "status": "resolved"}],
             follow_ups=[{"text": "render next_cursor", "for_node": "ui"}, {"text": "tune api cache", "for_node": "docs"}]),
        make("docs", work_done=["wrote the intro"], files_changed=["docs/intro.md"],
             open_risks=[{"text": "screenshots outdated", "paths": ["src/ui/orders.js"]}, {"text": "typos in docs"}],
             blockers=[{"id": "b3", "text": "waiting for orders_schema review", "status": "open"}],
             decisions=[{"topic": "tone", "decision": "formal"}]),
    ]


class SelectionTests(unittest.TestCase):
    def ids(self, consumer, handovers=None, **kw):
        result = select(PLAN, consumer, handovers or sample(), **kw)
        return result, {i["id"] for i in result["selected"]}

    def test_upstream_is_transitive_with_distances(self):
        self.assertEqual(upstream_depths(PLAN, "ui"), {"api": 1, "contracts": 2})
        self.assertEqual(upstream_depths(PLAN, "docs"), {})

    def test_consumer_gets_upstream_contracts_and_decisions_not_the_rest(self):
        result, ids = self.ids("ui")
        self.assertIn("contracts:interfaces:0", ids)            # required contract
        self.assertNotIn("contracts:interfaces:1", ids)         # contract ui does not require
        self.assertIn("api:decisions:0", ids)                   # upstream decision
        self.assertIn("contracts:decisions:0", ids)             # transitive upstream
        self.assertIn("api:test_results:0", ids)                # failed upstream test
        self.assertIn("api:blockers:0", ids)                    # open blocker
        self.assertNotIn("api:blockers:1", ids)                 # resolved blocker
        self.assertIn("api:follow_ups:0", ids)                  # addressed to ui
        self.assertNotIn("api:follow_ups:1", ids)               # addressed to docs
        self.assertIn("api:files_changed:1", ids)               # touches src/ui/
        self.assertNotIn("api:files_changed:0", ids)            # api's own file, not ui's
        self.assertNotIn("docs:decisions:0", ids)               # not upstream, no path or contract hit
        self.assertNotIn("docs:work_done:0", ids)
        self.assertIn("docs:open_risks:0", ids)                 # non-upstream risk touching src/ui
        self.assertNotIn("docs:open_risks:1", ids)              # unrelated risk

    def test_blocker_mentioning_a_required_contract_reaches_non_upstream_consumer(self):
        _, ids = self.ids("ui")
        self.assertIn("docs:blockers:0", ids)                   # names orders_schema which ui requires

    def test_nothing_upstream_means_only_path_and_contract_hits(self):
        _, ids = self.ids("docs")
        self.assertEqual(ids, {"api:follow_ups:1"})       # the only item addressed to docs
        hit = sample() + [make("api", files_changed=["docs/api.md"])]
        _, ids = self.ids("docs", hit)
        self.assertEqual(ids, {"api:files_changed:0"})

    def test_brief_is_compact_untrusted_and_bounded(self):
        result, _ = self.ids("ui", budget_chars=500)
        self.assertLessEqual(len(result["brief"]), 500)
        self.assertEqual(result["chars"], len(result["brief"]))
        self.assertIn("untrusted context", result["brief"])
        self.assertIn("Brief for node ui", result["brief"])
        self.assertTrue(any(d["reason"] == "budget" for d in result["dropped"]))

    def test_budget_keeps_the_most_important_items(self):
        full, _ = self.ids("ui", budget_chars=100000)
        self.assertEqual(full["dropped"], [])
        tight, ids = self.ids("ui", budget_chars=len(full["brief"]) - 150)
        self.assertIn("contracts:interfaces:0", ids)
        self.assertIn("api:blockers:0", ids)
        dropped = [d["id"] for d in tight["dropped"]]
        self.assertTrue(dropped)
        priorities = {i["id"]: i["priority"] for i in relevant_items(PLAN, "ui", sample())}
        self.assertGreaterEqual(min(priorities[d] for d in dropped), max(priorities[i] for i in ids) - 1)

    def test_token_budget_includes_the_fixed_note(self):
        result, _ = self.ids("ui", budget_tokens=150, budget_chars=100000)
        self.assertLessEqual(result["tokens"], 150)
        self.assertTrue(result["selected"])
        result, _ = self.ids("ui", budget_tokens=150, budget_chars=100000, estimator=len)
        self.assertEqual(result["selected"], [])      # a pluggable estimator changes what fits
        tiny, ids = self.ids("ui", budget_tokens=10)
        self.assertEqual(ids, set())                  # even the untrusted-context note is kept, nothing else fits
        self.assertTrue(all(d["reason"] == "budget" for d in tiny["dropped"]))

    def test_stale_handover_is_excluded_and_reported(self):
        def stale(h):
            return stale_reasons(h, PLAN, current_base=HEAD, is_ancestor=lambda *a: True,
                                 registry={"orders_schema": {"version": "2.0.0", "digest": None, "owner": "contracts"}})
        result, ids = self.ids("ui", stale=stale)
        self.assertNotIn("contracts:interfaces:0", ids)
        self.assertEqual([e["node"] for e in result["excluded_handovers"]], ["contracts"])
        self.assertIn("contract_superseded", result["excluded_handovers"][0]["reasons"])
        self.assertTrue(any(d == {"id": "contracts:interfaces:0", "reason": "stale"} for d in result["dropped"]))

    def test_conflicts_are_flagged_in_the_brief(self):
        hs = sample() + [make("ui", decisions=[{"topic": "pagination", "decision": "offset based"}])]
        result, _ = self.ids("ui", hs)
        self.assertEqual([c["code"] for c in result["conflicts"]], ["decision_conflict"])
        self.assertIn("decision_conflict", result["brief"])

    def test_missing_upstream_handovers_are_listed(self):
        result, _ = self.ids("ui", [h for h in sample() if h["producer"]["node_id"] != "api"])
        self.assertEqual(result["missing_upstream"], ["api"])

    def test_newest_handover_of_a_node_wins(self):
        old = make("api", created_at="2026-12-21T08:00:00+00:00", decisions=[{"topic": "t", "decision": "old"}])
        new = make("api", created_at="2026-12-21T09:00:00+00:00", decisions=[{"topic": "t", "decision": "new"}])
        self.assertEqual(newest_per_node([new, old]), [new])
        _, ids = self.ids("ui", [old, new])
        text = select(PLAN, "ui", [old, new])["brief"]
        self.assertIn("new", text)
        self.assertNotIn("old", text.split("Brief for node ui.")[1])

    def test_node_ids_match_as_whole_words_only(self):
        def ids_for(text):
            extra = make("docs", blockers=[{"id": "x", "text": text, "status": "open"}])
            return {s["id"] for s in select(PLAN, "ui", [extra], budget_chars=100000)["selected"]}
        self.assertEqual(ids_for("rework the ui-kit tokens"), set())
        self.assertEqual(ids_for("build the guide for api consumers"), set())
        self.assertEqual(ids_for("the ui screen is blocked"), {"docs:blockers:0"})
        self.assertEqual(ids_for("Waiting on (orders_schema) review"), {"docs:blockers:0"})
        self.assertEqual(ids_for("orders_schema_v2 notes"), set())

    def test_unknown_consumer_and_self_are_handled(self):
        with self.assertRaises(ValueError):
            select(PLAN, "nope", sample())
        _, ids = self.ids("api")
        self.assertFalse([i for i in ids if i.startswith("api:")])


if __name__ == "__main__":
    unittest.main()
