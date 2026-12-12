"""Evaluate four refinements of the split estimator on the original folds."""

from copy import copy
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
import pandas as pd
from sklearn.base import clone


OUTPUT = Path(__file__).resolve().parent
PREVIOUS = OUTPUT.parent / "temporal-original-comparison"
sys.path.insert(0, str(PREVIOUS))
import compare as original


APARTMENT = "can_ho_chung_cu"
ROOM = "nha_tro"
SPLIT = "recovered_split"
POOLED = "recovered"
CURRENT = "enriched"
PROJECT = "split_apartment_project"
NO_ROOM_BEDROOMS = "split_room_no_bedrooms"
LEAF = "split_min_leaf_40"
BLEND = "split_blend_75_25"
CANDIDATES = (PROJECT, NO_ROOM_BEDROOMS, LEAF, BLEND)
REFERENCES = (SPLIT, POOLED, CURRENT)
PREDICTION_KEY = original.PREDICTION_KEY
SPLIT_WEIGHT = 0.75
MIN_LEAF = 40


def blend_predictions(split, pooled):
    return SPLIT_WEIGHT * split + (1 - SPLIT_WEIGHT) * pooled


class BlendPredictor:
    """The same combination used during validation, for the behavior probe."""

    def __init__(self, split, pooled):
        self.split = split
        self.pooled = pooled
        self.features = split.features
        self.districts_ = split.districts_
        self.date_range_ = split.date_range_

    def predict(self, frame):
        return blend_predictions(self.split.predict(frame), self.pooled.predict(frame))


def replace_child(split, category, features, frame):
    result = copy(split)
    result.features = tuple(dict.fromkeys((*split.features, *features)))
    result.category_models_ = split.category_models_.copy()
    child = clone(split.category_models_[category]).set_params(features=features)
    selected = frame.loc[frame.category.eq(category)]
    result.category_models_[category] = child.fit(selected, selected.price_month_vnd)
    return result


def fit_split_family(train):
    frame = original.variant_frame(train, POOLED)
    target = train.price_month_vnd
    split = original.make_model(SPLIT).fit(frame, target)
    project_features = (*split.category_models_[APARTMENT].features, "project_id")
    room_features = tuple(
        name for name in split.category_models_[ROOM].features if name != "bedrooms_analysis"
    )
    leaf = original.make_model(SPLIT)
    leaf.set_params(params=dict(leaf.params, min_samples_leaf=MIN_LEAF))
    return {
        SPLIT: split,
        PROJECT: replace_child(split, APARTMENT, project_features, frame),
        NO_ROOM_BEDROOMS: replace_child(split, ROOM, room_features, frame),
        LEAF: leaf.fit(frame, target),
    }


def validate_reference(rows, valid):
    assert len(rows) == len(valid)
    assert rows.observation_id.tolist() == valid.observation_id.tolist()
    for field in ("category", "split_group", "valuation_date", "price_month_vnd"):
        np.testing.assert_array_equal(rows[field].to_numpy(), valid[field].to_numpy())


def evaluate(data, reference_predictions):
    new_predictions, reference_differences = [], []
    for fold, (train, valid, _) in enumerate(original.chronological_folds(data)):
        assert train.valuation_date.max() < valid.valuation_date.min()
        assert set(train.split_group).isdisjoint(valid.split_group)
        identity = [*original.IDENTITY, "category", "project_id", "price_month_vnd"]
        reference_fold = reference_predictions.loc[reference_predictions.fold.eq(fold)]
        models = fit_split_family(train)
        frame = original.variant_frame(valid, POOLED)
        references = {}
        for name in REFERENCES:
            rows = reference_fold.loc[reference_fold.variant.eq(name)]
            validate_reference(rows, valid)
            references[name] = rows.prediction_vnd.to_numpy()
        split = models[SPLIT].predict(frame)
        difference = float(np.max(np.abs(split - references[SPLIT])))
        assert difference < 1e-4, (fold, difference)
        reference_differences.append(difference)
        predictions = {name: models[name].predict(frame) for name in (PROJECT, NO_ROOM_BEDROOMS, LEAF)}
        predictions[BLEND] = blend_predictions(split, references[POOLED])
        np.testing.assert_allclose(
            predictions[PROJECT][valid.category.eq(ROOM)], split[valid.category.eq(ROOM)], rtol=0, atol=1e-4
        )
        np.testing.assert_allclose(
            predictions[NO_ROOM_BEDROOMS][valid.category.eq(APARTMENT)],
            split[valid.category.eq(APARTMENT)], rtol=0, atol=1e-4,
        )
        for name, values in predictions.items():
            rows = valid[identity].copy()
            rows["fold"] = fold
            rows["variant"] = name
            rows["prediction_vnd"] = values
            rows["absolute_error_vnd"] = (rows.price_month_vnd - rows.prediction_vnd).abs()
            new_predictions.append(rows)
        print(f"Fold {fold + 1}: {len(valid):,} shared validation cases complete", flush=True)
    assert len(reference_differences) == 8
    return pd.concat(new_predictions, ignore_index=True), max(reference_differences)


