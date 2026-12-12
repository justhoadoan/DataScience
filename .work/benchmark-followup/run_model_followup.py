"""Run the dated-input and target-scale experiments against the frozen benchmark."""

import argparse
import contextlib
from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import sys
from time import perf_counter
from unittest.mock import patch

os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
os.environ.setdefault("OMP_NUM_THREADS", "2")
os.environ.setdefault("MKL_NUM_THREADS", "2")

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits


OUT = Path(__file__).resolve().parent
WORK = OUT.parent
ARCHIVE = WORK / "hanoi-rent-insight-45b83f36021b9ce9-recovery"
FULL = WORK / "temporal-same-period-full"
EXTENDED = WORK / "temporal-same-period-extended"
sys.path[:0] = [str(ARCHIVE / "src"), str(FULL)]
import compare_all_periods as original_cv
from hanoi_rentals.features.dates import DateFeatures
from hanoi_rentals.modeling import training


ARCHIVED = original_cv.original.bench.original
BENCH = original_cv.original.bench
MIN_DISTRICT_TYPE = BENCH.STAT_MIN
DATE_MODES = ("none", "elapsed", "cyclic", "elapsed_cyclic")
MODELS = ("ols", "ridge", "polynomial_ridge_b", "random_forest", "hgb6", "hgb_ward", "hgb_project", "hgb9")
BASELINES = ("median_global", "median_category", "median_district_category")
TARGET_MODELS = (*MODELS, "hgb5")
CONTROLS = ("hgb6", "hgb9")
KEYS = ["period", "fold", "observation_id"]
IDENTITY = [*ARCHIVED.IDENTITY, "category", "price_month_vnd"]
META = [*IDENTITY, "district_analysis", "month", "time_bucket"]
FROZEN_MODES = {name: "elapsed" for name in MODELS} | {"hgb5": "none"}
P90 = 0.9
CONTROL_ATOL_VND = 1e-4

# Historical log predictions were scored with the same inverse and zero floor.
LOG_SOURCES = {
    "ols": (WORK / "temporal-ols-comparison", "ols_pooled"),
    "ridge": (EXTENDED / "03-previous-rf-ridge", "ridge_pooled"),
    "polynomial_ridge_b": (WORK / "temporal-polynomial-regression", "poly_area2_area_by_apartment"),
    "random_forest": (FULL / "02-models", "rf_pooled"),
    "hgb5": (EXTENDED / "02-previous-hgb", "recovered_no_date"),
    "hgb6": (FULL / "02-models", "hgb_pooled"),
    "hgb_ward": (WORK / "temporal-experiment-sequence/feature", "recovered_ward"),
    "hgb_project": (EXTENDED / "02-previous-hgb", "recovered_project"),
    "hgb9": (EXTENDED / "01-original-baselines", "enriched"),
}


class CyclicDateFeatures(DateFeatures):
    """Reuse the archived month phase and omit the elapsed-days column."""

    def transform(self, X):
        return super().transform(X)[:, 1:]

    def get_feature_names_out(self, input_features=None):
        return super().get_feature_names_out(input_features)[1:]


def read_population():
    data, source, digest, fingerprint, dependencies = original_cv.original.read_population()
    assert data.price_month_vnd.gt(0).all()
    assert data.split_group.notna().all()
    data["month"] = data.valuation_date.str[:7]
    data["time_bucket"] = data.month.where(data.month.isin(["2026-10", "2026-11"]), "other")
    return data, source, digest, fingerprint, dependencies


