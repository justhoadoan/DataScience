"""Complete the within-period comparison for every month and quarter in the archive."""

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

import pandas as pd
from sklearn.model_selection import StratifiedKFold


OUTPUT = Path(__file__).resolve().parent
PREVIOUS = OUTPUT.parent / "temporal-same-period"
sys.path.insert(0, str(PREVIOUS))
import compare_same_period as original


MIN_VALIDATION_PER_TYPE = 5
MAX_FOLDS = original.N_SPLITS
PERIOD_KEYS = ["period", "split_group"]


def period_populations(population):
    observed = population.valuation_date.str[:7]
    months = pd.period_range(observed.min(), observed.max(), freq="M")
    for month in months:
        yield str(month), "month", population.loc[observed.eq(str(month))]
    quarter_by_month = {str(month): str(month.asfreq("Q")) for month in months}
    by_quarter = observed.map(quarter_by_month)
    for quarter in dict.fromkeys(quarter_by_month.values()):
        yield quarter.replace("Q", "-Q"), "quarter", population.loc[by_quarter.eq(quarter)]


def build_folds(population):
    coverage, counts, assignments, folds = [], [], [], {}
    identity = [*original.bench.original.IDENTITY, "category", "price_month_vnd"]
    for period, grain, subset in period_populations(population):
        groups = subset.sort_values(["valuation_date", "observation_id"]).drop_duplicates("split_group")
        by_type = groups.category.value_counts()
        n_splits = min(MAX_FOLDS, int(by_type.min()) // MIN_VALIDATION_PER_TYPE) if len(by_type) else 0
        if n_splits >= 2:
            status = "both_types" if len(by_type) == 2 else "single_type"
        else:
            status = "too_few_groups" if len(groups) else "no_observations"
        coverage.append({
            "period": period,
            "grain": grain,
            "status": status,
            "observation_rows": len(subset),
            "groups": len(groups),
            "apartment_groups": int(by_type.get(original.bench.APARTMENT, 0)),
            "room_groups": int(by_type.get(original.bench.ROOM, 0)),
            "folds": n_splits if n_splits >= 2 else 0,
            "first_observation": subset.valuation_date.min(),
            "last_observation": subset.valuation_date.max(),
        })
        if n_splits < 2:
            continue
        splitter = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=original.SEED)
        folds[period] = []
        for fold, (train_indices, validation_indices) in enumerate(splitter.split(groups, groups.category), start=1):
            train, valid = groups.iloc[train_indices], groups.iloc[validation_indices]
            assert set(train.split_group).isdisjoint(valid.split_group)
            assert valid.category.value_counts().min() >= MIN_VALIDATION_PER_TYPE
            assert set(train.category) == set(valid.category) == set(by_type.index)
            folds[period].append((fold, train, valid))
            assignments.append(valid[identity].assign(period=period, fold=fold))
            counts.append({
                "period": period, "fold": fold,
                "train_apartments": int(train.category.eq(original.bench.APARTMENT).sum()),
                "train_rooms": int(train.category.eq(original.bench.ROOM).sum()),
                "validation_apartments": int(valid.category.eq(original.bench.APARTMENT).sum()),
                "validation_rooms": int(valid.category.eq(original.bench.ROOM).sum()),
            })
        print(f"{period}: {len(groups):,} groups, {n_splits} folds, {status}", flush=True)
    assignments = pd.concat(assignments, ignore_index=True)
    assert not assignments.duplicated(PERIOD_KEYS).any()
    return folds, assignments, pd.DataFrame(coverage), pd.DataFrame(counts)


def cached_models(assignments, dependencies, source_digest):
    report = original.bench.original.read_json(PREVIOUS / "comparison.json")
    assert report["dependencies"] == dependencies and report["model_inputs_sha256"] == source_digest
    prior_assignments = pd.read_csv(PREVIOUS / "validation_assignments.csv", float_precision="round_trip")
    periods = set(prior_assignments.period)
    current = assignments.loc[assignments.period.isin(periods), prior_assignments.columns]
    pd.testing.assert_frame_equal(
        current.sort_values(PERIOD_KEYS).reset_index(drop=True),
        prior_assignments.sort_values(PERIOD_KEYS).reset_index(drop=True),
    )
    predictions = pd.read_csv(PREVIOUS / "02-models/predictions.csv.gz", float_precision="round_trip")
    assert set(predictions.period) == periods
    assert set(predictions.variant) == set(original.MODELS)
    print("Reusing identical model predictions for " + ", ".join(sorted(periods)), flush=True)
    return periods, predictions


def save_stage(name, periods, assignments):
    destination = OUTPUT / name
    destination.mkdir(exist_ok=True)
    predictions = pd.concat(periods, ignore_index=True)
    comparison, fold_metrics = original.summarize(predictions, assignments)
    predictions.to_csv(destination / "predictions.csv.gz", index=False, compression="gzip")
    comparison.to_csv(destination / "comparison.csv", index=False)
    fold_metrics.to_csv(destination / "fold_metrics.csv", index=False)
    print(f"{name} complete: {len(comparison)} period/configuration pairs", flush=True)
    return comparison, fold_metrics


