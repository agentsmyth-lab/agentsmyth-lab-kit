"""Count the season's issued directions, paired business estimates and neutral-call replay."""
import json
from collections import Counter
from datetime import date
from pathlib import Path

from . import season


def guidance_actions(events):
    counts = {}
    by_period = {}
    releases = raise_releases = 0
    actions = {"raise", "hold", "cut"}
    for row in events:
        items = row.get("guidance_items")
        if not items:
            continue
        if row["agent"] in ("missing", "late"):
            raise ValueError("guidance item without a timely forecast")
        releases += 1
        raise_releases += bool(items.get("raise"))
        close = row.get("reaction_date")
        period = ("through_nov4" if close <= "2026-11-04" else "after_nov4") if close else "undated"
        window = by_period.setdefault(period, {})
        for predicted, outcomes in items.items():
            for observed, n in outcomes.items():
                if predicted not in actions or observed not in actions or type(n) is not int or n <= 0:
                    raise ValueError("invalid guidance action count")
                counts.setdefault(predicted, Counter())[observed] += n
                window.setdefault(predicted, Counter())[observed] += n
    return {"releases": releases, "raise_releases": raise_releases, "actions": counts, "by_reaction_date": by_period}


def call_review_replay(events):
    """Replay the two interim comparison groups against the unchanged season calls."""
    windows = {}
    for row in events:
        official = row["agent"]
        basis = row.get("call_review")
        if basis is not None:
            expected = {"bull_no_positive_guidance": "up", "bear_in_line": "down"}.get(basis)
            if expected is None or expected != official or row["call_group"] is not None:
                raise ValueError("call review conflicts with official call or reasoning group")
            if "operating_metric_supports_call" in row and type(row["operating_metric_supports_call"]) is not bool:
                raise ValueError("invalid operating evidence flag")
        added = official == "neutral" and row.get("assessment") == "up" and row.get("positive_guidance_contributed") is True
        held = "neutral" if basis else official
        policies = {"official": official, "withhold": held, "combined": "up" if added else held}
        move = row["move"]
        close = row.get("reaction_date")
        periods = ["season"]
        if close and close > "2026-11-04":
            periods.append("after_nov4")
        if close and close > "2026-11-13":
            periods.append("after_interim")
        for period in periods:
            window = windows.setdefault(period, {"eligible": 0, "policies": {}, "withheld": {}})
            window["eligible"] += 1
            for name, direction in policies.items():
                tally = window["policies"].setdefault(name, Counter())
                if direction in ("up", "down"):
                    tally["called"] += 1
                    if move in ("up", "down"):
                        tally["graded"] += 1
                        tally["right"] += direction == move
            if basis:
                group = window["withheld"].setdefault(basis, Counter())
                group["calls"] += 1
                if "operating_metric_supports_call" in row:
                    group["operating_metric_checked"] += 1
                    group["operating_metric_supports_call"] += row["operating_metric_supports_call"]
                if move in ("up", "down"):
                    group["wins_forgone"] += official == move
                    group["misses_avoided"] += official != move
    return windows


def _event_directions(row):
    agent, baseline = row["agent"], row["baseline"]
    if isinstance(agent, str) and isinstance(baseline, str):
        return row  # Earlier season drafts supplied the directions directly.

    def direction(record, field, rule=season.call):
        if not isinstance(record, dict):
            raise ValueError("expected a forecast record")
        if record.get("status") in {"missing", "late"} and set(record) == {"status"}:
            return record["status"]
        if record.get("status") != "scored" or field not in record:
            raise ValueError(f"invalid forecast record for {field}")
        label = rule(season._score(record, field))
        return {"bullish": "up", "bearish": "down", "neutral": "neutral"}[label]

    return {**row, "agent": direction(agent, "evidence_adjusted_score"),
            "assessment": direction(agent, "assessment_score"),
            "baseline": direction(baseline, "assessment_score"),
            "baseline_native": direction(baseline, "assessment_score", season.wide_call)}


