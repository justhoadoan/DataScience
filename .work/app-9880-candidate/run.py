"""Fit an isolated HGB9 candidate on exactly the 9,880 report observations."""

from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import sys

import joblib
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits


OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
sys.path.insert(0, str(OUT.parent / "benchmark-followup"))
from run_model_followup import ARCHIVE, EXTENDED, read_fold_archive, read_population
from hanoi_rentals.modeling import temporal
from hanoi_rentals.modeling.behavior import behavior_probe


SOURCE_VERSION = "45b83f36021b9ce9"
IDS = ["observation_id", "property_id", "split_group", "valuation_date"]
MATCH = [*IDS, "category", "price_month_vnd", "period"]
CONFIG = {
    "source_variant": "enriched",
    "family": "monotone_single",
    "target": "natural_log_monthly_asking_rent",
    "loss": "squared_error",
    "max_iter": 200,
    "learning_rate": 0.07,
    "max_leaf_nodes": 15,
    "min_samples_leaf": 20,
    "early_stopping": False,
    "random_state": 42,
    "date_feature": "elapsed_days",
    "monotone_increasing": ["area_analysis_m2", "bedrooms_analysis"],
}


def file_sha256(path):
    return sha256(path.read_bytes()).hexdigest()


def match_training_rows(data):
    _, assignments, fold_counts = read_fold_archive(data)
    assert len(assignments) == 9880 and len(fold_counts) == 35
    scored = data.loc[data.observation_id.isin(assignments.observation_id)].copy()
    scored["period"] = scored["month"]
    assert len(scored) == len(assignments) and scored.observation_id.is_unique
    assert len(scored[["period", "split_group"]].drop_duplicates()) == len(scored)
    pd.testing.assert_frame_equal(
        scored[MATCH].sort_values("observation_id").reset_index(drop=True),
        assignments[MATCH].sort_values("observation_id").reset_index(drop=True),
    )
    assert scored.groupby("category").size().to_dict() == {"can_ho_chung_cu": 5873, "nha_tro": 4007}
    # Keep the prepared source CSV's original order for fitting.
    return scored, assignments


def score_training_rows(model, rows, features):
    estimate = model.predict(rows[features])
    assert np.isfinite(estimate).all() and (estimate > 0).all()
    errors = rows.price_month_vnd.sub(estimate).abs()
    scored = rows.assign(absolute_error=errors)
    return {
        label: {"n": len(group), "mae_vnd_month": float(group.absolute_error.mean()),
                "wape_pct": float(100 * group.absolute_error.sum() / group.price_month_vnd.sum())}
        for label, group in [("all", scored), *scored.groupby("category", sort=True)]
    }, estimate


def main():
    metadata_path = ROOT / "artifacts" / "models" / SOURCE_VERSION / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert Path(temporal.__file__).resolve().is_relative_to(ARCHIVE / "src")
    versions = {name: version(name) for name in metadata["input"]["versions"]}
    assert versions == metadata["input"]["versions"]
    source_hashes = metadata["input"]["code"]
    for name, expected in source_hashes.items():
        assert file_sha256(ARCHIVE / "src" / "hanoi_rentals" / name) == expected, name

    data, input_path, input_hash, source_fingerprint, _ = read_population()
    assert source_fingerprint == metadata["run_fingerprint"]
    rows, assignments = match_training_rows(data)
    features = metadata["feature_schema"]
    assert len(features) == 9
    frozen = EXTENDED / "validation_assignments.csv"
    frozen_hash = file_sha256(frozen)
    training_columns = list(dict.fromkeys([*IDS, "price_month_vnd", *features]))
    training_input_bytes = rows[training_columns].to_csv(index=False, lineterminator="\n").encode("utf-8")
    training_input_hash = sha256(training_input_bytes).hexdigest()
    ids_bytes = rows[IDS].to_csv(index=False, lineterminator="\n").encode("utf-8")
    ids_hash = sha256(ids_bytes).hexdigest()
    context = {"source_fingerprint": source_fingerprint, "config": CONFIG,
               "features": features, "source_artifact_version": SOURCE_VERSION,
               "training_policy": "exact report validation IDs across nine supported months",
               "dependencies": versions}
    fingerprint = sha256(training_input_bytes + json.dumps(context, sort_keys=True).encode()).hexdigest()
    candidate_version = fingerprint[:16]
    bundle = OUT / candidate_version
    print(f"Verified 9,880 training observation IDs and identities. Candidate version {candidate_version}.", flush=True)

    with threadpool_limits(limits=2):
        model = temporal.estimator("enriched")
        assert list(model.features) == features
        model.fit(rows[features], rows.price_month_vnd)
        behavior = behavior_probe(model)
        assert behavior["violations"] == 0, behavior
        fit_metrics, fitted_estimates = score_training_rows(model, rows, features)

        bundle.mkdir(exist_ok=True)
        artifact_path = bundle / "model.joblib"
        joblib.dump(model, artifact_path, compress=3)
        reloaded = joblib.load(artifact_path)
        np.testing.assert_array_equal(reloaded.predict(rows[features]), fitted_estimates)
    artifact_hash = file_sha256(artifact_path)
    (bundle / "training_ids.csv").write_bytes(ids_bytes)
    assert file_sha256(bundle / "training_ids.csv") == ids_hash
    manifest = {
        "candidate_version": candidate_version,
        "candidate_fingerprint": fingerprint,
        "source_artifact_version": SOURCE_VERSION,
        "source_artifact_fingerprint": source_fingerprint,
        "source_code_snapshot": (ARCHIVE / "src" / "hanoi_rentals").relative_to(ROOT).as_posix(),
        "source_code_modules_verified": len(source_hashes),
        "prepared_input": Path(input_path).relative_to(ROOT).as_posix(),
        "prepared_input_sha256": input_hash,
        "frozen_assignments": frozen.relative_to(ROOT).as_posix(),
        "frozen_assignments_sha256": frozen_hash,
        "generator_sha256": file_sha256(Path(__file__)),
        "rows_csv_sha256": training_input_hash,
        "rows_csv_columns": training_columns,
        "rows_csv_order": "Original prepared input order filtered by the exact frozen validation observation IDs",
        "training_ids_sha256": ids_hash,
        "model_sha256": artifact_hash,
        "training_n": len(rows),
        "property_groups": rows.split_group.nunique(),
        "cohort_folds": len(assignments[["period", "fold"]].drop_duplicates()),
        "cohort_months": {name: int(n) for name, n in rows.groupby("period").size().items()},
        "date_range": list(model.date_range_),
        "features": features,
        "estimator": CONFIG,
        "runtime_versions": versions,
        "behavior": behavior,
        "fit_metrics": fit_metrics,
        "fit_metrics_scope": "In-sample on the exact rows used to fit this single saved candidate",
        "roundtrip_predictions_exact": True,
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Candidate {candidate_version} saved with SHA-256 {artifact_hash}.", flush=True)
    print(f"Behavior probe: {behavior['checked_rows']} examples, {behavior['violations']} violations.", flush=True)
    print(json.dumps(fit_metrics, indent=2), flush=True)


if __name__ == "__main__":
    main()
