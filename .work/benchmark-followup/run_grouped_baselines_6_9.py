"""Evaluate grouped mean and median on the report's original monthly folds."""

import numpy as np
import pandas as pd

import run_model_followup as benchmark
from hanoi_rentals.analysis.audit import AREA_EDGES


GROUP_FIELDS = (
    "category",
    "district_analysis",
    "area_analysis_m2",
    "bedrooms_analysis",
    "furniture_analysis",
    "valuation_date",
    "ward_key",
    "bathroom_count",
    "project_id",
)
FEATURE_COUNTS = (2, 6, 9)
METHODS = ("mean", "median")
MIN_GROUP_SIZE = benchmark.MIN_DISTRICT_TYPE
REFERENCE = benchmark.FULL / "01-statistics" / "predictions.csv.gz"
SUMMARY = benchmark.WORK.parent / "output/benchmark-followup/tables/mean-median-6-9.csv"
PREDICTIONS = benchmark.OUT / "grouped_mean_median_6_9_predictions.csv.gz"


def grouping_keys(frame):
    keys = frame.loc[:, list(GROUP_FIELDS)].copy()
    area = pd.Series("Unknown", index=frame.index)
    for category, edges in AREA_EDGES.items():
        mask = frame.category.eq(category)
        bands = pd.cut(frame.loc[mask, "area_analysis_m2"], edges, labels=False, right=False)
        area.loc[mask] = bands.astype("Int64").astype("string").fillna("Unknown")
    keys["area_analysis_m2"] = area
    keys["bedrooms_analysis"] = frame.bedrooms_analysis.clip(upper=4).astype("Int64")
    day = frame.valuation_date.str[-2:].astype(int)
    keys["valuation_date"] = ((day - 1) // 10).clip(upper=2)
    return keys.astype("string").fillna("Unknown")


def predict_fold(train, valid):
    training = grouping_keys(train).assign(rent=train.price_month_vnd)
    scoring = grouping_keys(valid)
    estimate_columns = [*METHODS, "support", "matched_features"]
    estimates = np.full((len(valid), len(estimate_columns)), np.nan)
    for depth in range(1, len(GROUP_FIELDS) + 1):
        fields = list(GROUP_FIELDS[:depth])
        grouped = training.groupby(fields).rent.agg(support="size", mean="mean", median="median")
        minimum = 1 if depth == 1 else MIN_GROUP_SIZE
        eligible = grouped.loc[grouped.support.ge(minimum)].reset_index()
        match = scoring[fields].merge(eligible, on=fields, how="left", validate="many_to_one")
        match["matched_features"] = depth
        matched = match.support.notna().to_numpy()
        estimates[matched] = match.loc[matched, estimate_columns].to_numpy(dtype=float)
        if depth in FEATURE_COUNTS:
            assert np.isfinite(estimates).all()
            yield depth, pd.DataFrame(estimates.copy(), columns=estimate_columns)


def compare_reference(predictions):
    reference = pd.read_csv(
        REFERENCE,
        usecols=[*benchmark.KEYS, "variant", "prediction_vnd"],
        float_precision="round_trip",
    )
    for method in METHODS:
        actual = predictions.loc[predictions.variant.eq(f"{method}_2")].set_index(benchmark.KEYS)
        months = actual.index.get_level_values("period").unique()
        archived = reference.loc[
            reference.variant.eq(f"{method}_district_category") & reference.period.isin(months)
        ].set_index(benchmark.KEYS)
        pd.testing.assert_index_equal(actual.index.sort_values(), archived.index.sort_values())
        np.testing.assert_allclose(
            actual.prediction_vnd, archived.prediction_vnd.reindex(actual.index),
            rtol=0, atol=benchmark.CONTROL_ATOL_VND,
        )


def main():
    for count in (6, 9):
        fields = benchmark.make_model(f"hgb{count}", "elapsed", "log").features
        assert set(GROUP_FIELDS[:count]) == set(fields)

    data, *_ = benchmark.read_population()
    folds, assignments, _ = benchmark.read_fold_archive(data)
    predictions = []
    for period, splits in folds.items():
        for fold, train, valid in splits:
            assert set(train.split_group).isdisjoint(valid.split_group)
            for count, estimates in predict_fold(train, valid):
                depth = estimates.matched_features.to_numpy(dtype=int)
                date_mode = "day_band" if count >= 6 else "none"
                for method in METHODS:
                    predictions.append(benchmark.prediction_rows(
                        valid, period, fold, f"{method}_{count}", date_mode,
                        "raw_vnd", estimates[method].to_numpy(), "grouped_train_rent",
                        fallback=depth == 1,
                    ).assign(method=method, input_count=count, matched_features=depth,
                             group_train_n=estimates.support.to_numpy(dtype=int)))

    predictions = pd.concat(predictions, ignore_index=True)
    benchmark.assert_predictions(
        predictions, assignments, ["variant"], len(assignments), len(FEATURE_COUNTS) * len(METHODS)
    )
    assert predictions.prediction_vnd.gt(0).all()
    assert predictions.matched_features.le(predictions.input_count).all()
    assert predictions.loc[predictions.matched_features.ge(2), "group_train_n"].ge(MIN_GROUP_SIZE).all()
    compare_reference(predictions)

    results = []
    for (count, method), rows in predictions.groupby(["input_count", "method"], sort=True):
        metrics = benchmark.score(rows)
        results.append({
            "method": method,
            "input_count": count,
            "validation_n": metrics["validation_n"],
            "folds": len(rows[["period", "fold"]].drop_duplicates()),
            "months": rows.period.nunique(),
            "mae_vnd": metrics["mae_vnd"],
            "wape_pct": metrics["wape_pct"],
            "full_group_n": int(rows.matched_features.eq(count).sum()),
            "broader_group_n": int(rows.matched_features.lt(count).sum()),
            "extra_inputs_used_n": int(rows.matched_features.gt(6).sum()),
            **{f"matched_{depth}_n": int(rows.matched_features.eq(depth).sum())
               for depth in range(1, len(GROUP_FIELDS) + 1)},
        })
    summary = pd.DataFrame(results)
    summary.to_csv(SUMMARY, index=False, float_format="%.9f")
    predictions.to_csv(PREDICTIONS, index=False)
    print(summary.to_string(index=False))


if __name__ == "__main__":
    main()
