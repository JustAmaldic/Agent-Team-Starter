import json
import unittest

from ats_modules.handover import (aggregate_completeness, completeness, estimate_tokens, information_loss,
                                  render, report, rework_attribution, select, token_usage)
from ats_modules.handover.metrics import rework_events, selection_record, subtask_nodes
from handover_fixtures import PLAN, make
from test_handover_select import sample


def selections(budget):
    return {n["id"]: select(PLAN, n["id"], sample(), budget_chars=budget) for n in PLAN["tasks"]}


class CompletenessTests(unittest.TestCase):
    def test_single_handover(self):
        full = completeness(make("api", decisions=[{"topic": "t", "decision": "d"}]))
        self.assertTrue(full["fields"]["decisions"])
        self.assertFalse(full["fields"]["blockers"])
        self.assertEqual((full["filled"], full["total"]), (4, 11))   # task, work, files, decisions
        self.assertEqual(full["ratio"], round(4 / 11, 3))

    def test_aggregate_per_field_and_producer(self):
        agg = aggregate_completeness(sample())
        self.assertEqual(agg["handovers"], 3)
        self.assertEqual(agg["per_field"]["task_received"], {"filled": 3, "ratio": 1.0})
        self.assertEqual(agg["per_field"]["assumptions"]["filled"], 1)
        self.assertEqual(agg["per_field"]["blockers"]["ratio"], round(2 / 3, 3))
        self.assertEqual(set(agg["per_producer"]), {"contracts", "api", "docs"})
        self.assertEqual(aggregate_completeness([])["overall"], None)


class TokenTests(unittest.TestCase):
    def test_selection_is_cheaper_than_full_handovers(self):
        usage = token_usage(sample(), selections(3000))
        self.assertLess(usage["selection"], usage["full"])
        self.assertGreater(usage["saved_ratio"], 0)
        self.assertEqual(set(usage["per_consumer"]), {"contracts", "api", "ui", "docs"})

    def test_estimator_is_pluggable(self):
        default = token_usage(sample(), selections(3000))
        double = token_usage(sample(), selections(3000), estimator=lambda text: len(text))
        self.assertGreater(double["full"], default["full"] * 3)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("abcde"), 2)


class LossTests(unittest.TestCase):
    def test_no_loss_with_a_big_budget(self):
        loss = information_loss(select(PLAN, "ui", sample(), budget_chars=100000))
        self.assertEqual((loss["lost"], loss["loss_ratio"]), (0, 0.0))
        self.assertEqual(loss["relevant"], loss["delivered"])

    def test_budget_drops_count_as_loss_with_ids(self):
        full = select(PLAN, "ui", sample(), budget_chars=100000)
        tight = select(PLAN, "ui", sample(), budget_chars=len(full["brief"]) - 200)
        loss = information_loss(tight)
        self.assertGreater(loss["lost"], 0)
        self.assertEqual(loss["relevant"], len(full["selected"]))
        self.assertEqual(loss["lost"] + loss["delivered"], loss["relevant"])
        self.assertEqual(len(loss["lost_ids"]), loss["lost"])
        self.assertEqual(loss["loss_ratio"], round(loss["lost"] / loss["relevant"], 3))

    def test_entries_omitted_by_the_builder_count_as_loss(self):
        hs = sample()
        hs[1] = make("api", work_done=["x"] * 24, decisions=[{"topic": "pagination", "decision": "cursor based"}])
        result = select(PLAN, "ui", hs, budget_chars=100000)
        self.assertEqual(result["omitted"], {"api": {"work_done": 4}})
        loss = information_loss(result)
        self.assertEqual((loss["lost_budget"], loss["lost_omitted"], loss["lost"]), (0, 4, 4))
        self.assertEqual(loss["loss_ratio"], round(4 / loss["relevant"], 3))
        self.assertEqual(information_loss(selection_record(result)), loss)
        # omitted entries of a node that is not upstream are not counted against this consumer
        self.assertEqual(information_loss(select(PLAN, "docs", hs, budget_chars=100000))["lost_omitted"], 0)

    def test_stale_exclusion_is_not_counted_as_loss(self):
        result = select(PLAN, "ui", sample(), budget_chars=100000,
                        stale=lambda h: [{"code": "x", "severity": "stale", "detail": ""}]
                        if h["producer"]["node_id"] == "api" else [])
        loss = information_loss(result)
        self.assertEqual(loss["lost"], 0)
        self.assertGreater(loss["stale_excluded"], 0)

    def test_event_sized_record_gives_the_same_answer(self):
        tight = select(PLAN, "ui", sample(), budget_chars=600)
        record = selection_record(tight)
        self.assertNotIn("brief", record)
        self.assertEqual(information_loss(record), information_loss(tight))
        json.dumps(record)


