"""Verify the saved monthly predictions and write the report's grouped-baseline tables."""

from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import binomtest


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".work"
BENCHMARK = WORK / "temporal-same-period-extended"
FOLLOWUP = WORK / "benchmark-followup"
TABLES = ROOT / "output" / "benchmark-followup" / "tables"
KEYS = ["period", "fold", "observation_id"]
IDENTITY = ["split_group", "category", "valuation_date", "price_month_vnd"]
METHODS = ("mean", "median")
INPUT_COUNTS = (2, 6, 9)
BOOTSTRAP_DRAWS = 10_000
BOOTSTRAP_SEED = 42
FEBRUARY = "2026-02"


def read_predictions(path, assignments, variants, extra_columns=()):
    source = pd.read_csv(
        path, usecols=[*KEYS, *IDENTITY, "variant", "prediction_vnd", *extra_columns],
        float_precision="round_trip",
    )
    source = source.loc[source["period"].isin(assignments.index.get_level_values("period"))]
    result = {}
    for variant in variants:
        rows = source.loc[source["variant"].eq(variant)].set_index(KEYS).sort_index()
        pd.testing.assert_frame_equal(rows[IDENTITY], assignments[IDENTITY])
        if not np.isfinite(rows["prediction_vnd"]).all() or not rows["prediction_vnd"].gt(0).all():
            raise ValueError(f"Nonpositive or invalid prediction in {path} ({variant}).")
        result[variant] = rows
    return result


def bootstrap_input_changes(assignments, errors):
    differences = pd.DataFrame({
        method: errors[f"{method}_9"] - errors[f"{method}_6"] for method in METHODS
    })
    by_group = differences.assign(rows=1).groupby(
        [assignments["category"], assignments["split_group"]], sort=True
    ).sum()
    if len(by_group) != assignments["split_group"].nunique():
        raise ValueError("Each property group must belong to a single category.")

    strata = [rows.to_numpy() for _, rows in by_group.groupby(level="category", sort=True)]
    rng = np.random.default_rng(BOOTSTRAP_SEED)
    draws = np.empty((BOOTSTRAP_DRAWS, len(METHODS)))
    batch_size = 32
    for start in range(0, BOOTSTRAP_DRAWS, batch_size):
        stop = min(start + batch_size, BOOTSTRAP_DRAWS)
        totals = np.zeros((stop - start, len(METHODS) + 1))
        for stratum in strata:
            # Keep all held-out rows for a sampled property group together.
            indices = rng.integers(0, len(stratum), size=(stop - start, len(stratum)), dtype=np.int32)
            totals += stratum[indices].sum(axis=1)
        draws[start:stop] = totals[:, :-1] / totals[:, [-1]]

    low, high = np.quantile(draws, (0.025, 0.975), axis=0)
    return pd.DataFrame({
        "method": METHODS,
        "validation_n": len(assignments),
        "property_groups": len(by_group),
        "draws": BOOTSTRAP_DRAWS,
        "seed": BOOTSTRAP_SEED,
        "mae_9_minus_6_vnd": differences.mean().to_numpy(),
        "ci95_low_vnd": low,
        "ci95_high_vnd": high,
    })


def february_check(assignments, grouped, previous, errors, month_count):
    february = assignments.xs(FEBRUARY, level="period", drop_level=False)
    if len(february) != 39 or not february["split_group"].is_unique:
        raise ValueError("February must contain 39 distinct held-out property groups.")

    category_median = previous["median_category"].loc[february.index, "prediction_vnd"]
    fallback_counts = {}
    for count in INPUT_COUNTS:
        baseline = grouped[f"median_{count}"].loc[february.index]
        pd.testing.assert_series_equal(baseline["prediction_vnd"], category_median)
        fallback = baseline["matched_features"].eq(1) & baseline["used_category_fallback"]
        if not fallback.all():
            raise ValueError(f"February median {count} must use the property type for every prediction.")
        fallback_counts[f"median{count}_type_fallback_n"] = int(fallback.sum())

    difference = errors.loc[february.index, "hgb9"] - errors.loc[february.index, "median_9"]
    median_wins, hgb_wins = int(difference.gt(0).sum()), int(difference.lt(0).sum())
    ties = len(february) - median_wins - hgb_wins
    if (median_wins, hgb_wins, ties) != (29, 10, 0):
        raise ValueError("February's paired result differs from the archived 29–10 sign comparison.")
    sign_p = binomtest(median_wins, median_wins + hgb_wins, alternative="greater").pvalue
    return pd.DataFrame([{
        "period": FEBRUARY,
        "validation_n": len(february),
        "folds": february.index.get_level_values("fold").nunique(),
        **fallback_counts,
        "median_predictions_equal_to_type_n": len(february),
        "median_wins": median_wins,
        "hgb_wins": hgb_wins,
        "ties": ties,
        "mean_hgb9_minus_median9_vnd": difference.mean(),
        "sign_p_one_sided": sign_p,
        "sign_p_bonferroni": min(month_count * sign_p, 1.0),
    }])


