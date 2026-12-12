"""Evaluate the four proposed variants on the original archived folds."""

from contextlib import nullcontext
from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import platform
from time import perf_counter
from unittest.mock import patch

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from hanoi_rentals.analysis.audit import CATEGORIES
from hanoi_rentals.features.dates import ZONE
from hanoi_rentals.features.enrichment import enrich
from hanoi_rentals.modeling import training
from hanoi_rentals.modeling.behavior import behavior_probe
from hanoi_rentals.modeling.temporal import (
    chronological_folds,
    dated_population,
    estimator,
    variant_frame,
)


OUTPUT = Path(__file__).resolve().parent
ARCHIVE = OUTPUT.parent / "hanoi-rent-insight-45b83f36021b9ce9-recovery"
ARTIFACT = "45b83f36021b9ce9"
IDENTITY = ["observation_id", "property_id", "split_group", "valuation_date"]
PREDICTION_KEY = ["fold", "observation_id"]
BASELINES = ("recovered", "enriched")
CANDIDATES = (
    "recovered_no_date",
    "recovered_direct_mae",
    "recovered_project",
    "recovered_split",
)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def make_model(name):
    if name == "enriched":
        return estimator("enriched")
    model = estimator("recovered")
    if name == "recovered_no_date":
        model.set_params(features=tuple(f for f in model.features if f != "valuation_date"))
    elif name == "recovered_direct_mae":
        model.set_params(target="direct")
    elif name == "recovered_project":
        model.set_params(features=(*model.features, "project_id"))
    elif name == "recovered_split":
        model.set_params(family="monotone", adaptive_bedrooms=False)
    return model


def absolute_loss_histogram(**kwargs):
    return HistGradientBoostingRegressor(**(kwargs | {"loss": "absolute_error"}))


def fit(name, model, frame, target):
    # The archived wrapper fixes the default loss. Override that one argument
    # inside this experiment while leaving the archived source untouched.
    scope = (
        patch.object(training, "HistGradientBoostingRegressor", absolute_loss_histogram)
        if name == "recovered_direct_mae"
        else nullcontext()
    )
    with scope:
        return model.fit(frame, target)


def compare_folds(data, archive_reports):
    assignments = pd.read_csv(archive_reports / "fold_assignments.csv", dtype=str)
    predictions, fold_results = [], []
    for fold, (train, valid, purged) in enumerate(chronological_folds(data)):
        fold_assignments = assignments.loc[assignments.fold.eq(str(fold))]
        assert train.valuation_date.max() < valid.valuation_date.min()
        assert set(train.split_group).isdisjoint(valid.split_group)
        for role, cases in (("training", train), ("validation", valid)):
            expected = fold_assignments.loc[fold_assignments.role.eq(role), IDENTITY]
            pd.testing.assert_frame_equal(
                cases[IDENTITY].astype(str).sort_values("observation_id").reset_index(drop=True),
                expected.sort_values("observation_id").reset_index(drop=True),
            )
        fold_record = {
            "fold": fold,
            "training_end": train.valuation_date.max(),
            "validation_start": valid.valuation_date.min(),
            "validation_end": valid.valuation_date.max(),
            "training_n": len(train),
            "validation_n": len(valid),
            "purged_training_n": purged,
        }
        for name in (*BASELINES, *CANDIDATES):
            variant = "enriched" if name == "enriched" else "recovered"
            training_frame = variant_frame(train, variant)
            validation_frame = variant_frame(valid, variant)
            model = fit(name, make_model(name), training_frame, train.price_month_vnd)
            records = valid[[*IDENTITY, "category", "project_id", "price_month_vnd"]].copy()
            records["fold"] = fold
            records["variant"] = name
            records["prediction_vnd"] = model.predict(validation_frame)
            records["absolute_error_vnd"] = (records.price_month_vnd - records.prediction_vnd).abs()
            predictions.append(records)
            fold_results.append(dict(fold_record, variant=name, mae_vnd=records.absolute_error_vnd.mean()))
        print(f"Fold {fold + 1} completed: {len(train):,} train, {len(valid):,} validation", flush=True)
    assert len(fold_results) == 8 * (len(BASELINES) + len(CANDIDATES))
    return pd.concat(predictions, ignore_index=True), pd.DataFrame(fold_results)


def verify_baselines(predictions, archive_reports):
    saved = pd.read_csv(archive_reports / "predictions.csv", float_precision="round_trip")
    maxima = {}
    for name in BASELINES:
        actual = predictions.loc[predictions.variant.eq(name)].set_index(PREDICTION_KEY).sort_index()
        expected = saved.loc[saved.variant.eq(name)].set_index(PREDICTION_KEY).sort_index()
        assert len(actual) == len(expected) == 9742 and actual.index.is_unique
        pd.testing.assert_index_equal(actual.index, expected.index)
        pd.testing.assert_series_equal(actual.price_month_vnd, expected.price_month_vnd)
        difference = (actual.prediction_vnd - expected.prediction_vnd).abs().max()
        assert difference < 1e-4, (name, difference)
        maxima[name] = float(difference)
        print(f"{name} reproduced, max prediction difference {difference:.3g} VND", flush=True)
    return maxima


