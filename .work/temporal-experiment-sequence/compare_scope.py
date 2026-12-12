"""Compare label availability in the target month, its quarter and the archive."""

from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parent
PREVIOUS = ROOT.parent / "temporal-same-period-extended"
FULL_BENCHMARK = ROOT.parent / "temporal-same-period-full"
sys.path.insert(0, str(FULL_BENCHMARK))
import compare_all_periods as full


same_period = full.original
archived = same_period.bench.original
OUTPUT = ROOT / "scope"
MONTH = "hgb_pooled"
QUARTER = "hgb_train_quarter"
ALL = "hgb_train_archive"
SCOPES = (MONTH, QUARTER, ALL)


def select_month_folds(population, digest, fingerprint, dependencies):
    previous_run = archived.read_json(PREVIOUS / "run.json")
    month_run = archived.read_json(FULL_BENCHMARK / "run.json")
    assert previous_run["source_fingerprint"] == fingerprint
    assert previous_run["model_inputs_sha256"] == month_run["model_inputs_sha256"] == digest
    assert month_run["dependencies"] == dependencies
    all_folds, assignments, coverage, _ = full.build_folds(population)
    both = coverage.loc[coverage.status.eq("both_types") & coverage.grain.eq("month")]
    folds = {period: all_folds[period] for period in both.period}
    assert len(folds) == 9 and sum(map(len, folds.values())) == 35
    relevant = assignments.loc[assignments.period.isin(folds)]
    saved = pd.read_csv(PREVIOUS / "validation_assignments.csv", float_precision="round_trip")
    saved = saved.loc[saved.period.isin(folds)]
    order = same_period.KEYS
    pd.testing.assert_frame_equal(
        relevant.sort_values(order).reset_index(drop=True),
        saved.sort_values(order).reset_index(drop=True),
    )
    assert len(relevant) == 9880
    return folds, relevant


def cached_month_predictions(periods, assignments):
    previous = FULL_BENCHMARK / "02-models/predictions.csv.gz"
    stored = pd.read_csv(previous, float_precision="round_trip")
    month = stored.loc[stored.variant.eq(MONTH) & stored.period.isin(periods)].copy()
    actual = month.set_index(same_period.KEYS).sort_index()
    expected = assignments.set_index(same_period.KEYS).sort_index()
    assert actual.index.is_unique
    pd.testing.assert_index_equal(actual.index, expected.index)
    for field in ("category", "price_month_vnd", "valuation_date", "split_group", "property_id"):
        pd.testing.assert_series_equal(actual[field], expected[field])
    expected_error = (actual.price_month_vnd - actual.prediction_vnd).abs()
    np.testing.assert_allclose(expected_error, actual.absolute_error_vnd, rtol=0, atol=1e-8)
    return month


def add_groups(base, candidates):
    selected = candidates.loc[~candidates.split_group.isin(base.split_group)].drop_duplicates("split_group")
    return pd.concat([base, selected], ignore_index=True)


def nested_training(month_train, valid, archive, quarter):
    held_out = set(valid.split_group)
    available = archive.loc[~archive.split_group.isin(held_out)]
    within_quarter = available.loc[available.archive_quarter.eq(quarter)]
    quarter_train = add_groups(month_train, within_quarter)
    full_train = add_groups(quarter_train, available)

    assert set(month_train.split_group).issubset(within_quarter.split_group)
    assert set(quarter_train.split_group) == set(within_quarter.split_group)
    assert set(full_train.split_group) == set(available.split_group)
    for frame in (month_train, quarter_train, full_train):
        assert frame.split_group.is_unique and held_out.isdisjoint(frame.split_group)
    assert quarter_train.archive_quarter.eq(quarter).all()
    assert quarter_train.observation_id.iloc[:len(month_train)].tolist() == month_train.observation_id.tolist()
    assert full_train.observation_id.iloc[:len(quarter_train)].tolist() == quarter_train.observation_id.tolist()
    return quarter_train, full_train


def summarize_scope(scores):
    rows = []
    for name, periods in scores.groupby("variant", sort=False):
        n = int(periods.validation_n.sum())
        rows.append({
            "variant": name,
            "period_count": len(periods),
            "validation_n": n,
            "weighted_mae_vnd": (periods.mae_vnd * periods.validation_n).sum() / n,
            "equal_period_mae_vnd": periods.mae_vnd.mean(),
        })
    return pd.DataFrame(rows)


def main():
    start = perf_counter()
    population, source, digest, fingerprint, dependencies = same_period.read_population()
    months, assignments = select_month_folds(population, digest, fingerprint, dependencies)
    quarter_column = pd.PeriodIndex(population.valuation_date, freq="Q").astype(str)
    archive = population.assign(archive_quarter=quarter_column).sort_values(["valuation_date", "observation_id"])
    predictions = [cached_month_predictions(months, assignments)]
    coverage = []
    for period, folds in months.items():
        quarter = str(pd.Period(period, freq="M").asfreq("Q"))
        for fold, train, valid in folds:
            assert train.valuation_date.str.startswith(period).all()
            assert valid.valuation_date.str.startswith(period).all()
            month_train = train.assign(archive_quarter=quarter)
            quarter_train, full_train = nested_training(month_train, valid, archive, quarter)
            for name, sample in zip(SCOPES, (month_train, quarter_train, full_train), strict=True):
                coverage.append({
                    "period": period,
                    "fold": fold,
                    "variant": name,
                    "train_groups": len(sample),
                    "train_apartments": int(sample.category.eq(same_period.bench.APARTMENT).sum()),
                    "train_rooms": int(sample.category.eq(same_period.bench.ROOM).sum()),
                    "first_train_date": sample.valuation_date.min(),
                    "last_train_date": sample.valuation_date.max(),
                    "validation_n": len(valid),
                })
                if name != MONTH:
                    model = archived.make_model("recovered").fit(sample, sample.price_month_vnd)
                    prices = model.predict(valid)
                    predictions.append(same_period.make_predictions(valid, period, fold, name, prices, False))
        print(f"{period}: completed {len(folds)} folds with three matched training scopes", flush=True)
    predictions = pd.concat(predictions, ignore_index=True)
    scores, folds = same_period.summarize(predictions, assignments)
    aggregate = summarize_scope(scores)
    assert set(aggregate.variant) == set(SCOPES) and aggregate.validation_n.eq(9880).all()
    assert sha256(source.read_bytes()).hexdigest() == digest
    OUTPUT.mkdir(exist_ok=True)
    predictions.to_csv(OUTPUT / "predictions.csv.gz", index=False, compression="gzip")
    scores.to_csv(OUTPUT / "comparison.csv", index=False)
    folds.to_csv(OUTPUT / "fold_metrics.csv", index=False)
    pd.DataFrame(coverage).to_csv(OUTPUT / "train_coverage.csv", index=False)
    aggregate.to_csv(OUTPUT / "aggregate_comparison.csv", index=False)
    report = {
        "completed_at_hanoi": datetime.now(archived.ZONE).isoformat(),
        "source_fingerprint": fingerprint,
        "model_inputs_sha256": digest,
        "dependencies": dependencies,
        "evaluation_kind": "retrospective_matched_month_validation",
        "reference": MONTH,
        "new_settings": [QUARTER, ALL],
        "fits": 70,
        "validation_n_per_setting": 9880,
        "seconds": round(perf_counter() - start, 2),
    }
    (OUTPUT / "run.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(aggregate.to_string(index=False), flush=True)


if __name__ == "__main__":
    main()
