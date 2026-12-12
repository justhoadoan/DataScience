"""Independently check persisted experiment data, predictions, and score arithmetic."""

from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd


OUT = Path(__file__).resolve().parent
WORK = OUT.parent
ARCHIVE = WORK / "hanoi-rent-insight-45b83f36021b9ce9-recovery/training_model_inputs.csv.gz"
KEYS = ["period", "fold", "observation_id"]
IDENTITY = ["split_group", "valuation_date", "category", "price_month_vnd"]


def read(path):
    return pd.read_csv(path, float_precision="round_trip")


def verify_time_assignments(assignments):
    source = read(ARCHIVE)
    eligible = source.query('"2025-12-01" <= valuation_date < "2026-12-01"').copy()
    assert len(eligible) == 13208
    eligible["month"] = eligible.valuation_date.str[:7]
    representatives = eligible.sort_values(["valuation_date", "observation_id"]).groupby(["split_group", "month"]).head(1)
    columns = ["observation_id", "split_group", "category", "valuation_date", "month", "price_month_vnd"]
    pd.testing.assert_frame_equal(
        assignments[columns].sort_values("observation_id").reset_index(drop=True),
        representatives[columns].sort_values("observation_id").reset_index(drop=True),
    )
    assert len(assignments) == 9761 and assignments.fold.nunique() == 5
    assert assignments.groupby("split_group").fold.nunique().eq(1).all()
    return int(assignments.split_group.nunique())


def verify_target_assignments(assignments):
    archive = read(WORK / "temporal-same-period-extended/validation_assignments.csv")
    periods = read(WORK / "temporal-same-period-extended/period_coverage.csv")
    months = periods.loc[(periods.grain == "month") & (periods.status == "both_types"), "period"]
    expected = archive.loc[archive.period.isin(months)].sort_values(KEYS).reset_index(drop=True)
    pd.testing.assert_frame_equal(assignments.sort_values(KEYS).reset_index(drop=True)[expected.columns], expected)
    assert len(assignments) == 9880 and len(months) == 9
    assert len(assignments[["period", "fold"]].drop_duplicates()) == 35
    assert not assignments.duplicated(["period", "split_group"]).any()


def verify_predictions(branch, assignments, config_key, expected_configs):
    predictions = read(OUT / f"{branch}_predictions.csv.gz")
    assert not predictions.duplicated([*KEYS, *config_key]).any()
    assert len(predictions) == len(assignments) * expected_configs
    assert predictions.groupby(KEYS).size().eq(expected_configs).all()
    assert len(predictions[config_key].drop_duplicates()) == expected_configs
    actual = predictions[[*KEYS, *IDENTITY]].drop_duplicates().sort_values(KEYS).reset_index(drop=True)
    expected = assignments[[*KEYS, *IDENTITY]].sort_values(KEYS).reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, expected)
    np.testing.assert_array_equal(predictions.prediction_vnd, predictions.raw_prediction_vnd.clip(lower=0))
    return predictions


def expected_scores(predictions, keys):
    price = predictions.price_month_vnd
    signed = predictions.prediction_vnd - price
    calculations = predictions.assign(signed_error=signed, abs_error=signed.abs(), negative=predictions.raw_prediction_vnd.lt(0))
    sums = calculations.groupby(keys).agg(
        validation_n=("price_month_vnd", "size"), truth_sum=("price_month_vnd", "sum"),
        absolute_sum=("abs_error", "sum"), signed_sum=("signed_error", "sum"),
        negative_raw_n=("negative", "sum"), category_fallback_n=("used_category_fallback", "sum"),
    )
    return sums.assign(mae_vnd=sums.absolute_sum / sums.validation_n,
                       wape_pct=100 * sums.absolute_sum / sums.truth_sum,
                       mean_signed_error_vnd=sums.signed_sum / sums.validation_n).drop(
        columns=["absolute_sum", "truth_sum", "signed_sum"]
    )


def assert_scores(actual, expected):
    pd.testing.assert_frame_equal(actual[expected.columns].sort_index(), expected.sort_index(), rtol=1e-12, atol=1e-7)


def verify_time_scores(predictions):
    keys = ["variant", "date_mode", "category", "time_bucket"]
    actual = read(OUT / "time_summary.csv").set_index(keys)
    with_types = pd.concat([predictions, predictions.assign(category="all")])
    with_buckets = pd.concat([with_types, with_types.assign(time_bucket="all")])
    assert_scores(actual, expected_scores(with_buckets, keys))
    month_keys = ["variant", "date_mode", "month"]
    month_actual = read(OUT / "time_month_scores.csv").set_index(month_keys)
    assert_scores(month_actual, expected_scores(predictions, month_keys))


def verify_target_scores(predictions, assignments):
    keys = ["variant", "target_scale", "category"]
    actual = read(OUT / "target_summary.csv").set_index(keys)
    with_types = pd.concat([predictions, predictions.assign(category="all")])
    assert_scores(actual, expected_scores(with_types, keys))
    tail = expected_scores(with_types.loc[with_types.is_train_p90_tail], keys)
    assert_scores(actual, tail.drop(columns="category_fallback_n").add_prefix("tail_"))
    reference_keys = ["period", "fold", "category"]
    thresholds = read(OUT / "target_tail_thresholds.csv").set_index(reference_keys)
    repeated_threshold = predictions[[*reference_keys, "train_p90_vnd"]].drop_duplicates().set_index(reference_keys)
    assert repeated_threshold.index.is_unique
    np.testing.assert_array_equal(repeated_threshold.sort_index(), thresholds[["train_p90_vnd"]].sort_index())
    tests = assignments.set_index(reference_keys).sort_index()
    for (period, fold, category), cutoff in thresholds.iterrows():
        train = assignments.loc[(assignments.period == period) & (assignments.fold != fold) & (assignments.category == category)]
        assert cutoff.train_n == len(train)
        np.testing.assert_allclose(cutoff.train_p90_vnd, np.quantile(train.price_month_vnd, 0.9), rtol=0, atol=1e-6)
        actual_test = tests.loc[(period, fold, category), "price_month_vnd"]
        assert cutoff.test_n == len(actual_test) and cutoff.test_tail_n == actual_test.ge(cutoff.train_p90_vnd).sum()
    np.testing.assert_array_equal(predictions.is_train_p90_tail, predictions.price_month_vnd.ge(predictions.train_p90_vnd))
    assert predictions.loc[predictions.target_scale == "log", "raw_prediction_vnd"].gt(0).all()
    assert int(thresholds.test_tail_n.sum()) == int(actual.loc[("hgb9", "raw_vnd", "all"), "tail_validation_n"])


def main():
    time = read(OUT / "time_fold_assignments.csv.gz")
    target = read(OUT / "target_fold_assignments.csv.gz")
    unique_year_groups = verify_time_assignments(time)
    verify_target_assignments(target)
    by_time = verify_predictions("time", time, ["variant", "date_mode"], 35)
    by_target = verify_predictions("target", target, ["variant", "target_scale"], 18)
    verify_time_scores(by_time)
    verify_target_scores(by_target, target)
    outputs = [OUT / f"{branch}_{stem}" for branch in ("time", "target")
               for stem in ("fold_assignments.csv.gz", "predictions.csv.gz", "summary.csv", "manifest.json")]
    report = {"status": "passed", "time_prediction_rows": len(by_time), "target_prediction_rows": len(by_target),
              "unique_time_groups": unique_year_groups, "sha256": {path.name: sha256(path.read_bytes()).hexdigest() for path in outputs}}
    (OUT / "model_output_verification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