def scores(predictions, fold_results, data):
    baseline = predictions.loc[predictions.variant.eq("recovered")].set_index(PREDICTION_KEY).sort_index()
    baseline_error = baseline.absolute_error_vnd.mean()
    enriched_error = predictions.loc[predictions.variant.eq("enriched"), "absolute_error_vnd"].mean()
    baseline_categories = baseline.groupby("category").absolute_error_vnd.mean()
    baseline_november = baseline.loc[baseline.valuation_date.str.startswith("2026-11"), "absolute_error_vnd"].mean()
    november_count = int(baseline.valuation_date.str.startswith("2026-11").sum())
    assert november_count == 5318
    by_fold = fold_results.pivot(index="fold", columns="variant", values="mae_vnd")
    comparison = []
    for name in (*BASELINES, *CANDIDATES):
        rows = predictions.loc[predictions.variant.eq(name)].set_index(PREDICTION_KEY).sort_index()
        pd.testing.assert_index_equal(rows.index, baseline.index)
        for field in ("category", "price_month_vnd", "split_group", "valuation_date"):
            pd.testing.assert_series_equal(rows[field], baseline[field])
        absolute_errors = rows.absolute_error_vnd
        overall = training.metrics(rows.price_month_vnd, rows.prediction_vnd)
        categories = rows.groupby("category").absolute_error_vnd.mean()
        november = rows.loc[rows.valuation_date.str.startswith("2026-11")]
        known_project = rows.loc[rows.category.eq("can_ho_chung_cu") & rows.project_id.ne("Unknown") & rows.project_id.notna()]
        variant = "enriched" if name == "enriched" else "recovered"
        behavior = behavior_probe(fit(name, make_model(name), variant_frame(data, variant), data.price_month_vnd))
        category_delta = 100 * (categories / baseline_categories - 1)
        delta_recovered = 100 * (overall["mae_vnd"] / baseline_error - 1)
        comparison.append({
            "variant": name,
            "validation_n": int(len(rows)),
            "mae_vnd": overall["mae_vnd"],
            "delta_vs_recovered_pct": float(delta_recovered),
            "delta_vs_enriched_pct": float(100 * (overall["mae_vnd"] / enriched_error - 1)),
            "apartment_mae_vnd": float(categories["can_ho_chung_cu"]),
            "apartment_delta_vs_recovered_pct": float(category_delta["can_ho_chung_cu"]),
            "room_mae_vnd": float(categories["nha_tro"]),
            "room_delta_vs_recovered_pct": float(category_delta["nha_tro"]),
            "november_n": int(len(november)),
            "november_mae_vnd": float(november.absolute_error_vnd.mean()),
            "november_delta_vs_recovered_pct": float(100 * (november.absolute_error_vnd.mean() / baseline_november - 1)),
            "p90_absolute_error_vnd": float(absolute_errors.quantile(.9)),
            "known_project_apartment_n": int(len(known_project)),
            "known_project_apartment_mae_vnd": float(known_project.absolute_error_vnd.mean()),
            "folds_better_than_recovered": int(by_fold[name].lt(by_fold.recovered).sum()),
            "shape_violations": int(behavior["violations"]),
            "passes_trial_rule": bool(name in CANDIDATES and delta_recovered <= -1 and (category_delta <= 5).all() and behavior["violations"] == 0),
        })
    return comparison


def main():
    start = perf_counter()
    archive_reports = ARCHIVE / "reports/temporal"
    bundle = ARCHIVE / "artifacts/models" / ARTIFACT
    metadata = read_json(bundle / "metadata.json")
    python_dependencies = {p: version(p) for p in metadata["input"]["versions"]}
    assert python_dependencies == metadata["input"]["versions"], python_dependencies
    code = {name: sha256((ARCHIVE / "src/hanoi_rentals" / name).read_bytes()).hexdigest() for name in metadata["input"]["code"]}
    assert code == metadata["input"]["code"]
    database = ARCHIVE / "data/processed/observations.sqlite3"
    database_digest = sha256(database.read_bytes()).hexdigest()
    assert database_digest == read_json(ARCHIVE / "recovery_summary.json")["source_database_sha256"]
    data, audit = dated_population(ARCHIVE)
    data = enrich(data)
    original = pd.read_csv(bundle / "training_ids.csv", dtype=str)
    pd.testing.assert_frame_equal(
        data[IDENTITY].astype(str).sort_values("observation_id").reset_index(drop=True),
        original[IDENTITY].sort_values("observation_id").reset_index(drop=True),
    )
    csv_data = data.sort_values("observation_id").to_csv(index=False, lineterminator="\n").encode()
    run_fingerprint = sha256(csv_data + json.dumps({"code": code, "variant": "enriched"}, sort_keys=True).encode()).hexdigest()
    assert run_fingerprint == metadata["run_fingerprint"], run_fingerprint
    assert len(data) == 13354 and set(data.category) == set(CATEGORIES)
    print(f"Verified original population {ARTIFACT}: {len(data):,} eligible observations", flush=True)
    predictions, fold_results = compare_folds(data, archive_reports)
    baseline_difference = verify_baselines(predictions, archive_reports)
    comparison = scores(predictions, fold_results, data)
    assert sha256(database.read_bytes()).hexdigest() == database_digest
    results = {
        "completed_at_hanoi": datetime.now(ZONE).isoformat(),
        "evaluation_kind": "retrospective_chronological_development",
        "source_artifact": ARTIFACT,
        "source_fingerprint": run_fingerprint,
        "sqlite_sha256": database_digest,
        "python": platform.python_version(),
        "dependencies": python_dependencies,
        "training_population": audit,
        "folds": 8,
        "baseline_max_prediction_difference_vnd": baseline_difference,
        "seconds": round(perf_counter() - start, 2),
        "comparison": comparison,
    }
    predictions.to_csv(OUTPUT / "predictions.csv.gz", index=False, compression="gzip")
    fold_results.to_csv(OUTPUT / "fold_metrics.csv", index=False)
    pd.DataFrame(comparison).to_csv(OUTPUT / "comparison.csv", index=False)
    (OUTPUT / "comparison.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results, indent=2), flush=True)


if __name__ == "__main__":
    main()
