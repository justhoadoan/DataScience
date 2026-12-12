"""Recompute the delivered model metrics and check the two evaluation protocols."""

from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import pandas as pd

WORK = Path(__file__).resolve().parent
ROOT = WORK.parents[1]
TABLES = ROOT / "output" / "benchmark-followup" / "tables"
FOLDS = ROOT / ".work" / "temporal-same-period-extended"
INPUT = ROOT / ".work" / "hanoi-rent-insight-45b83f36021b9ce9-recovery" / "training_model_inputs.csv.gz"
KEY = ["period", "fold", "observation_id"]
PRICE = "price_month_vnd"
IDENTITY = [*KEY, "split_group", "valuation_date", "category", PRICE]
DATE_MODELS = {
    "ols", "ridge", "polynomial_ridge_b", "random_forest", "hgb6", "hgb_ward", "hgb_project", "hgb9"
}
DATE_MODES = {"none", "elapsed", "cyclic", "elapsed_cyclic"}
MEDIANS = {"median_global", "median_category", "median_district_category"}
TARGET_SCALES = {"log", "raw_vnd"}


def read_csv(path):
    return pd.read_csv(path, float_precision="round_trip")


def identity_rows(frame):
    return frame[IDENTITY].sort_values(KEY).reset_index(drop=True)


def metrics(rows):
    signed = rows.prediction_vnd - rows[PRICE]
    return {
        "validation_n": len(rows),
        "mae_vnd": signed.abs().mean(),
        "wape_pct": 100 * signed.abs().sum() / rows[PRICE].sum(),
        "mean_signed_error_vnd": signed.mean(),
        "negative_raw_n": rows.raw_prediction_vnd.lt(0).sum(),
    }


def verify_scores(rows, summary, config, time=False):
    groups = rows.groupby(config, sort=False)
    for expected in summary.to_dict("records"):
        selection = groups.get_group(tuple(expected[name] for name in config))
        if expected["category"] != "all":
            selection = selection.loc[selection.category.eq(expected["category"])]
        if time and expected["time_bucket"] != "all":
            selection = selection.loc[selection.time_bucket.eq(expected["time_bucket"])]
        recomputed = metrics(selection)
        if not time:
            tail = selection.loc[selection.is_train_p90_tail]
            recomputed.update({f"tail_{key}": value for key, value in metrics(tail).items()})
        for key, value in recomputed.items():
            np.testing.assert_allclose(value, expected[key], rtol=1e-10, atol=1e-6)


def verify_identity(predictions, assignments, keys, matrix, expected_n):
    assert len(assignments) == expected_n and not assignments.duplicated(KEY).any()
    assert not predictions.duplicated([*keys, *KEY]).any()
    assert np.isfinite(predictions.raw_prediction_vnd).all()
    np.testing.assert_array_equal(predictions.prediction_vnd, predictions.raw_prediction_vnd.clip(lower=0))
    assert set(predictions.groupby(keys).groups) == matrix
    for _, part in predictions.groupby(keys):
        pd.testing.assert_frame_equal(identity_rows(part), identity_rows(assignments), check_dtype=False)


def verify_runtime():
    expected = {"numpy": "2.5.3", "pandas": "3.0.5", "scipy": "1.18.1",
                "scikit-learn": "1.9.1", "joblib": "1.6.0"}
    manifest_path = WORK / "model_restore_manifest.json"
    original = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert all(original["dependencies"].get(name) == version for name, version in expected.items())
    controls = read_csv(WORK / "model_restore_checks.csv")
    assert len(controls) == 70
    assert controls.groupby("variant").validation_n.sum().to_dict() == {"hgb6": 9_880, "hgb9": 9_880}
    assert controls.max_abs_prediction_delta_vnd.max() <= original["absolute_tolerance_vnd"]
    input_digest = sha256(INPUT.read_bytes()).hexdigest()
    assert original["model_inputs_sha256"] == input_digest
    for branch in ("time", "target"):
        manifest = json.loads((WORK / f"{branch}_manifest.json").read_text(encoding="utf-8"))
        assert manifest["restore_manifest_sha256"] == sha256(manifest_path.read_bytes()).hexdigest()
        assert manifest["dependencies"] == original["dependencies"]
        assert manifest["model_inputs_sha256"] == input_digest
    return controls