class ReworkTests(unittest.TestCase):
    LOSSES = {"api": {"lost": 0, "missing_upstream": []}, "ui": {"lost": 3, "missing_upstream": []},
              "docs": {"lost": 0, "missing_upstream": ["api"]}, "contracts": {"lost": 0, "missing_upstream": []}}

    def events(self):
        return [
            {"event_type": "subtask_completed", "subtask": 3, "summary": "Build the orders screen"},
            {"event_type": "gate_repair", "subtask": 3},
            {"event_type": "review_result", "subtask": 3, "approved": False},
            {"event_type": "review_result", "subtask": 3, "approved": True},      # not rework
            {"event_type": "review_result", "subtask": 2, "approved": False},     # api: no loss
            {"event_type": "gate_repair", "subtask": 4},                          # docs: missing handover
            {"event_type": "planning_retry"},                                     # task-level
            {"event_type": "rechecked", "subtask": 9},                            # unknown part
            {"event_type": "usage", "subtask": 3},
        ]

    def test_rework_events_are_recognised(self):
        self.assertEqual(rework_events(self.events()), [
            ("gate_repair", 3), ("revision_cycle", 3), ("revision_cycle", 2), ("gate_repair", 4),
            ("planning_retry", None), ("rechecked", 9)])

    def test_subtask_mapping_prefers_events_over_plan_order(self):
        self.assertEqual(subtask_nodes(PLAN, []), {1: "contracts", 2: "api", 3: "ui", 4: "docs"})
        swapped = [{"event_type": "subtask_completed", "subtask": 1, "summary": "Build the orders screen"}]
        self.assertEqual(subtask_nodes(PLAN, swapped)[1], "ui")

    def test_attribution_rule(self):
        result = rework_attribution(self.events(), PLAN, self.LOSSES)
        self.assertEqual((result["rework_events"], result["attributed"], result["without_loss"],
                          result["unattributed"]), (6, 3, 1, 2))
        self.assertEqual(result["by_part"]["ui"], {"had_loss": True, "gate_repair": 1, "planning_retry": 0,
                                                   "rechecked": 0, "revision_cycle": 1})
        self.assertTrue(result["by_part"]["docs"]["had_loss"])
        self.assertFalse(result["by_part"]["api"]["had_loss"])
        self.assertEqual((result["parts_with_loss"], result["parts_without_loss"]), (2, 2))
        self.assertEqual(result["rate_with_loss"], 1.5)
        self.assertEqual(result["rate_without_loss"], 0.5)

    def test_explicit_mapping_and_empty_input(self):
        result = rework_attribution([{"event_type": "gate_repair", "subtask": 1}], PLAN, self.LOSSES,
                                    node_by_subtask={1: "ui"})
        self.assertEqual(result["attributed"], 1)
        empty = rework_attribution([], PLAN, {})
        self.assertEqual((empty["rework_events"], empty["rate_with_loss"], empty["rate_without_loss"]), (0, None, None))


class ReportTests(unittest.TestCase):
    def test_report_is_json_and_renders_short_text(self):
        events = [{"event_type": "gate_repair", "subtask": 3}]
        data = report(PLAN, sample(), events, budget_chars=700)
        json.dumps(data)
        self.assertEqual(set(data), {"completeness", "tokens", "information_loss", "rework"})
        self.assertGreater(data["information_loss"]["lost"], 0)
        text = render(data)
        self.assertIn("# Handover report", text)
        self.assertIn("Information loss", text)
        self.assertIn("Rework: 1 events", text)
        self.assertLess(len(text.splitlines()), 20)

    def test_report_with_precomputed_selections(self):
        data = report(PLAN, sample(), selections=selections(100000))
        self.assertEqual(data["information_loss"]["lost"], 0)
        self.assertEqual(data["rework"]["rework_events"], 0)


if __name__ == "__main__":
    unittest.main()