def read_fold_archive(data):
    folds, assignments, coverage, fold_counts = original_cv.build_folds(data)
    months = coverage.loc[coverage.grain.eq("month") & coverage.status.eq("both_types"), "period"]
    frozen_coverage = pd.read_csv(EXTENDED / "period_coverage.csv")
    frozen_months = frozen_coverage.loc[
        frozen_coverage.grain.eq("month") & frozen_coverage.status.eq("both_types"), "period"
    ]
    pd.testing.assert_series_equal(months, frozen_months)
    assert len(months) == 9
    folds = {period: folds[period] for period in months}
    frozen = pd.read_csv(EXTENDED / "validation_assignments.csv", float_precision="round_trip")
    frozen = frozen.loc[frozen.period.isin(months)].sort_values(KEYS).reset_index(drop=True)
    assignments = assignments.loc[assignments.period.isin(months), frozen.columns].sort_values(KEYS).reset_index(drop=True)
    pd.testing.assert_frame_equal(assignments, frozen)
    assert len(assignments) == 9880 and not assignments.duplicated("observation_id").any()
    assert not assignments.duplicated(["period", "split_group"]).any()
    assert sum(map(len, folds.values())) == 35
    fold_counts = fold_counts.loc[fold_counts.period.isin(months)].reset_index(drop=True)
    frozen_counts = pd.read_csv(EXTENDED / "fold_counts.csv")
    pd.testing.assert_frame_equal(fold_counts, frozen_counts.loc[frozen_counts.period.isin(months)].reset_index(drop=True))
    return folds, assignments, fold_counts


def build_grouped_year(data):
    in_range = data.valuation_date.ge("2025-12-01") & data.valuation_date.lt("2026-12-01")
    eligible = data.loc[in_range]
    representatives = eligible.sort_values(["valuation_date", "observation_id"]).drop_duplicates(["split_group", "month"])
    assert len(eligible) == 13208 and len(representatives) == 9761
    strata = representatives.category + " | " + representatives.time_bucket
    splitter = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)
    folds = []
    for fold, (train_indices, valid_indices) in enumerate(
        splitter.split(representatives, strata, groups=representatives.split_group), start=1
    ):
        train = representatives.iloc[train_indices]
        valid = representatives.iloc[valid_indices]
        assert set(valid.split_group).isdisjoint(train.split_group)
        assert set(valid.category + " | " + valid.time_bucket) == set(strata)
        assert set(train.category + " | " + train.time_bucket) == set(strata)
        folds.append((fold, train, valid))
    assigned = pd.concat([valid[META].assign(fold=fold) for fold, _, valid in folds], ignore_index=True)
    assert len(assigned) == len(representatives) and assigned.observation_id.is_unique
    assert assigned.groupby("split_group").fold.nunique().eq(1).all()
    assert set(assigned.observation_id) == set(representatives.observation_id)
    return eligible, representatives, folds, assigned


def make_model(name, date_mode, scale):
    if name == "hgb9":
        model = ARCHIVED.make_model("enriched")
    elif name == "hgb_project":
        model = ARCHIVED.make_model("recovered_project")
    else:
        model = ARCHIVED.make_model("recovered")
    if name == "hgb_ward":
        model.set_params(features=(*model.features, "ward_key"))
    if name in ("ols", "ridge", "polynomial_ridge_b"):
        model.set_params(family="ridge", params={} if name == "ols" else {"alpha": 10})
    if name == "random_forest":
        model.set_params(family="monotone_forest_single", params=BENCH.RF_PARAMS.copy())
    if date_mode == "none":
        model.set_params(features=tuple(field for field in model.features if field != "valuation_date"))
    model.set_params(date_seasonal=date_mode in ("cyclic", "elapsed_cyclic"))
    model.set_params(target={"log": "log", "raw_vnd": "direct"}[scale])
    return model


def polynomial_prediction(model, train, valid, scale):
    # Preserve the archived design, then add the same two standardized terms as experiment B.
    preprocess = model.pipeline_.named_steps["preprocess"]
    train_design = preprocess.transform(model._frame(train))
    valid_design = preprocess.transform(model._frame(valid))

    def extra_terms(design, frame):
        area = design[:, 0]
        apartment = frame.category.eq(BENCH.APARTMENT).to_numpy(dtype=float)
        return np.column_stack([area**2, area * apartment])

    extra_train = extra_terms(train_design, train)
    extra_valid = extra_terms(valid_design, valid)
    scaler = StandardScaler().fit(extra_train)
    target = train.price_month_vnd.to_numpy(dtype=float)
    if scale == "log":
        target = np.log(target)
    fit = Ridge(alpha=10).fit(np.column_stack([train_design, scaler.transform(extra_train)]), target)
    values = fit.predict(np.column_stack([valid_design, scaler.transform(extra_valid)]))
    return np.exp(values) if scale == "log" else values


