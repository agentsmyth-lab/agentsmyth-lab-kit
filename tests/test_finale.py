import json
import tempfile
import unittest
from pathlib import Path

from labkit.finale import figures


class FinaleTests(unittest.TestCase):
    def evaluate(self, rows):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "manifest.json").write_text(json.dumps({
                "schema": "season-finale-v1", "status": "draft", "through": "2026-11-23", "eligible": len(rows)}))
            (root / "events.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
            return figures(root)

    def row(self, **fields):
        return {"event": "ABC/2026-11-05", "agent": "up", "baseline": "missing", "move": "up", "relative_move": "pending",
                "call_group": "positive_guidance", "neutral_evidence": None, "estimates": {}, **fields}

    def test_pending_and_flat_keep_call_out_of_accuracy(self):
        for move in ("pending", "flat"):
            result = self.evaluate([self.row(move=move)])
            self.assertEqual(result["calls"]["agent"]["called"], 1)
            self.assertEqual(result["calls"]["agent"]["graded"], 0)
            self.assertFalse(result["groups"])

    def test_replay_keeps_actual_abstention(self):
        result = self.evaluate([self.row(agent="neutral", call_group=None, neutral_evidence="positive_only")])
        self.assertEqual(result["neutral"]["positive_only"]["up"], 1)
        self.assertEqual(result["calls"]["agent"]["called"], 0)

    def test_paired_and_relative_questions_have_their_own_denominators(self):
        r = self.evaluate([self.row(baseline="down", relative_move="down"),
                           self.row(event="DEF/2026-11-05", relative_move="flat")])
        self.assertEqual(r["matched"], {"graded": 1, "agent": 1, "baseline": 0})
        self.assertEqual(r["relative"]["agent"], {"graded": 1, "right": 0})
        self.assertEqual(r["relative"]["baseline"], {"graded": 1, "right": 1})

    def test_duplicate_event_fails(self):
        with self.assertRaises(ValueError):
            self.evaluate([self.row(), self.row()])

    def test_tied_estimates_and_consensus_beat_count_separately(self):
        comparison = {"consensus": "tie", "beat": True}
        result = self.evaluate([self.row(estimates={"eps": comparison})])
        self.assertEqual(result["estimates"]["eps"], {
            "consensus": {"tie": 1}, "beat": 1})

    def test_reasoning_split_uses_the_reaction_close(self):
        result = self.evaluate([self.row(event="ABC/2026-11-04", reaction_date="2026-11-05")])
        self.assertEqual(result["groups"]["positive_guidance"]["after_nov4"]["right"], 1)

    def test_interim_followup_distinguishes_abstentions_from_missing_forecasts(self):
        from labkit.finale_diagnostics import interim_followup
        rows = [
            self.row(reaction_date="2026-11-13", baseline="down"),
            self.row(reaction_date="2026-11-16", agent="neutral", assessment="down",
                     baseline="up", call_group=None),
            self.row(reaction_date="2026-11-16", agent="missing", baseline="up", call_group=None),
            self.row(reaction_date=None, move="pending"),
        ]
        result = interim_followup(rows)
        self.assertEqual(result["through_interim"]["positive_guidance"], {"graded": 1, "right": 1})
        self.assertEqual(result["after_interim"]["baseline"], {"graded": 2, "right": 2})
        self.assertEqual(result["after_interim"]["baseline_on_agent_abstentions"], {"graded": 1, "right": 1})
        self.assertEqual(result["after_interim"]["initial_call_moved_to_neutral"], {"graded": 1, "right": 0})

    def test_unavailable_evidence_does_not_become_no_evidence(self):
        result = self.evaluate([self.row(agent="neutral", call_group=None, neutral_evidence="unavailable")])
        self.assertEqual(result["neutral"], {"unavailable": {"up": 1}})

    def test_rank_metrics_count_ties_and_flat_outcomes(self):
        from labkit.finale_diagnostics import score_tables
        from labkit.season import BANDS
        bands = {name: dict(up=0, down=0, flat=0, sum=0, median=None) for name, _ in BANDS}
        bands["35-45"].update(up=1, down=1)
        bands["55-65"].update(up=1, flat=1)
        sample = {"bands": bands, "thresholds": [], "centered_sums": {"pearson": [1, 1, 0]},
                  "ranking_totals": {"concordant_twice": 3, "positive_precision_sum": 1 + 2/3,
                                     "negative_precision_sum": 1/2}}
        ranking = score_tables({"agent": sample}, 4)["agent"]["ranking"]
        self.assertEqual((ranking["n"], ranking["graded"], ranking["auc"]), (4, 3, 0.75))
        self.assertEqual(ranking["ap_up"], [0.833, 0.667])

    def test_missing_optional_comparison_and_scaled_outcome_stay_visible(self):
        q = {"consensus": "agent", "other_reference": "unavailable", "beat": True}
        result = self.evaluate([self.row(scaled_move="inside", estimates={"eps": q},
                                         estimate_screen={"eps": "paired"})])
        self.assertEqual(result["estimates"]["eps"]["other_reference"], {"unavailable": 1})
        self.assertEqual(result["scaled_reactions"]["agent"]["up"], {"inside": 1})

    def test_pool_refuses_a_missing_scored_event(self):
        from labkit.finale_diagnostics import check_score_counts
        rows = [self.row(baseline="up", assessment="up")]
        from labkit.season import BANDS
        pool = {s: {"bands": {name: dict(up=0, down=0, flat=0) for name, _ in BANDS}}
                for s in ("agent", "baseline", "assessment")}
        for system in pool.values():
            system["bands"]["55-65"]["up"] = 1
        check_score_counts(pool, rows)
        pool["assessment"]["bands"]["55-65"]["up"] = 0
        with self.assertRaisesRegex(ValueError, "disagree"):
            check_score_counts(pool, rows)

    def test_guidance_counts_items_once_and_releases_separately(self):
        r = self.row(reaction_date="2026-11-05", guidance_items={"raise": {"raise": 2, "hold": 1}})
        result = self.evaluate([r])["management_guidance"]
        self.assertEqual(result["releases"], 1)
        self.assertEqual(result["actions"]["raise"], {"raise": 2, "hold": 1})
        self.assertEqual(result["by_reaction_date"]["after_nov4"], result["actions"])

    def test_initially_bullish_replay_can_overlap_a_neutral_evidence_category(self):
        r = self.row(reaction_date="2026-11-05", agent="neutral", assessment="up", call_group=None,
                     neutral_evidence="both", positive_guidance_contributed=True)
        result = self.evaluate([r])
        self.assertEqual(result["initially_bullish_guidance_replay"]["after_nov4"], {"up": 1})
        self.assertEqual(result["calls"]["agent"]["neutral"], 1)

    def test_two_sided_replay_counts_winners_given_up_and_new_misses(self):
        rows = [
            self.row(event="ABC/2026-11-12", reaction_date="2026-11-13", call_group=None,
                     call_review="bull_no_positive_guidance", operating_metric_supports_call=True),
            self.row(event="DEF/2026-11-13", reaction_date="2026-11-16", agent="down", call_group=None,
                     call_review="bear_in_line", operating_metric_supports_call=False),
            self.row(event="GHI/2026-11-16", reaction_date="2026-11-16", agent="neutral", assessment="up",
                     call_group=None, neutral_evidence="positive_only", positive_guidance_contributed=True, move="down"),
            self.row(event="JKL/2026-11-17", move="pending", call_group=None,
                     call_review="bull_no_positive_guidance", operating_metric_supports_call=True),
        ]
        result = self.evaluate(rows)
        full = result["call_review_replay"]["season"]
        self.assertEqual(full["policies"]["official"], {"called": 3, "graded": 2, "right": 1})
        self.assertEqual(full["policies"]["combined"], {"called": 1, "graded": 1, "right": 0})
        self.assertEqual(full["withheld"]["bull_no_positive_guidance"]["wins_forgone"], 1)
        self.assertEqual(full["withheld"]["bear_in_line"]["misses_avoided"], 1)
        later = result["call_review_replay"]["after_interim"]
        self.assertEqual(later["eligible"], 2)
        self.assertNotIn("bull_no_positive_guidance", later["withheld"])
        self.assertEqual(result["calls"]["agent"]["neutral"], 1)

    def test_score_fields_follow_the_interim_call_boundaries(self):
        from labkit.finale import _event_directions
        for score, call, native in [(39, "down", "down"), (40, "down", "neutral"),
                                    (45, "down", "neutral"), (46, "neutral", "neutral"),
                                    (54, "neutral", "neutral"), (55, "up", "neutral"),
                                    (60, "up", "neutral"), (61, "up", "up")]:
            row = _event_directions({"agent": {"status": "scored", "assessment_score": score,
                                               "evidence_adjusted_score": 50},
                                     "baseline": {"status": "scored", "assessment_score": score}})
            self.assertEqual((row["agent"], row["assessment"], row["baseline"], row["baseline_native"]),
                             ("neutral", call, call, native))

    def test_public_season_files_use_the_interim_score_fields(self):
        root = Path(__file__).resolve().parents[1] / "data/earnings-season-2026-q3"
        fields = {"event", "release_date", "reaction_date", "agent", "baseline",
                  "move", "relative_move", "sector_move", "call_group", "neutral_evidence", "estimate_screen",
                  "estimates", "scaled_move", "guidance_items", "positive_guidance_contributed", "call_review",
                  "operating_metric_supports_call"}
        screens = {"paired", "no_forecast", "unmatched_consensus_or_setup",
                   "unmatched_reported_result", "no_comparable_house_estimate"}
        for line in (root / "events.jsonl").read_text().splitlines():
            row = json.loads(line)
            self.assertLessEqual(set(row), fields)
            self.assertRegex(row["event"], r"^[A-Z0-9.-]+/\d{4}-\d{2}-\d{2}$")
            for name, scores in (("agent", {"assessment_score", "evidence_adjusted_score"}),
                                 ("baseline", {"assessment_score"})):
                record = row[name]
                self.assertIn(record["status"], {"scored", "missing"})
                if record["status"] == "missing":
                    self.assertEqual(set(record), {"status"})
                    continue
                self.assertEqual(set(record), {"status"} | scores)
                for field in scores:
                    self.assertIs(type(record[field]), int)
                    self.assertTrue(0 <= record[field] <= 100)
            for name in ("move", "relative_move", "sector_move"):
                self.assertIn(row[name], {"up", "down", "flat", "pending"})
            self.assertEqual(set(row["estimate_screen"]), {"eps", "revenue"})
            self.assertLessEqual(set(row["estimate_screen"].values()), screens)
            for estimate in row["estimates"].values():
                self.assertTrue({"consensus", "beat"} <= set(estimate) <= {"consensus", "beat", "range_position"})
        from labkit.season import BANDS, HALF_WIDTHS
        pooled = json.loads((root / "score-distributions.json").read_text())
        self.assertEqual(set(pooled), {"agent", "baseline", "assessment"})
        for name, system in pooled.items():
            expected_fields = {"bands", "thresholds", "ranking_totals", "centered_sums"}
            if name in {"agent", "baseline"}:
                expected_fields.add("large_moves")
                self.assertEqual(set(system["large_moves"]), {"graded", "right"})
            self.assertEqual(set(system), expected_fields)
            self.assertEqual(set(system["ranking_totals"]),
                             {"concordant_twice", "positive_precision_sum", "negative_precision_sum"})
            self.assertEqual(set(system["centered_sums"]), {"pearson", "spearman"})
            self.assertEqual(set(system["bands"]), {name for name, _ in BANDS})
            for band in system["bands"].values():
                self.assertEqual(set(band), {"up", "down", "flat", "sum", "median"})
            self.assertEqual([r["width"] for r in system["thresholds"]], list(HALF_WIDTHS))
            for threshold in system["thresholds"]:
                self.assertEqual(set(threshold), {"width", "called_settled", "graded", "right"})
