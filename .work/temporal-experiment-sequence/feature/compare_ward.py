"""Measure the effect of adding ward to recovered pooled HGB on the saved folds."""

import json
from pathlib import Path
import sys
from time import perf_counter

import pandas as pd


OUTPUT = Path(__file__).resolve().parent
WORK = OUTPUT.parents[1]
SAVED = WORK / "temporal-same-period-extended"
sys.path.insert(0, str(WORK / "temporal-same-period-full"))
import compare_all_periods as full


same_period = full.original
original = same_period.bench.original
VARIANT = "recovered_ward"


def main():
    start = perf_counter()
    population, source, digest, fingerprint, dependencies = same_period.read_population()
    saved_report = original.read_json(SAVED / "run.json")
    assert saved_report["model_inputs_sha256"] == digest
    assert saved_report["source_fingerprint"] == fingerprint
    folds, assignments, coverage, _ = full.build_folds(population)

    eligible = coverage.loc[coverage.status.eq("both_types")]
    assert eligible.grain.value_counts().to_dict() == {"month": 9, "quarter": 5}
    assert eligible.folds.sum() == 60
    assert eligible.groupby("grain")["groups"].sum().to_dict() == {"month": 9880, "quarter": 8691}
    periods = set(eligible.period)

    saved_assignments = pd.read_csv(SAVED / "validation_assignments.csv", float_precision="round_trip")
    saved_assignments = saved_assignments.loc[saved_assignments.period.isin(periods)]
    assignments = assignments.loc[assignments.period.isin(periods), saved_assignments.columns]
    keys = same_period.KEYS
    pd.testing.assert_frame_equal(
        assignments.sort_values(keys).reset_index(drop=True),
        saved_assignments.sort_values(keys).reset_index(drop=True),
    )

    predictions = []
    feature_names = None
    for period, splits in folds.items():
        if period not in periods:
            continue
        for fold, train, valid in splits:
            assert set(train.split_group).isdisjoint(valid.split_group)
            model = original.make_model("recovered")
            assert len(model.features) == 6 and "ward_key" not in model.features
            model.set_params(features=(*model.features, "ward_key"))
            feature_names = model.features
            model.fit(train, train.price_month_vnd)
            predictions.append(same_period.make_predictions(
                valid, period, fold, VARIANT, model.predict(valid), False,
            ))
        print(f"{period}: {len(splits)} ward-ablation folds complete", flush=True)

    predicted = pd.concat(predictions, ignore_index=True)
    comparison, fold_metrics = same_period.summarize(predicted, assignments)
    assert len(comparison) == 14 and len(fold_metrics) == 60
    predicted.to_csv(OUTPUT / "predictions.csv.gz", index=False, compression="gzip")
    comparison.to_csv(OUTPUT / "comparison.csv", index=False)
    fold_metrics.to_csv(OUTPUT / "fold_metrics.csv", index=False)
    report = {
        "variant": VARIANT,
        "features": list(feature_names),
        "source_fingerprint": fingerprint,
        "model_inputs_sha256": digest,
        "dependencies": dependencies,
        "folds": len(fold_metrics),
        "validation_rows": len(predicted),
        "seconds": round(perf_counter() - start, 2),
    }
    (OUTPUT / "run.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
