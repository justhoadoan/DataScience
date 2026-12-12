"""Paired November cutoff evaluation of two HGB9 training-row policies."""

import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits


OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
sys.path.insert(0, str(OUT.parent / "benchmark-followup"))
from run_model_followup import ARCHIVE, CONTROL_ATOL_VND, read_population
from hanoi_rentals.modeling import temporal


MODEL_VERSION = "45b83f36021b9ce9"
CUTOFF = "2026-11-01"
FOLD = 7
IDENTITY = ["property_id", "split_group", "category", "valuation_date", "price_month_vnd"]
BASELINE = "all_observations"
ALTERNATE = "earliest_group_month"
PREDICTION_COLUMNS = (f"prediction_{BASELINE}_vnd", f"prediction_{ALTERNATE}_vnd")
DRAWS = 10_000
SEED = 42


def file_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_source_and_runtime():
    metadata_path = ROOT / "artifacts" / "models" / MODEL_VERSION / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    dependencies = {name: version(name) for name in metadata["input"]["versions"]}
    assert dependencies == metadata["input"]["versions"]
    assert Path(temporal.__file__).resolve().is_relative_to(ARCHIVE / "src")
    for name, expected in metadata["input"]["code"].items():
        path = ARCHIVE / "src" / "hanoi_rentals" / name
        assert file_sha256(path) == expected, name
    return metadata, dependencies


def select_rows(data):
    current_month = data.loc[data.valuation_date.ge(CUTOFF)]
    assert len(data) == 13_354 and data.observation_id.is_unique
    assert len(current_month) == 8579 and current_month.month.unique().tolist() == ["2026-11"]
    validation = (current_month.sort_values(["valuation_date", "observation_id"])
                  .drop_duplicates("split_group").set_index("observation_id").sort_index())
    assert len(validation) == 5318 and validation.split_group.is_unique

    historical = data.loc[data.valuation_date.lt(CUTOFF)]
    full = historical.loc[~historical.split_group.isin(validation.split_group)]
    representative_ids = (full.sort_values(["valuation_date", "observation_id"])
                          .drop_duplicates(["split_group", "month"]).observation_id)
    # Keep the rows' original order to isolate the change to which rows we fit on.
    reduced = full.loc[full.observation_id.isin(representative_ids)]
    assert len(full) == 3452 and len(reduced) == 3352
    assert set(full.split_group) == set(reduced.split_group)
    assert not set(full.split_group).intersection(validation.split_group)
    assert full.valuation_date.max() < validation.valuation_date.min()
    return {BASELINE: full, ALTERNATE: reduced}, validation


def verify_frozen_fold(train, validation, archive):
    path = archive / "fold_assignments.csv"
    assignments = pd.read_csv(path, usecols=["observation_id", "property_id", "split_group", "valuation_date", "fold", "role"])
    columns = ["property_id", "split_group", "valuation_date"]
    assignments = assignments.loc[assignments.fold.eq(FOLD)]
    for role, candidate in (("training", train.set_index("observation_id").sort_index()),
                            ("validation", validation)):
        known = assignments.loc[assignments.role.eq(role)].set_index("observation_id").sort_index()
        pd.testing.assert_frame_equal(candidate[columns], known[columns])
    return file_sha256(path)


def fit_and_score(train_sets, validation, features):
    output = validation[IDENTITY].copy()
    with threadpool_limits(limits=2):
        for policy, training in train_sets.items():
            model = temporal.estimator("enriched")
            assert list(model.features) == features
            estimates = model.fit(training, training.price_month_vnd).predict(validation)
            assert len(estimates) == len(output) and np.isfinite(estimates).all()
            output[f"prediction_{policy}_vnd"] = estimates
            output[f"absolute_error_{policy}_vnd"] = output.price_month_vnd.sub(estimates).abs()
            print(f"Fitted {policy} on {len(training):,} rows.", flush=True)
    return output


def verify_control(predictions, archive):
    path = archive / "predictions.csv"
    archived = pd.read_csv(path, float_precision="round_trip")
    archived = archived.loc[archived["fold"].eq(FOLD) & archived["variant"].eq("enriched")]
    archived = archived.set_index("observation_id").sort_index()
    # Property IDs were stored with fold assignments; prediction archives carry the other identity fields.
    identity = IDENTITY[1:]
    pd.testing.assert_frame_equal(predictions[identity], archived[identity])
    np.testing.assert_allclose(predictions[PREDICTION_COLUMNS[0]], archived.prediction_vnd,
                               rtol=0, atol=CONTROL_ATOL_VND)
    return float(predictions[PREDICTION_COLUMNS[0]].sub(archived.prediction_vnd).abs().max()), file_sha256(path)