def raw_prediction(train, valid, name, date_mode, scale):
    model = make_model(name, date_mode, scale)
    with contextlib.ExitStack() as stack:
        if name == "ols":
            stack.enter_context(patch.object(training, "Ridge", LinearRegression))
        if date_mode == "cyclic":
            stack.enter_context(patch.object(training, "DateFeatures", CyclicDateFeatures))
        model.fit(train, train.price_month_vnd)
        if name == "polynomial_ridge_b":
            values = polynomial_prediction(model, train, valid, scale)
        else:
            values = model.predict_raw(valid)
    assert len(values) == len(valid) and np.isfinite(values).all(), (name, date_mode, scale)
    return values


def frozen_predictions(assignments, names):
    expected = assignments.set_index(KEYS).sort_index()
    metadata = [column for column in IDENTITY if column != "observation_id"]
    result, provenance = {}, {}
    for name in names:
        folder, variant = LOG_SOURCES[name]
        path = folder / "predictions.csv.gz"
        if folder not in result.get("source_tables", {}):
            result.setdefault("source_tables", {})[folder] = pd.read_csv(
                path, usecols=[*KEYS, *metadata, "variant", "prediction_vnd"], float_precision="round_trip"
            )
        table = result["source_tables"][folder]
        archive = table.loc[table.period.isin(assignments.period.unique()) & table.variant.eq(variant)]
        archive = archive.set_index(KEYS).sort_index()
        assert archive.index.is_unique and len(archive) == 9880
        pd.testing.assert_index_equal(expected.index, archive.index)
        pd.testing.assert_frame_equal(expected[metadata], archive[metadata])
        assert np.isfinite(archive.prediction_vnd).all() and archive.prediction_vnd.gt(0).all()
        result[name] = archive.prediction_vnd
        provenance[name] = {"path": relative(path), "sha256": digest_file(path), "archived_variant": variant}
    result.pop("source_tables")
    return result, provenance


def archive_values(frozen_series, valid, period, fold):
    keys = pd.MultiIndex.from_arrays(
        [np.repeat(period, len(valid)), np.repeat(fold, len(valid)), valid.observation_id], names=KEYS
    )
    return frozen_series.loc[keys].to_numpy()


def digest_file(path):
    with path.open("rb") as file:
        return sha256(file.read()).hexdigest()


def relative(path):
    return path.relative_to(WORK.parent).as_posix()


def write_manifest(name, payload):
    (OUT / name).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def base_manifest(data, source, digest, fingerprint, dependencies):
    return {
        "completed_at_hanoi": datetime.now(ARCHIVED.ZONE).isoformat(),
        "model_inputs": relative(source),
        "model_inputs_sha256": digest,
        "source_fingerprint": fingerprint,
        "script_sha256": digest_file(Path(__file__)),
        "population_n": len(data),
        "python": platform.python_version(),
        "runtime_os": platform.platform(),
        "dependencies": dependencies | {"threadpoolctl": version("threadpoolctl")},
        "cpu_thread_limit": 2,
        "output_policy": "inverse by exp for log targets; all predictions floored at zero for scoring, no upper cap or smearing",
        "shared_model_parameters": {
            "ols": "LinearRegression defaults with archived Ridge preprocessing",
            "ridge": {"alpha": 10},
            "polynomial_ridge_b": "Ridge alpha=10; add fold-fitted standardized z_area**2 and z_area * apartment_flag",
            "random_forest": BENCH.RF_PARAMS | {"n_estimators": 300, "n_jobs": 2, "random_state": 42, "criterion": "squared_error"},
            "hgb": {"max_leaf_nodes": 15, "min_samples_leaf": 20, "max_iter": 200, "learning_rate": 0.07,
                    "early_stopping": False, "random_state": 42, "loss": "squared_error"},
            "tree_constraints": "monotone increasing for imputed area and bedrooms, free for all other columns",
        },
    }


