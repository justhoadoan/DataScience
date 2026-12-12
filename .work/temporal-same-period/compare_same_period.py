"""Evaluate within-period generalization with grouped, stratified folds."""

from datetime import datetime
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedKFold


OUTPUT = Path(__file__).resolve().parent
sys.path.insert(0, str(OUTPUT.parent / "temporal-window-bench"))
import compare_windows as bench


PERIODS = {
    "2026-10": ("2026-10",),
    "2026-11": ("2026-11",),
    "2026-Q4": ("2026-10", "2026-11", "2026-12"),
}
N_SPLITS = 5
SEED = 42
MIN_GROUPS_PER_TYPE = 25
STATISTICS = (
    ("median_category", "median", False),
    ("mean_category", "mean", False),
    ("median_district_category", "median", True),
    ("mean_district_category", "mean", True),
)
MODELS = ("hgb_pooled", "hgb_split", "rf_pooled", "rf_split")
KEYS = ["period", "fold", "observation_id"]


def read_population():
    archive = bench.original.ARCHIVE
    source = archive / "training_model_inputs.csv.gz"
    checksums = dict(
        line.split("  ", 1)[::-1]
        for line in (archive / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    )
    digest = sha256(source.read_bytes()).hexdigest()
    assert digest == checksums[source.name]
    metadata = bench.original.read_json(
        archive / "artifacts/models" / bench.original.ARTIFACT / "metadata.json"
    )
    dependencies = {package: version(package) for package in metadata["input"]["versions"]}
    assert dependencies == metadata["input"]["versions"]
    population = pd.read_csv(source, float_precision="round_trip")
    assert len(population) == 13354 and population.observation_id.is_unique
    assert set(population.category) == {bench.APARTMENT, bench.ROOM}
    return population, source, digest, metadata["run_fingerprint"], dependencies


def build_folds(population):
    folds, assignments, coverage = {}, [], []
    identity = [*bench.original.IDENTITY, "category", "price_month_vnd"]
    for period, months in PERIODS.items():
        subset = population.loc[population.valuation_date.str.startswith(months)]
        groups = subset.sort_values(["valuation_date", "observation_id"]).drop_duplicates("split_group")
        counts = groups.category.value_counts()
        assert min(counts[bench.APARTMENT], counts[bench.ROOM]) >= MIN_GROUPS_PER_TYPE
        coverage.append({
            "period": period,
            "observation_rows": len(subset),
            "deduplicated_groups": len(groups),
            "apartment_groups": int(counts[bench.APARTMENT]),
            "room_groups": int(counts[bench.ROOM]),
            "first_observation": groups.valuation_date.min(),
            "last_observation": groups.valuation_date.max(),
        })
        splitter = StratifiedKFold(n_splits=N_SPLITS, shuffle=True, random_state=SEED)
        folds[period] = []
        for fold, (train_indices, validation_indices) in enumerate(splitter.split(groups, groups.category), start=1):
            train, valid = groups.iloc[train_indices], groups.iloc[validation_indices]
            assert train.valuation_date.str.startswith(months).all()
            assert valid.valuation_date.str.startswith(months).all()
            assert set(train.split_group).isdisjoint(valid.split_group)
            assert valid.category.value_counts().min() >= MIN_GROUPS_PER_TYPE // N_SPLITS
            folds[period].append((fold, train, valid))
            assignments.append(valid[identity].assign(period=period, fold=fold))
        print(f"{period}: {len(groups):,} groups, {counts[bench.APARTMENT]:,} apartments and {counts[bench.ROOM]:,} rooms", flush=True)
    assignments = pd.concat(assignments, ignore_index=True)
    assert len(assignments) == sum(row["deduplicated_groups"] for row in coverage)
    assert not assignments.duplicated(["period", "split_group"]).any()
    return folds, assignments, pd.DataFrame(coverage)


def predict_statistic(train, valid, method, regional):
    category_values = bench.price_groups(train, "category", method, 1)
    predictions = valid.category.map(category_values).to_numpy(copy=True)
    if not regional:
        return predictions, np.zeros(len(valid), dtype=bool)
    fields = ["district_analysis", "category"]
    regional_values = bench.price_groups(train, fields, method, bench.STAT_MIN)
    fallback = np.ones(len(valid), dtype=bool)
    for index, key in enumerate(valid[fields].itertuples(index=False, name=None)):
        if key in regional_values:
            predictions[index] = regional_values[key]
            fallback[index] = False
    return predictions, fallback


def fit_and_predict(train, valid, name):
    pooled = name.endswith("pooled")
    model = bench.original.make_model("recovered" if pooled else "recovered_split")
    if name.startswith("rf_"):
        family = "monotone_forest_single" if pooled else "monotone_forest"
        model.set_params(family=family, params=bench.RF_PARAMS.copy())
    return model.fit(train, train.price_month_vnd).predict(valid)


def make_predictions(valid, period, fold, name, predictions, fallback):
    assert len(predictions) == len(valid) and np.isfinite(predictions).all()
    data = valid[[*bench.original.IDENTITY, "category", "price_month_vnd"]].copy()
    data["period"] = period
    data["fold"] = fold
    data["variant"] = name
    data["prediction_vnd"] = predictions
    data["absolute_error_vnd"] = (data.price_month_vnd - data.prediction_vnd).abs()
    data["used_category_fallback"] = fallback
    return data


def summarize(predictions, assignments):
    references = assignments.set_index(KEYS).sort_index()
    for _, rows in predictions.groupby("variant"):
        candidate = rows.set_index(KEYS).sort_index()
        assert candidate.index.is_unique
        pd.testing.assert_index_equal(candidate.index, references.index)
        for field in ("category", "split_group", "valuation_date", "price_month_vnd"):
            pd.testing.assert_series_equal(candidate[field], references[field])
    scores = predictions.groupby(["period", "variant"], sort=False).agg(
        validation_n=("observation_id", "size"),
        mae_vnd=("absolute_error_vnd", "mean"),
        fallback_n=("used_category_fallback", "sum"),
    )
    type_errors = predictions.groupby(["period", "variant", "category"]).absolute_error_vnd.mean().unstack()
    scores["apartment_mae_vnd"] = type_errors[bench.APARTMENT]
    scores["room_mae_vnd"] = type_errors[bench.ROOM]
    scores["fallback_pct"] = 100 * scores.fallback_n / scores.validation_n
    fold_scores = predictions.groupby(["period", "variant", "fold"], as_index=False).agg(
        validation_n=("observation_id", "size"),
        mae_vnd=("absolute_error_vnd", "mean"),
        fallback_n=("used_category_fallback", "sum"),
    )
    return scores.reset_index(), fold_scores


def save_stage(name, predictions, assignments):
    folder = OUTPUT / name
    folder.mkdir(exist_ok=True)
    predictions = pd.concat(predictions, ignore_index=True)
    scores, fold_scores = summarize(predictions, assignments)
    predictions.to_csv(folder / "predictions.csv.gz", index=False, compression="gzip")
    scores.to_csv(folder / "comparison.csv", index=False)
    fold_scores.to_csv(folder / "fold_metrics.csv", index=False)
    print(f"{name} complete", flush=True)
    for period, data in scores.groupby("period", sort=False):
        print(period, ", ".join(f"{row.variant} {row.mae_vnd:,.0f}" for row in data.itertuples()), flush=True)
    return scores, fold_scores


def main():
    start = perf_counter()
    population, source, digest, source_fingerprint, dependencies = read_population()
    folds, assignments, coverage = build_folds(population)
    assignments.to_csv(OUTPUT / "validation_assignments.csv", index=False)
    coverage.to_csv(OUTPUT / "period_coverage.csv", index=False)
    counts = []
    statistics = []
    for period, splits in folds.items():
        for fold, train, valid in splits:
            counts.append({
                "period": period,
                "fold": fold,
                "train_apartments": int(train.category.eq(bench.APARTMENT).sum()),
                "train_rooms": int(train.category.eq(bench.ROOM).sum()),
                "validation_apartments": int(valid.category.eq(bench.APARTMENT).sum()),
                "validation_rooms": int(valid.category.eq(bench.ROOM).sum()),
            })
            for name, method, regional in STATISTICS:
                prices, fallback = predict_statistic(train, valid, method, regional)
                statistics.append(make_predictions(valid, period, fold, name, prices, fallback))
    pd.DataFrame(counts).to_csv(OUTPUT / "fold_counts.csv", index=False)
    stats_scores, stats_folds = save_stage("01-statistics", statistics, assignments)
    models = []
    for period, splits in folds.items():
        for fold, train, valid in splits:
            for name in MODELS:
                prices = fit_and_predict(train, valid, name)
                models.append(make_predictions(valid, period, fold, name, prices, False))
            print(f"{period}, fold {fold}: {len(valid):,} validation cases", flush=True)
    model_scores, model_folds = save_stage("02-models", models, assignments)
    comparison = pd.concat([stats_scores, model_scores], ignore_index=True)
    assert len(comparison) == len(PERIODS) * (len(STATISTICS) + len(MODELS))
    assert sha256(source.read_bytes()).hexdigest() == digest
    comparison.to_csv(OUTPUT / "comparison.csv", index=False)
    pd.concat([stats_folds, model_folds], ignore_index=True).to_csv(OUTPUT / "fold_metrics.csv", index=False)
    report = {
        "completed_at_hanoi": datetime.now(bench.original.ZONE).isoformat(),
        "evaluation_kind": "within_period_stratified_cross_validation",
        "source_fingerprint": source_fingerprint,
        "model_inputs_sha256": digest,
        "dependencies": dependencies,
        "n_splits": N_SPLITS,
        "seed": SEED,
        "rf_params": dict(bench.RF_PARAMS, n_estimators=300, seed=SEED, n_jobs=2),
        "seconds": round(perf_counter() - start, 2),
        "periods": coverage.to_dict(orient="records"),
        "comparison": comparison.to_dict(orient="records"),
    }
    (OUTPUT / "comparison.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(comparison)} rows after {report['seconds']} seconds", flush=True)


if __name__ == "__main__":
    main()