def summarize(predictions, behavior):
    def ordered(name):
        frame = predictions.loc[predictions.variant.eq(name)].set_index(PREDICTION_KEY).sort_index()
        assert frame.index.is_unique and len(frame) == 9742
        return frame

    baseline = ordered(SPLIT)
    current = ordered(CURRENT)
    month = baseline.valuation_date.str[:7]
    assert month.eq("2026-11").sum() == 5318
    known_project = (
        baseline.category.eq(APARTMENT) & baseline.project_id.notna() & baseline.project_id.ne("Unknown")
    )
    category_baseline = baseline.groupby("category").absolute_error_vnd.mean()
    baseline_folds = baseline.groupby(level="fold").absolute_error_vnd.mean()
    summary = []
    for name in (*REFERENCES, *CANDIDATES):
        rows = ordered(name)
        pd.testing.assert_index_equal(rows.index, baseline.index)
        for field in ("category", "price_month_vnd", "split_group", "valuation_date"):
            pd.testing.assert_series_equal(rows[field], baseline[field])
        error = rows.absolute_error_vnd
        categories = rows.groupby("category").absolute_error_vnd.mean()
        category_delta = 100 * (categories / category_baseline - 1)
        delta = float(100 * (error.mean() / baseline.absolute_error_vnd.mean() - 1))
        november = float(error.loc[month.eq("2026-11")].mean())
        baseline_november = baseline.loc[month.eq("2026-11"), "absolute_error_vnd"].mean()
        summary.append({
            "variant": name,
            "validation_n": len(rows),
            "mae_vnd": float(error.mean()),
            "delta_vs_split_pct": delta,
            "delta_vs_enriched_pct": float(100 * (error.mean() / current.absolute_error_vnd.mean() - 1)),
            "apartment_mae_vnd": float(categories[APARTMENT]),
            "apartment_delta_vs_split_pct": float(category_delta[APARTMENT]),
            "room_mae_vnd": float(categories[ROOM]),
            "room_delta_vs_split_pct": float(category_delta[ROOM]),
            "october_mae_vnd": float(error.loc[month.eq("2026-10")].mean()),
            "november_mae_vnd": november,
            "november_delta_vs_split_pct": float(100 * (november / baseline_november - 1)),
            "known_project_apartment_n": int(known_project.sum()),
            "known_project_apartment_mae_vnd": float(error.loc[known_project].mean()),
            "p90_absolute_error_vnd": float(error.quantile(0.90)),
            "folds_better_than_split": int(error.groupby(level="fold").mean().lt(baseline_folds).sum()),
            "shape_violations": behavior[name],
            "passes_trial_rule": bool(
                name in CANDIDATES and delta <= -1 and (category_delta <= 5).all() and behavior[name] == 0
            ),
        })
    return summary


def main():
    start = perf_counter()
    previous_results = original.read_json(PREVIOUS / "comparison.json")
    metadata = original.read_json(
        original.ARCHIVE / "artifacts/models" / original.ARTIFACT / "metadata.json"
    )
    assert previous_results["source_fingerprint"] == metadata["run_fingerprint"]
    database = original.ARCHIVE / "data/processed/observations.sqlite3"
    database_digest = sha256(database.read_bytes()).hexdigest()
    assert database_digest == previous_results["sqlite_sha256"]
    data, audit = original.dated_population(original.ARCHIVE)
    data = original.enrich(data)
    assert audit == previous_results["training_population"] and len(data) == 13354
    fingerprint_input = data.sort_values("observation_id").to_csv(index=False, lineterminator="\n").encode()
    source = original.ARCHIVE / "src/hanoi_rentals"
    code = {name: sha256((source / name).read_bytes()).hexdigest() for name in metadata["input"]["code"]}
    assert code == metadata["input"]["code"]
    suffix = json.dumps({"code": code, "variant": "enriched"}, sort_keys=True).encode()
    assert sha256(fingerprint_input + suffix).hexdigest() == metadata["run_fingerprint"]
    print("Reconstructed the original population and fingerprint", flush=True)
    prior = pd.read_csv(PREVIOUS / "predictions.csv.gz", float_precision="round_trip")
    references = prior.loc[prior.variant.isin(REFERENCES)]
    candidate_predictions, reference_diff = evaluate(data, references)
    predictions = pd.concat([references, candidate_predictions], ignore_index=True)
    full_models = fit_split_family(data)
    frame = original.variant_frame(data, POOLED)
    pooled = original.make_model(POOLED).fit(frame, data.price_month_vnd)
    full_models[BLEND] = BlendPredictor(full_models[SPLIT], pooled)
    behavior = {row["variant"]: row["shape_violations"] for row in previous_results["comparison"] if row["variant"] in REFERENCES}
    behavior.update({name: original.behavior_probe(model)["violations"] for name, model in full_models.items()})
    result = summarize(predictions, behavior)
    by_fold = (
        predictions.groupby(["fold", "variant"], as_index=False)
        .agg(validation_start=("valuation_date", "min"), validation_end=("valuation_date", "max"),
             validation_n=("observation_id", "size"), mae_vnd=("absolute_error_vnd", "mean"))
    )
    assert sha256(database.read_bytes()).hexdigest() == database_digest
    candidate_predictions.to_csv(OUTPUT / "candidate_predictions.csv.gz", index=False, compression="gzip")
    by_fold.to_csv(OUTPUT / "fold_metrics.csv", index=False)
    pd.DataFrame(result).to_csv(OUTPUT / "comparison.csv", index=False)
    report = dict(
        completed_at_hanoi=datetime.now(original.ZONE).isoformat(),
        evaluation_kind=previous_results["evaluation_kind"],
        source_fingerprint=metadata["run_fingerprint"],
        sqlite_sha256=database_digest,
        folds=8,
        max_split_baseline_prediction_difference_vnd=reference_diff,
        min_samples_leaf=MIN_LEAF,
        split_weight=SPLIT_WEIGHT,
        pooled_weight=1 - SPLIT_WEIGHT,
        seconds=round(perf_counter() - start, 2),
        comparison=result,
    )
    (OUTPUT / "comparison.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    main()