def run_controls(data, manifest):
    folds, assignments, _ = read_fold_archive(data)
    archived, provenance = frozen_predictions(assignments, CONTROLS)
    comparison = []
    for period, splits in folds.items():
        for fold, train, valid in splits:
            for name in CONTROLS:
                values = raw_prediction(train, valid, name, "elapsed", "log")
                reference = archive_values(archived[name], valid, period, fold)
                difference = np.abs(values - reference)
                np.testing.assert_allclose(values, reference, rtol=0, atol=CONTROL_ATOL_VND)
                comparison.append({"period": period, "fold": fold, "variant": name, "validation_n": len(valid),
                                   "max_abs_prediction_delta_vnd": difference.max(),
                                   "refit_mae_vnd": np.abs(values - valid.price_month_vnd).mean(),
                                   "archive_mae_vnd": np.abs(reference - valid.price_month_vnd).mean()})
        print(f"Verified HGB6 and HGB9 against the archive for {period}", flush=True)
    comparison = pd.DataFrame(comparison)
    assert comparison.groupby("variant").validation_n.sum().eq(9880).all()
    comparison.to_csv(OUT / "model_restore_checks.csv", index=False)
    write_manifest("model_restore_manifest.json", manifest | {
        "archived_sources": provenance, "fold_count_per_variant": 35, "validation_n_per_variant": 9880,
        "absolute_tolerance_vnd": CONTROL_ATOL_VND,
        "max_abs_prediction_delta_vnd": comparison.groupby("variant").max_abs_prediction_delta_vnd.max().to_dict(),
    })


def run_prerequisite(manifest):
    path = OUT / "model_restore_manifest.json"
    control = json.loads(path.read_text(encoding="utf-8"))
    for key in ("script_sha256", "model_inputs_sha256", "dependencies"):
        assert control[key] == manifest[key], ("restore precondition", key)
    assert set(control["max_abs_prediction_delta_vnd"]) == set(CONTROLS)
    assert all(delta <= CONTROL_ATOL_VND for delta in control["max_abs_prediction_delta_vnd"].values())
    return digest_file(path)


def prediction_rows(valid, period, fold, name, date_mode, scale, values, provenance, fallback=False):
    return valid[["observation_id", "split_group", "category", "valuation_date", "month", "time_bucket", "price_month_vnd"]].assign(
        period=period, fold=fold, variant=name, date_mode=date_mode, target_scale=scale, provenance=provenance,
        raw_prediction_vnd=values, prediction_vnd=np.maximum(values, 0), used_category_fallback=fallback,
    )


def score(rows):
    signed = rows.prediction_vnd - rows.price_month_vnd
    absolute = signed.abs()
    return {
        "validation_n": len(rows),
        "mae_vnd": absolute.mean(),
        "wape_pct": 100 * absolute.sum() / rows.price_month_vnd.sum(),
        "mean_signed_error_vnd": signed.mean(),
        "negative_raw_n": int(rows.raw_prediction_vnd.lt(0).sum()),
        "category_fallback_n": int(rows.used_category_fallback.sum()),
    }


def assert_predictions(rows, assignments, config, per_config_n, expected_configs):
    assert len(rows) == expected_configs * per_config_n
    assert not rows.duplicated([*KEYS, *config]).any()
    sizes = rows.groupby(config).size()
    assert len(sizes) == expected_configs and sizes.eq(per_config_n).all()
    columns = [*KEYS, "split_group", "valuation_date", "category", "price_month_vnd"]
    actual = rows[columns].drop_duplicates().sort_values(KEYS).reset_index(drop=True)
    expected = assignments[columns].sort_values(KEYS).reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, expected)
    assert np.isfinite(rows.raw_prediction_vnd).all()


def time_score(rows):
    scores = []
    for (name, mode), config in rows.groupby(["variant", "date_mode"], sort=False):
        metadata = {"variant": name, "date_mode": mode}
        for category in ("all", *sorted(config.category.unique())):
            by_type = config if category == "all" else config.loc[config.category.eq(category)]
            for bucket in ("all", "2026-10", "2026-11", "other"):
                selection = by_type if bucket == "all" else by_type.loc[by_type.time_bucket.eq(bucket)]
                scores.append(metadata | {"category": category, "time_bucket": bucket} | score(selection))
    return pd.DataFrame(scores)


