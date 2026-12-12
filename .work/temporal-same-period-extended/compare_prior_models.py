"""Add the original and previously tested estimators to the same-period folds."""

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
import pandas as pd


OUTPUT = Path(__file__).resolve().parent
PREVIOUS = OUTPUT.parent / "temporal-same-period-full"
sys.path.insert(0, str(PREVIOUS))
sys.path.insert(0, str(OUTPUT.parent / "temporal-split-followup"))
import compare_all_periods as full
import compare_split as split_followup


same_period = full.original
bench = same_period.bench
temporal = bench.original
ORIGINAL = ("median_global", "no_date", "elapsed", "calendar", "enriched")
HGB_TRIALS = (
    "recovered_no_date", "recovered_direct_mae", "recovered_project",
    split_followup.BLEND, split_followup.NO_ROOM_BEDROOMS,
    split_followup.LEAF, split_followup.PROJECT,
)
OTHER_TRIALS = ("rf_district_type", "ridge_pooled", "ridge_split")
UNCONSTRAINED_CHECKS = {"recovered_direct_mae", "ridge_pooled", "ridge_split"}
EXISTING = tuple(name for name, _, _ in same_period.STATISTICS) + same_period.MODELS
ALL_VARIANTS = (*EXISTING, *ORIGINAL, *HGB_TRIALS, *OTHER_TRIALS)
ALIASES = {
    "median_global": "baseline_global",
    "median_category": "baseline_category",
    "hgb_pooled": "recovered",
    "hgb_split": "recovered_split",
    "rf_pooled": "rf_pooled_all architecture",
    "rf_split": "rf_split_all architecture",
    "rf_district_type": "rf_district_type_all architecture",
    "ridge_pooled": "ridge_pooled_all architecture",
    "ridge_split": "ridge_split_all architecture",
}