def metrics(predictions):
    results = []
    for sample, rows in [("all", predictions), *predictions.groupby("category", sort=True)]:
        for policy in (BASELINE, ALTERNATE):
            error = rows[f"absolute_error_{policy}_vnd"]
            results.append({"training_policy": policy, "test_slice": sample, "n": len(rows),
                            "mae_vnd": error.mean(), "wape_pct": 100 * error.sum() / rows.price_month_vnd.sum()})
    return pd.DataFrame(results)


def bootstrap(predictions):
    # Each score is for one November representative, so a row is one property group.
    rows = predictions.assign(delta_abs_error_vnd=(predictions[f"absolute_error_{ALTERNATE}_vnd"]
                                                    - predictions[f"absolute_error_{BASELINE}_vnd"]))
    columns = ["delta_abs_error_vnd", "price_month_vnd"]
    by_type = {name: group[columns].to_numpy() for name, group in rows.groupby("category", sort=True)}
    totals = {name: np.empty((DRAWS, len(columns))) for name in by_type}
    rng = np.random.default_rng(SEED)
    batch = 64
    for first in range(0, DRAWS, batch):
        last = min(first + batch, DRAWS)
        for category, values in by_type.items():
            indices = rng.integers(0, len(values), size=(last - first, len(values)), dtype=np.int32)
            totals[category][first:last] = values[indices].sum(axis=1)
    totals["all"] = sum(totals.values())

    results = []
    for sample, group in [("all", rows), *rows.groupby("category", sort=True)]:
        draw = totals[sample]
        delta = group.delta_abs_error_vnd
        mae_low, mae_high = np.percentile(draw[:, 0] / len(group), [2.5, 97.5])
        wape_low, wape_high = np.percentile(100 * draw[:, 0] / draw[:, 1], [2.5, 97.5])
        results.append({"test_slice": sample, "n": len(group), "bootstrap_draws": DRAWS,
                        "seed": SEED, "delta_mae_vnd": delta.mean(), "mae_ci95_low_vnd": mae_low,
                        "mae_ci95_high_vnd": mae_high, "delta_wape_pp": 100 * delta.sum() / group.price_month_vnd.sum(),
                        "wape_ci95_low_pp": wape_low, "wape_ci95_high_pp": wape_high,
                        "earliest_wins": int(delta.lt(0).sum()), "all_wins": int(delta.gt(0).sum()),
                        "ties": int(delta.eq(0).sum())})
    return pd.DataFrame(results)


def main():
    metadata, dependencies = verify_source_and_runtime()
    data, source, digest, fingerprint, _ = read_population()
    assert fingerprint == metadata["run_fingerprint"]
    train_sets, validation = select_rows(data)
    archive = ARCHIVE / "reports" / "temporal"
    assignment_hash = verify_frozen_fold(train_sets[BASELINE], validation, archive)
    result = fit_and_score(train_sets, validation, metadata["feature_schema"])
    control_delta, archived_predictions_hash = verify_control(result, archive)
    point = metrics(result)
    ci = bootstrap(result)
    training = pd.DataFrame([
        {"training_policy": policy, "train_slice": sample, "n": len(rows),
         "property_groups": rows.split_group.nunique(),
         "group_months": len(rows.drop_duplicates(["split_group", "month"]))}
        for policy, tr in train_sets.items()
        for sample, rows in [("all", tr), *tr.groupby("category", sort=True)]
    ])
    manifest = {
        "source_model_configuration": MODEL_VERSION,
        "run_fingerprint": fingerprint,
        "script_sha256": file_sha256(Path(__file__)),
        "source_file": Path(source).relative_to(ROOT).as_posix(),
        "source_sha256": digest,
        "dependencies": dependencies,
        "cutoff_exclusive": CUTOFF,
        "archived_fold": FOLD,
        "archived_fold_assignments_sha256": assignment_hash,
        "archived_fold_predictions_sha256": archived_predictions_hash,
        "full_training_control_max_delta_vnd": control_delta,
        "validation_n": len(validation),
        "validation_start": validation.valuation_date.min(),
        "validation_end": validation.valuation_date.max(),
        "validation_identity": "Earliest dated observation per November group, ties broken by observation ID. All November groups excluded from both training sets.",
        "feature_schema": metadata["feature_schema"],
        "bootstrap_contrast": f"{ALTERNATE} minus {BASELINE}",
        "bootstrap_method": "Paired percentile intervals, resampling November property groups with replacement within each property type. Fitted models are fixed.",
    }
    for table, filename in ((training, "training-coverage.csv"), (point, "metrics.csv"), (ci, "paired-bootstrap.csv")):
        table.to_csv(OUT / filename, index=False, float_format="%.9f")
    result.to_csv(OUT / "paired-predictions.csv.gz")
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Original fold 7 full-training control maximum difference: {control_delta:g} VND")
    print(point.to_string(index=False))
    print(ci.to_string(index=False))


if __name__ == "__main__":
    main()