def run_time(data, manifest):
    restored = run_prerequisite(manifest)
    eligible, representatives, folds, assigned = build_grouped_year(data)
    period = "grouped_year"
    assigned["period"] = period
    assigned.to_csv(OUT / "time_fold_assignments.csv.gz", index=False)
    coverage = pd.concat({"eligible": eligible, "representative": representatives}, names=["stage"])
    coverage.groupby(["stage", "month", "category"]).size().rename("n").reset_index().to_csv(
        OUT / "time_month_coverage.csv", index=False
    )
    fold_rows, predictions = [], []
    for fold, train, valid in folds:
        for role, role_rows in (("train", train), ("test", valid)):
            for (category, bucket), group in role_rows.groupby(["category", "time_bucket"]):
                fold_rows.append({"fold": fold, "role": role, "category": category, "time_bucket": bucket,
                                  "observation_n": len(group), "split_group_n": group.split_group.nunique()})
        categories, category_fallback = original_cv.original.predict_statistic(train, valid, "median", False)
        districts, district_fallback = original_cv.original.predict_statistic(train, valid, "median", True)
        medians = (np.repeat(train.price_month_vnd.median(), len(valid)), categories, districts)
        for name, values, fallback in zip(BASELINES, medians, (False, category_fallback, district_fallback), strict=True):
            predictions.append(prediction_rows(valid, period, fold, name, "none", "raw_vnd", values, "fitted_median", fallback))
        for name in MODELS:
            for mode in DATE_MODES:
                values = raw_prediction(train, valid, name, mode, "log")
                predictions.append(prediction_rows(valid, period, fold, name, mode, "log", values, "refitted"))
        print(f"Grouped-year fold {fold}/5 done ({len(train)} train, {len(valid)} test)", flush=True)
    predictions = pd.concat(predictions, ignore_index=True)
    assert_predictions(predictions, assigned, ["variant", "date_mode"], 9761, 35)
    predictions.to_csv(OUT / "time_predictions.csv.gz", index=False)
    pd.DataFrame(fold_rows).to_csv(OUT / "time_fold_counts.csv", index=False)
    time_score(predictions).to_csv(OUT / "time_summary.csv", index=False)
    monthly = []
    for (name, mode, month), selection in predictions.groupby(["variant", "date_mode", "month"], sort=False):
        monthly.append({"variant": name, "date_mode": mode, "month": month} | score(selection))
    pd.DataFrame(monthly).to_csv(OUT / "time_month_scores.csv", index=False)
    write_manifest("time_manifest.json", manifest | {
        "restore_manifest_sha256": restored, "protocol": "retrospective grouped CV across the 12-month window",
        "interval": {"start_inclusive": "2025-12-01", "end_exclusive": "2026-12-01"},
        "eligible_n": len(eligible), "representative_n": len(representatives),
        "split_group_n": int(representatives.split_group.nunique()),
        "representative_rule": "one per (split_group, month), earliest valuation_date then observation_id",
        "fold_method": "StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)",
        "stratification": "category x (2026-10, 2026-11, other)", "grouping": "split_group",
        "train_test_group_overlap_per_fold": 0,
        "district_category_min_train_n": MIN_DISTRICT_TYPE,
        "models": list(MODELS), "date_modes": list(DATE_MODES), "median_baselines": list(BASELINES),
        "equivalent_configuration": "hgb6 with no date is hgb5; included once in the time branch",
        "elapsed_epoch": "2025-11-01", "cyclic_formula": "sin/cos(2*pi*(month_number-1)/12)",
        "variant_count": 35, "prediction_rows": len(predictions),
    })


def target_score(rows):
    scores = []
    for (name, scale), config in rows.groupby(["variant", "target_scale"], sort=False):
        for category in ("all", *sorted(config.category.unique())):
            selection = config if category == "all" else config.loc[config.category.eq(category)]
            tail = selection.loc[selection.is_train_p90_tail]
            tail_metrics = score(tail)
            scores.append({"variant": name, "target_scale": scale, "category": category} | score(selection) | {
                "tail_validation_n": tail_metrics["validation_n"], "tail_mae_vnd": tail_metrics["mae_vnd"],
                "tail_wape_pct": tail_metrics["wape_pct"],
                "tail_mean_signed_error_vnd": tail_metrics["mean_signed_error_vnd"],
                "tail_negative_raw_n": tail_metrics["negative_raw_n"],
            })
    return pd.DataFrame(scores)


