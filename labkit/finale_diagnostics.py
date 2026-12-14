"""Season diagnostics from anonymous score counts and dated call outcomes."""
import math
import random
from collections import Counter, defaultdict

from . import season


def check_score_counts(summary, rows):
    """Reconcile aggregated direction and outcome counts with the season records."""
    for system in ("agent", "baseline", "assessment"):
        expected = Counter((r[system], r["move"]) for r in rows
                           if r[system] in ("up", "down", "neutral") and r["move"] != "pending")
        actual = Counter()
        bands = summary[system]["bands"]
        for (name, _), direction in zip(season.BANDS, ("down", "down", "neutral", "up", "up")):
            for outcome in ("up", "down", "flat"):
                count = bands[name][outcome]
                if type(count) is not int or count < 0:
                    raise ValueError("invalid pooled outcome count")
                actual[direction, outcome] += count
        if actual != expected:
            raise ValueError("pooled counts disagree with settled event directions")


def score_tables(summary, eligible):
    tables = {}
    for system, data in summary.items():
        bands = []
        down = flat = up = 0
        for name, _ in season.BANDS:
            band = data["bands"][name]
            n = band["up"] + band["down"] + band["flat"]
            up += band["up"]
            down += band["down"]
            flat += band["flat"]
            bands.append({"band": name, "n": n, "up": band["up"],
                          "mean_pct": round(band["sum"] / n, 2) if n else None,
                          "median_pct": band["median"]})
        graded = up + down
        ranking = {"n": graded + flat, "graded": graded}
        for method, (xx, yy, xy) in data["centered_sums"].items():
            ranking[method] = round(xy / math.sqrt(xx * yy), 3) if xx and yy else None
        if up and down:
            totals = data["ranking_totals"]
            ranking["auc"] = round(totals["concordant_twice"] / (2 * up * down), 3)
            for key, numerator, n in (("ap_up", "positive_precision_sum", up),
                                      ("ap_down", "negative_precision_sum", down)):
                ranking[key] = [round(totals[numerator] / n, 3), round(n / graded, 3)]
        curve = []
        for row in data["thresholds"]:
            curve.append({**row, "coverage_pct": season.pct(row["called_settled"], eligible)})
        tables[system] = {"ranking": ranking, "curve": curve, "bands": bands}
        if "large_moves" in data:
            total = next(row for row in curve if row["width"] == 5)
            large = data["large_moves"]
            small_n = total["graded"] - large["graded"]
            small_right = total["right"] - large["right"]
            if not (0 <= large["right"] <= large["graded"] and 0 <= small_right <= small_n):
                raise ValueError("reaction size counts disagree with the season totals")
            tables[system]["reaction_size"] = {
                "under_5_pct": {"graded": small_n, "right": small_right},
                "at_least_5_pct": large,
            }
    return tables


def outcomes_by_call(rows):
    result = {}
    for system in ("agent", "baseline", "assessment", "baseline_native"):
        matrix = defaultdict(Counter)
        for r in rows:
            matrix[r[system]][r["move"]] += 1
        dn, up = matrix["down"], matrix["up"]
        bear_n = dn["down"] + up["down"]
        bull_n = up["up"] + dn["up"]
        bal = (up["up"] / bull_n + dn["down"] / bear_n) / 2 if bull_n and bear_n else None
        result[system] = {"matrix": matrix, "balanced_accuracy": round(bal, 4) if bal is not None else None}
    return result


def interim_followup(rows):
    """Grade the same selections on either side of the November 13 reaction close."""
    windows = {"through_interim": {}, "after_interim": {}}
    for row in rows:
        if row["move"] not in ("up", "down"):
            continue
        window = windows["through_interim" if row["reaction_date"] <= "2026-11-13" else "after_interim"]
        calls = {"agent": row["agent"], "baseline": row["baseline"]}
        if row["agent"] == "neutral":
            calls["initial_call_moved_to_neutral"] = row["assessment"]
            calls["baseline_on_agent_abstentions"] = row["baseline"]
        if row["call_group"] in {"positive_guidance", "adverse_comparison"}:
            calls[row["call_group"]] = row["agent"]
        for group, direction in calls.items():
            if direction in ("up", "down"):
                counts = window.setdefault(group, Counter())
                counts["graded"] += 1
                counts["right"] += direction == row["move"]
    return windows


def by_reaction_date(rows):
    days = defaultdict(Counter)
    for r in rows:
        if r["move"] == "pending":
            continue
        d = days[r["reaction_date"]]
        d["events"] += 1
        for system in ("agent", "baseline"):
            if r[system] in ("up", "down") and r["move"] != "flat":
                d[system + "_n"] += 1
                d[system + "_right"] += r[system] == r["move"]
    ordered = [v for _, v in sorted(days.items())]
    samples = defaultdict(list)
    rng = random.Random(season.BOOTSTRAP_SEED)
    for _ in range(season.BOOTSTRAP_DRAWS):
        sample = [rng.choice(ordered) for _ in ordered]
        rates = {}
        for system in ("agent", "baseline"):
            n = sum(d[system + "_n"] for d in sample)
            if n:
                rates[system] = 100 * sum(d[system + "_right"] for d in sample) / n
                samples[system].append(rates[system])
        if len(rates) == 2:
            samples["gap"].append(rates["agent"] - rates["baseline"])
    loo = {}
    for system in ("agent", "baseline"):
        n = sum(d[system + "_n"] for d in ordered)
        right = sum(d[system + "_right"] for d in ordered)
        values = [100 * (right - d[system + "_right"]) / (n - d[system + "_n"])
                  for d in ordered if n > d[system + "_n"]]
        loo[system] = [round(min(values), 1), round(max(values), 1)] if values else None
    return {"days": days, "ci95_pct": {s: list(season._ci(v)) for s, v in samples.items()}, "omit_one_day_pct": loo}