def figures(directory: Path) -> dict:
    meta = json.loads((directory / "manifest.json").read_text())
    if meta["schema"] != "season-finale-v1" or meta["status"] not in {"draft", "frozen"}:
        raise ValueError("unrecognized dataset")
    cutoff = date.fromisoformat(meta["through"])
    events = [_event_directions(json.loads(line)) for line in (directory / "events.jsonl").read_text().splitlines()]
    if len(events) != meta["eligible"] or len({r["event"] for r in events}) != len(events):
        raise ValueError("duplicate or missing eligible event")
    calls = {system: Counter() for system in ("agent", "baseline")}
    pairs = {}
    groups = {}
    neutral = {}
    neutral_periods = {}
    initially_bullish_replay = {}
    screens = {}
    scaled = {}
    outcomes = Counter()
    matched = Counter()
    sector = {system: Counter() for system in calls}
    relative = {system: Counter() for system in calls}
    for r in events:
        day = date.fromisoformat(r.get("release_date") or r["event"].rsplit("/", 1)[1])
        if r.get("reaction_date") and not day <= date.fromisoformat(r["reaction_date"]) <= cutoff:
            raise ValueError("reaction date outside the release window")
        if day > cutoff:
            raise ValueError("release after cutoff")
        move = r["move"]
        if move not in {"up", "down", "flat", "pending"}:
            raise ValueError("unknown reaction")
        outcomes[move] += 1
        relative_move = r["relative_move"]
        if relative_move not in {"up", "down", "flat", "pending"}:
            raise ValueError("unknown relative reaction")
        if move == "pending" and relative_move != "pending":
            raise ValueError("relative reaction precedes settlement")
        if move in {"up", "down"} and all(r[s] in {"up", "down"} for s in calls):
            matched["graded"] += 1
            for system in calls:
                matched[system] += r[system] == move
        for system, counts in calls.items():
            direction = r[system]
            if direction not in {"up", "down", "neutral", "missing", "late"}:
                raise ValueError("unknown forecast")
            if direction in {"up", "down"}:
                counts["called"] += 1
                if r.get("sector_move") in ("up", "down"):
                    sector[system]["graded"] += 1
                    sector[system]["right"] += direction == r["sector_move"]
                if relative_move in {"up", "down"}:
                    relative[system]["graded"] += 1
                    relative[system]["right"] += direction == relative_move
                if move in {"up", "down"}:
                    counts["graded"] += 1
                    counts["right"] += direction == move
            else:
                counts[direction] += 1
        group = r["call_group"]
        if group not in {None, "positive_guidance", "adverse_comparison", "unavailable"}:
            raise ValueError("unknown reasoning group")
        if group and group != "unavailable" and r["agent"] != {"positive_guidance": "up", "adverse_comparison": "down"}[group]:
            raise ValueError("group inconsistent with direction")
        if r["agent"] in {"up", "down"} and move in {"up", "down"}:
            close = date.fromisoformat(r["reaction_date"]) if r.get("reaction_date") else day
            period = "through_nov4" if close <= date(2026, 11, 4) else "after_nov4"
            counts = groups.setdefault(group or "other", {}).setdefault(period, Counter())
            counts["graded"] += 1
            counts["right"] += move == r["agent"]
        flag = r["neutral_evidence"]
        if r["agent"] == "neutral":
            if flag not in {"positive_only", "adverse_only", "both", "neither", "unavailable"}:
                raise ValueError("neutral forecast requires an evidence category")
            neutral.setdefault(flag, Counter())[move] += 1
            if r.get("reaction_date"):
                close = date.fromisoformat(r["reaction_date"])
                period = "through_nov4" if close <= date(2026, 11, 4) else "after_nov4"
                neutral_periods.setdefault(flag, {}).setdefault(period, Counter())[move] += 1
                if r.get("positive_guidance_contributed"):
                    if r.get("assessment") != "up" or flag not in {"positive_only", "both"}:
                        raise ValueError("initially bullish guidance replay contradicts the event record")
                    initially_bullish_replay.setdefault(period, Counter())[move] += 1
        elif flag is not None:
            raise ValueError("replay applies only to neutral forecasts")
        for metric, status in r.get("estimate_screen", {}).items():
            if (status == "paired") != (metric in r["estimates"]):
                raise ValueError("estimate screening status disagrees with paired verdict")
            screens.setdefault(metric, Counter())[status] += 1
        if "scaled_move" in r:
            scaled_move = r["scaled_move"]
            if scaled_move not in {"up", "down", "inside", "unavailable"}:
                raise ValueError("unknown volatility-scaled reaction")
            for system in calls:
                scaled.setdefault(system, {}).setdefault(r[system], Counter())[scaled_move] += 1
        for metric, comparison in r["estimates"].items():
            if metric not in {"eps", "revenue"} or r["agent"] in {"missing", "late"}:
                raise ValueError("unexpected business estimate")
            counts = pairs.setdefault(metric, {})
            if comparison.get("consensus") not in {"agent", "reference", "tie"}:
                raise ValueError("unknown consensus verdict")
            # Older draft records may supply additional named comparison verdicts.
            for ref, winner in comparison.items():
                if ref in {"range_position", "beat"}:
                    continue
                if winner not in {"agent", "reference", "tie", "unavailable"}:
                    raise ValueError("unknown paired verdict")
                counts.setdefault(ref, Counter())[winner] += 1
            if "range_position" in comparison:
                position = comparison["range_position"]
                if position not in {"inside", "above", "below"}:
                    raise ValueError("invalid forecast range position")
                counts.setdefault("range_position", Counter())[position] += 1
            if type(comparison["beat"]) is not bool:
                raise ValueError("invalid beat flag")
            counts["beat"] = counts.get("beat", 0) + comparison["beat"]
    result = {"status": meta["status"], "through": meta["through"], "eligible": len(events),
            "outcomes": outcomes, "calls": calls, "matched": matched, "relative": relative, "estimates": pairs, "groups": groups, "neutral": neutral}

    if "earnings_season" in meta:
        result["earnings_season"] = meta["earnings_season"]
    if neutral_periods:
        result["neutral_periods"] = neutral_periods
    if initially_bullish_replay:
        result["initially_bullish_guidance_replay"] = initially_bullish_replay
    if any("call_review" in row for row in events):
        result["call_review_replay"] = call_review_replay(events)
    guidance = guidance_actions(events)
    if guidance["releases"]:
        result["management_guidance"] = guidance
    if screens:
        result["estimate_screen"] = screens
    if scaled:
        result["scaled_reactions"] = scaled
    summary = directory / "score-distributions.json"
    if summary.exists():
        from . import finale_diagnostics as diag
        pooled = json.loads(summary.read_text())
        diag.check_score_counts(pooled, events)
        result.update(sector=sector, by_call=diag.outcomes_by_call(events),
                      by_date=diag.by_reaction_date(events), interim_followup=diag.interim_followup(events),
                      diagnostics=diag.score_tables(pooled, len(events)),
                      compared_events=sum(bool(r["estimates"]) for r in events))
    elif meta["status"] == "frozen":
        raise ValueError("frozen dataset missing pooled score inputs")
    return result