def run_target(data, manifest):
    restored = run_prerequisite(manifest)
    folds, assigned, counts = read_fold_archive(data)
    archived, provenance = frozen_predictions(assigned, TARGET_MODELS)
    thresholds, predictions = [], []
    for period, splits in folds.items():
        for fold, train, valid in splits:
            top_cutoff = train.groupby("category").price_month_vnd.quantile(P90, interpolation="linear")
            cutoff = valid.category.map(top_cutoff)
            tail = valid.price_month_vnd.ge(cutoff)
            assert cutoff.notna().all()
            for category, category_cutoff in top_cutoff.items():
                is_category = valid.category.eq(category)
                thresholds.append({"period": period, "fold": fold, "category": category, "train_p90_vnd": category_cutoff,
                                   "train_n": int(train.category.eq(category).sum()), "test_n": int(is_category.sum()),
                                   "test_tail_n": int((tail & is_category).sum())})
            for name in TARGET_MODELS:
                mode = FROZEN_MODES[name]
                direct = raw_prediction(train, valid, name, mode, "raw_vnd")
                log = archive_values(archived[name], valid, period, fold)
                for scale, values, origin in (("log", log, "frozen_log"), ("raw_vnd", direct, "refitted")):
                    predictions.append(prediction_rows(valid, period, fold, name, mode, scale, values, origin).assign(
                        train_p90_vnd=cutoff.to_numpy(), is_train_p90_tail=tail.to_numpy(),
                    ))
        print(f"Target scales done for {period} ({len(splits)} folds)", flush=True)
    predictions = pd.concat(predictions, ignore_index=True)
    assert_predictions(predictions, assigned, ["variant", "target_scale"], 9880, 18)
    assert predictions.groupby(KEYS).is_train_p90_tail.nunique().eq(1).all()
    assigned.to_csv(OUT / "target_fold_assignments.csv.gz", index=False)
    counts.to_csv(OUT / "target_fold_counts.csv", index=False)
    predictions.to_csv(OUT / "target_predictions.csv.gz", index=False)
    threshold_table = pd.DataFrame(thresholds)
    threshold_table.to_csv(OUT / "target_tail_thresholds.csv", index=False)
    target_score(predictions).to_csv(OUT / "target_summary.csv", index=False)
    write_manifest("target_manifest.json", manifest | {
        "restore_manifest_sha256": restored, "protocol": "within-period CV for the original nine both_types months",
        "archived_assignment_sha256": digest_file(EXTENDED / "validation_assignments.csv"),
        "archived_coverage_sha256": digest_file(EXTENDED / "period_coverage.csv"),
        "archived_sources": provenance, "months": list(folds), "folds": 35,
        "validation_n_per_variant": len(assigned), "validation_tail_n_per_variant": int(threshold_table.test_tail_n.sum()),
        "train_test_group_overlap_per_fold": 0, "variant_count": 18, "prediction_rows": len(predictions),
        "tail_rule": "test price >= its own category's train-fold P90 (linear quantile); thresholds never use test prices",
        "signed_error": "prediction after floor minus asking rent", "wape": "100 * sum(abs(error))/sum(actual)",
        "negative_raw_n": "count of predictions below zero after inverse for log, before floor for both scales",
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("restore", "time", "target"))
    stage = parser.parse_args().stage
    start = perf_counter()
    data, source, digest, fingerprint, dependencies = read_population()
    manifest = base_manifest(data, source, digest, fingerprint, dependencies)
    with threadpool_limits(limits=2):
        {"restore": run_controls, "time": run_time, "target": run_target}[stage](data, manifest)
    print(f"{stage} complete in {perf_counter() - start:.1f} seconds", flush=True)


if __name__ == "__main__":
    main()