def aggregate(comparison, coverage):
    scopes = coverage[["period", "grain", "status"]]
    scores = comparison.merge(scopes, on="period", validate="many_to_one")
    requested = scores.loc[scores.status.eq("both_types")]
    aggregate_rows = []
    for (grain, model), rows in requested.groupby(["grain", "variant"], sort=False):
        total = int(rows.validation_n.sum())
        aggregate_rows.append({
            "grain": grain, "variant": model, "period_count": len(rows),
            "validation_n": total,
            "weighted_mae_vnd": float((rows.validation_n * rows.mae_vnd).sum() / total),
            "equal_period_mae_vnd": float(rows.mae_vnd.mean()),
        })
    ranking = pd.DataFrame(aggregate_rows).sort_values(["grain", "weighted_mae_vnd"])
    statistics = {name for name, _, _ in original.STATISTICS}
    winners = []
    for period, group in scores.groupby("period", sort=False):
        best_stats = group.loc[group.variant.isin(statistics)].sort_values("mae_vnd").iloc[0]
        best_model = group.loc[group.variant.isin(original.MODELS)].sort_values("mae_vnd").iloc[0]
        winners.append({
            "period": period,
            "grain": best_model.grain,
            "status": best_model.status,
            "validation_n": int(best_model.validation_n),
            "best_statistic": best_stats.variant,
            "best_statistic_mae_vnd": float(best_stats.mae_vnd),
            "best_model": best_model.variant,
            "best_model_mae_vnd": float(best_model.mae_vnd),
            "gain_vs_best_statistic_pct": float(100 * (1 - best_model.mae_vnd / best_stats.mae_vnd)),
        })
    return scores, ranking, pd.DataFrame(winners)


def main():
    start = perf_counter()
    population, source, digest, fingerprint, dependencies = original.read_population()
    folds, assignments, coverage, counts = build_folds(population)
    assignments.to_csv(OUTPUT / "validation_assignments.csv", index=False)
    coverage.to_csv(OUTPUT / "period_coverage.csv", index=False)
    counts.to_csv(OUTPUT / "fold_counts.csv", index=False)

    statistics = []
    for period, period_folds in folds.items():
        for fold, train, valid in period_folds:
            for name, method, regional in original.STATISTICS:
                prices, fallback = original.predict_statistic(train, valid, method, regional)
                statistics.append(original.make_predictions(valid, period, fold, name, prices, fallback))
    stats_scores, stats_folds = save_stage("01-statistics", statistics, assignments)

    cached_periods, cached = cached_models(assignments, dependencies, digest)
    model_predictions = [cached]
    for period, period_folds in folds.items():
        if period in cached_periods:
            continue
        for fold, train, valid in period_folds:
            for name in original.MODELS:
                prices = original.fit_and_predict(train, valid, name)
                model_predictions.append(original.make_predictions(valid, period, fold, name, prices, False))
        print(f"{period}: trained {len(period_folds)} folds for all 4 model configurations", flush=True)
    model_scores, model_folds = save_stage("02-models", model_predictions, assignments)

    metrics = pd.concat([stats_scores, model_scores], ignore_index=True)
    comparison, ranking, winners = aggregate(metrics, coverage)
    assert len(comparison) == len(folds) * (len(original.STATISTICS) + len(original.MODELS))
    assert sha256(source.read_bytes()).hexdigest() == digest
    comparison.to_csv(OUTPUT / "comparison.csv", index=False)
    ranking.to_csv(OUTPUT / "aggregate_comparison.csv", index=False)
    winners.to_csv(OUTPUT / "period_winners.csv", index=False)
    pd.concat([stats_folds, model_folds], ignore_index=True).to_csv(OUTPUT / "fold_metrics.csv", index=False)
    report = {
        "completed_at_hanoi": datetime.now(original.bench.original.ZONE).isoformat(),
        "evaluation_kind": "within_period_stratified_cross_validation",
        "source_fingerprint": fingerprint,
        "model_inputs_sha256": digest,
        "dependencies": dependencies,
        "seed": original.SEED,
        "minimum_validation_groups_per_present_type": MIN_VALIDATION_PER_TYPE,
        "max_folds": MAX_FOLDS,
        "reused_model_predictions": sorted(cached_periods),
        "evaluated_periods": len(folds),
        "configuration_period_comparisons": len(comparison),
        "seconds": round(perf_counter() - start, 2),
    }
    (OUTPUT / "run.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(ranking.to_string(index=False), flush=True)
    print(winners.to_string(index=False), flush=True)
    print(f"Wrote {len(comparison)} results in {report['seconds']} seconds", flush=True)


if __name__ == "__main__":
    main()