def load_audited_population(population):
    path = temporal.ARCHIVE / "reconstructed_training_population.csv.gz"
    checksums = dict(
        line.split("  ", 1)[::-1]
        for line in (temporal.ARCHIVE / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    )
    digest = sha256(path.read_bytes()).hexdigest()
    assert digest == checksums[path.name]
    features = list(temporal.estimator("elapsed").features)
    audited = pd.read_csv(path, usecols=["observation_id", *features], float_precision="round_trip")
    audited = audited.set_index("observation_id")
    assert audited.index.is_unique and set(audited.index) == set(population.observation_id)
    aligned = audited.loc[population.observation_id]
    for field in ("category", "district_analysis", "valuation_date"):
        np.testing.assert_array_equal(aligned[field].to_numpy(), population[field].to_numpy())
    return audited, path, digest


def original_predictions(train, valid, audited):
    values = {"median_global": np.repeat(train.price_month_vnd.median(), len(valid))}
    audit_train = audited.loc[train.observation_id]
    audit_valid = audited.loc[valid.observation_id]
    for name in ("no_date", "elapsed", "calendar"):
        model = temporal.estimator(name).fit(audit_train, train.price_month_vnd.to_numpy())
        values[name] = model.predict(audit_valid)
    model = temporal.make_model("enriched").fit(train, train.price_month_vnd)
    values["enriched"] = model.predict(valid)
    return values


def forest_region_predictions(train, valid, reference):
    predictions = reference.copy()
    fallback = np.ones(len(valid), dtype=bool)
    district_fields = ["category", "district_analysis"]
    train_groups = train.groupby(district_fields).indices
    for key, indices in valid.groupby(district_fields).indices.items():
        train_indices = train_groups.get(key, ())
        if len(train_indices) >= bench.DISTRICT_MODEL_MIN:
            model = bench.fit_estimator(train.iloc[train_indices], "forest")
            predictions[indices] = model.predict(valid.iloc[indices])
            fallback[indices] = False
    return predictions, fallback


def hgb_predictions(train, valid, references, probe):
    pooled = references["hgb_pooled"]
    reference_split = references["hgb_split"]
    result = {split_followup.BLEND: split_followup.blend_predictions(reference_split, pooled)}
    checks = {}
    for name in ("recovered_no_date", "recovered_direct_mae", "recovered_project"):
        model = temporal.fit(name, temporal.make_model(name), train, train.price_month_vnd)
        result[name] = model.predict(valid)
        if probe and name in UNCONSTRAINED_CHECKS:
            checks[name] = temporal.behavior_probe(model)

    split = temporal.make_model("recovered_split").fit(train, train.price_month_vnd)
    np.testing.assert_allclose(split.predict(valid), reference_split, rtol=0, atol=1e-4)
    category_models = split.category_models_
    if bench.APARTMENT in category_models:
        apartment_features = (*category_models[bench.APARTMENT].features, "project_id")
        project = split_followup.replace_child(split, bench.APARTMENT, apartment_features, train)
        project_values = project.predict(valid)
    else:
        project_values = reference_split.copy()
    rooms = valid.category.eq(bench.ROOM).to_numpy()
    np.testing.assert_allclose(project_values[rooms], reference_split[rooms], rtol=0, atol=1e-4)
    result[split_followup.PROJECT] = project_values

    if bench.ROOM in category_models:
        room_features = tuple(f for f in category_models[bench.ROOM].features if f != "bedrooms_analysis")
        fewer = split_followup.replace_child(split, bench.ROOM, room_features, train)
        fewer_values = fewer.predict(valid)
    else:
        fewer_values = reference_split.copy()
    np.testing.assert_allclose(fewer_values[~rooms], reference_split[~rooms], rtol=0, atol=1e-4)
    result[split_followup.NO_ROOM_BEDROOMS] = fewer_values

    leaf = temporal.make_model("recovered_split")
    leaf.set_params(params=dict(leaf.params, min_samples_leaf=split_followup.MIN_LEAF))
    result[split_followup.LEAF] = leaf.fit(train, train.price_month_vnd).predict(valid)
    return result, checks


def other_predictions(train, valid, references, probe):
    local, fallback = forest_region_predictions(train, valid, references["rf_split"])
    pooled = bench.fit_estimator(train, "ridge")
    categories = bench.split_models(train, "ridge")
    split = bench.RoutedPredictor(train, categories, dict.fromkeys(categories, "same_period_category"))
    ridge_models = {"ridge_pooled": pooled, "ridge_split": split}
    predictions = {name: model.predict(valid) for name, model in ridge_models.items()}
    predictions["rf_district_type"] = local
    checks = {name: temporal.behavior_probe(model) for name, model in ridge_models.items()} if probe else {}
    return predictions, fallback, checks


def get_references(cached, period, fold, valid):
    same_fold = cached.loc[cached.period.eq(period) & cached.fold.eq(fold)]
    references = {}
    for name in ("hgb_pooled", "hgb_split", "rf_split"):
        rows = same_fold.loc[same_fold.variant.eq(name)].set_index("observation_id").loc[valid.observation_id]
        assert len(rows) == len(valid) and rows.index.is_unique
        for field in ("category", "split_group", "price_month_vnd", "valuation_date"):
            np.testing.assert_array_equal(rows[field].to_numpy(), valid[field].to_numpy())
        references[name] = rows.prediction_vnd.to_numpy()
    return references


def evaluate_stage(stage, folds, inputs, audited, cached):
    results, behavior = [], []
    for period, splits in folds.items():
        for fold, train, valid in splits:
            probe = period in same_period.PERIODS and fold == len(splits)
            fallback = False
            checks = {}
            if stage == "01-original-baselines":
                values = original_predictions(train, valid, audited)
            else:
                references = get_references(cached, period, fold, valid)
                if stage == "02-previous-hgb":
                    values, checks = hgb_predictions(train, valid, references, probe)
                else:
                    values, fallback, checks = other_predictions(train, valid, references, probe)
            for name, predictions in values.items():
                used_fallback = fallback if name == "rf_district_type" else False
                results.append(same_period.make_predictions(valid, period, fold, name, predictions, used_fallback))
            for name, check in checks.items():
                behavior.append(dict(period=period, fold=fold, variant=name, **check))
        print(f"{stage} | {period}: {len(splits)} folds complete", flush=True)
    predictions = pd.concat(results, ignore_index=True)
    summary, by_fold = same_period.summarize(predictions, inputs)
    folder = OUTPUT / stage
    folder.mkdir(exist_ok=True)
    predictions.to_csv(folder / "predictions.csv.gz", index=False, compression="gzip")
    summary.to_csv(folder / "comparison.csv", index=False)
    by_fold.to_csv(folder / "fold_metrics.csv", index=False)
    print(f"{stage} done: {len(summary)} configuration/period pairs", flush=True)
    return summary, by_fold, behavior


def origin(name):
    if name in ORIGINAL or name in ("median_category", "hgb_pooled"):
        return "original"
    return "ours"


def main():
    start = perf_counter()
    population, source, digest, fingerprint, dependencies = same_period.read_population()
    full_report = temporal.read_json(PREVIOUS / "run.json")
    assert full_report["dependencies"] == dependencies and full_report["model_inputs_sha256"] == digest
    audited, audited_path, audited_digest = load_audited_population(population)
    folds, assignments, coverage, counts = full.build_folds(population)
    prior_assignments = pd.read_csv(PREVIOUS / "validation_assignments.csv", float_precision="round_trip")
    order = full.PERIOD_KEYS
    pd.testing.assert_frame_equal(
        assignments.sort_values(order).reset_index(drop=True),
        prior_assignments.sort_values(order).reset_index(drop=True),
    )
    assert set(folds) == set(prior_assignments.period)
    cached_file = PREVIOUS / "02-models/predictions.csv.gz"
    cached = pd.read_csv(cached_file, float_precision="round_trip")
    comparisons = [pd.read_csv(PREVIOUS / "comparison.csv", float_precision="round_trip").drop(columns=["grain", "status"])]
    folds_results = [pd.read_csv(PREVIOUS / "fold_metrics.csv", float_precision="round_trip")]
    checks = []
    for stage in ("01-original-baselines", "02-previous-hgb", "03-previous-rf-ridge"):
        scores, per_fold, behavior = evaluate_stage(stage, folds, assignments, audited, cached)
        comparisons.append(scores)
        folds_results.append(per_fold)
        checks.extend(behavior)
    combined = pd.concat(comparisons, ignore_index=True)
    assert len(combined) == len(folds) * len(ALL_VARIANTS) and set(combined.variant) == set(ALL_VARIANTS)
    comparison, ranking, _ = full.aggregate(combined, coverage)
    for table in (comparison, ranking):
        table["origin"] = table.variant.map(origin)
        table["previous_name"] = table.variant.map(ALIASES).fillna(table.variant)
    comparison["rank_in_period"] = comparison.groupby("period").mae_vnd.rank(method="min").astype(int)
    comparison = comparison.sort_values(["grain", "period", "rank_in_period", "variant"])
    comparison.to_csv(OUTPUT / "comparison.csv", index=False)
    ranking.to_csv(OUTPUT / "aggregate_comparison.csv", index=False)
    comparison.loc[comparison.rank_in_period.eq(1)].to_csv(OUTPUT / "period_winners.csv", index=False)
    pd.concat(folds_results, ignore_index=True).to_csv(OUTPUT / "fold_metrics.csv", index=False)
    pd.DataFrame(checks).to_csv(OUTPUT / "behavior_checks.csv", index=False)
    assignments.to_csv(OUTPUT / "validation_assignments.csv", index=False)
    coverage.to_csv(OUTPUT / "period_coverage.csv", index=False)
    counts.to_csv(OUTPUT / "fold_counts.csv", index=False)
    assert sha256(source.read_bytes()).hexdigest() == digest
    assert sha256(audited_path.read_bytes()).hexdigest() == audited_digest
    report = {
        "completed_at_hanoi": datetime.now(temporal.ZONE).isoformat(),
        "evaluation_kind": "within_period_stratified_cross_validation",
        "source_fingerprint": fingerprint,
        "model_inputs_sha256": digest,
        "audited_population_sha256": audited_digest,
        "variant_count": len(ALL_VARIANTS),
        "period_count": len(folds),
        "fold_count": len(counts),
        "reused_same_period_variants": list(EXISTING),
        "aliases": ALIASES,
        "seconds": round(perf_counter() - start, 2),
    }
    (OUTPUT / "run.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(ranking.groupby("grain", sort=False).head(8).to_string(index=False), flush=True)
    print(f"Wrote {len(comparison)} scores from {len(ALL_VARIANTS)} unique configurations in {report['seconds']} seconds", flush=True)


if __name__ == "__main__":
    main()