def verify_time():
    assignments = read_csv(WORK / "time_fold_assignments.csv.gz")
    assert assignments.groupby("split_group").fold.nunique().eq(1).all()
    assert assignments.valuation_date.between("2025-12-01", "2026-11-30").all()
    assert assignments.split_group.nunique() == 8_501
    folds = read_csv(WORK / "time_fold_counts.csv")
    assert folds.loc[folds.role.eq("test")].observation_n.sum() == 9_761
    assert folds.groupby(["fold", "role"]).ngroups == 10
    matrix = {(model, mode) for model in DATE_MODELS for mode in DATE_MODES}
    matrix.update((model, "none") for model in MEDIANS)
    predictions = read_csv(WORK / "time_predictions.csv.gz")
    verify_identity(predictions, assignments, ["variant", "date_mode"], matrix, 9_761)
    summary = read_csv(WORK / "time_summary.csv")
    assert len(summary) == 35 * 3 * 4
    verify_scores(predictions, summary, ["variant", "date_mode"], time=True)
    return summary


def verify_target():
    coverage = read_csv(FOLDS / "period_coverage.csv")
    months = coverage.loc[coverage.grain.eq("month") & coverage.status.eq("both_types"), "period"]
    published = read_csv(FOLDS / "validation_assignments.csv")
    published = published.loc[published.period.isin(months)]
    assignments = read_csv(WORK / "target_fold_assignments.csv.gz")
    pd.testing.assert_frame_equal(identity_rows(assignments), identity_rows(published), check_dtype=False)
    assert assignments.groupby(["period", "fold"]).ngroups == 35
    assert not assignments.duplicated(["period", "split_group"]).any()
    matrix = {(model, scale) for model in DATE_MODELS | {"hgb5"} for scale in TARGET_SCALES}
    predictions = read_csv(WORK / "target_predictions.csv.gz")
    verify_identity(predictions, assignments, ["variant", "target_scale"], matrix, 9_880)

    thresholds = read_csv(WORK / "target_tail_thresholds.csv")
    checks = []
    for (period, fold), validation in published.groupby(["period", "fold"]):
        train = published.loc[published.period.eq(period) & published.fold.ne(fold)]
        assert set(train.split_group).isdisjoint(validation.split_group)
        p90 = train.groupby("category")[PRICE].quantile(0.9, interpolation="linear")
        for category, rows in validation.groupby("category"):
            cutoff = p90.loc[category]
            checks.append((period, fold, category, cutoff, int(rows[PRICE].ge(cutoff).sum())))
    threshold_fields = ["period", "fold", "category", "train_p90_vnd", "test_tail_n"]
    present = thresholds[threshold_fields].sort_values(threshold_fields[:3]).reset_index(drop=True)
    expected = pd.DataFrame(checks, columns=threshold_fields).sort_values(threshold_fields[:3]).reset_index(drop=True)
    pd.testing.assert_frame_equal(present, expected, check_dtype=False)
    cutoff_by_key = expected.set_index(threshold_fields[:3]).train_p90_vnd
    index = pd.MultiIndex.from_frame(predictions[threshold_fields[:3]])
    threshold_expected = cutoff_by_key.reindex(index).to_numpy()
    np.testing.assert_allclose(predictions.train_p90_vnd, threshold_expected)
    assert np.array_equal(predictions.is_train_p90_tail, predictions[PRICE].ge(threshold_expected))
    summary = read_csv(WORK / "target_summary.csv")
    assert len(summary) == 18 * 3
    verify_scores(predictions, summary, ["variant", "target_scale"])
    return summary, thresholds


def main():
    controls = verify_runtime()
    time = verify_time()
    target, thresholds = verify_target()
    TABLES.mkdir(parents=True, exist_ok=True)
    for name, frame in (
        ("ma-hoa-ngay.csv", time),
        ("log-va-vnd.csv", target),
        ("nguong-p90-theo-fold.csv", thresholds),
        ("tai-lap-hgb.csv", controls),
    ):
        frame.to_csv(TABLES / name, index=False, encoding="utf-8-sig", float_format="%.12g")
    print("Recomputed all 420 date rows and 54 target rows. Verified matches, grouping, P90 and output floor.")


if __name__ == "__main__":
    main()