def main():
    coverage = pd.read_csv(BENCHMARK / "period_coverage.csv")
    monthly_coverage = coverage.loc[coverage["grain"].eq("month") & coverage["status"].eq("both_types")]
    assignments = pd.read_csv(BENCHMARK / "validation_assignments.csv", float_precision="round_trip")
    assignments = assignments.loc[assignments["period"].isin(monthly_coverage["period"])].set_index(KEYS).sort_index()
    if len(assignments) != 9880 or not assignments.index.is_unique:
        raise ValueError("Expected 9,880 unique held-out rows in the frozen monthly assignment.")

    grouped = read_predictions(
        FOLLOWUP / "grouped_mean_median_6_9_predictions.csv.gz", assignments,
        [f"{method}_{count}" for count in INPUT_COUNTS for method in METHODS],
        ("matched_features", "group_train_n", "used_category_fallback"),
    )
    for count in INPUT_COUNTS:
        for method in METHODS:
            rows = grouped[f"{method}_{count}"]
            depth = rows["matched_features"]
            minimum_size = np.where(depth.gt(1), 10, 1)
            if not depth.between(1, count).all() or not rows["group_train_n"].ge(minimum_size).all():
                raise ValueError(f"Invalid grouping support or depth for {method} {count}.")

    previous = read_predictions(
        WORK / "temporal-same-period-full" / "01-statistics" / "predictions.csv.gz", assignments,
        ("mean_district_category", "median_district_category", "median_category"),
    )
    for method in METHODS:
        pd.testing.assert_series_equal(
            grouped[f"{method}_2"]["prediction_vnd"], previous[f"{method}_district_category"]["prediction_vnd"]
        )
    hgb = read_predictions(BENCHMARK / "01-original-baselines" / "predictions.csv.gz", assignments, ("enriched",))
    observed = assignments["price_month_vnd"]
    errors = pd.DataFrame({
        variant: rows["prediction_vnd"].sub(observed).abs()
        for variant, rows in (grouped | {"hgb9": hgb["enriched"]}).items()
    })
    saved_scores = pd.read_csv(TABLES / "mean-median-6-9.csv")
    for _, row in saved_scores.iterrows():
        np.testing.assert_allclose(errors[f"{row['method']}_{row['input_count']}"].mean(), row["mae_vnd"],
                                   rtol=0, atol=1e-6)

    monthly = errors.reset_index().groupby("period", sort=True).agg(
        validation_n=("observation_id", "size"), folds=("fold", "nunique"),
        hgb9_mae_vnd=("hgb9", "mean"), median9_mae_vnd=("median_9", "mean"),
    )
    expected = monthly_coverage.set_index("period")[["groups", "folds"]].rename(columns={"groups": "validation_n"})
    pd.testing.assert_frame_equal(monthly[["validation_n", "folds"]], expected.sort_index())
    if len(monthly) != 9 or monthly["folds"].sum() != 35:
        raise ValueError("Expected nine months and 35 folds in the matched benchmark.")

    comparison = pd.read_csv(BENCHMARK / "comparison.csv")
    historical_hgb = comparison.loc[comparison["period"].isin(monthly.index) & comparison["variant"].eq("enriched")]
    historical_hgb = historical_hgb.set_index("period").sort_index()
    pd.testing.assert_index_equal(monthly.index, historical_hgb.index)
    np.testing.assert_allclose(monthly["hgb9_mae_vnd"], historical_hgb["mae_vnd"], rtol=0, atol=1e-6)

    bootstrap = bootstrap_input_changes(assignments, errors)
    february = february_check(assignments, grouped, previous, errors, month_count=len(monthly))
    monthly.to_csv(TABLES / "median9-hgb9-monthly.csv", float_format="%.9f")
    bootstrap.to_csv(TABLES / "mean-median-9-vs-6-bootstrap.csv", index=False, float_format="%.9f")
    february.to_csv(TABLES / "median9-hgb9-february.csv", index=False, float_format="%.9f")


if __name__ == "__main__":
    main()
