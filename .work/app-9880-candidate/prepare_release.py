"""Prepare the isolated candidate's serving data from the frozen benchmark."""

import argparse
from datetime import datetime
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from run import (ARCHIVE, EXTENDED, IDS, OUT, ROOT, SOURCE_VERSION, file_sha256,
                 match_training_rows, read_population, temporal)
from run_model_followup import frozen_predictions
from hanoi_rentals.features.property_inputs import property_options
from hanoi_rentals.features.title_attributes import plain
from hanoi_rentals.operations.registry import area_distribution


KIND = "retrospective_same_month_cross_validation"


def json_file(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def attach_project_wards(options, rows):
    displayed = {(ward["district"], plain(ward["label"])): ward["value"] for ward in options["wards"]}
    known = rows.loc[rows.category.eq("can_ho_chung_cu") & rows.project_id.notna()
                     & rows.project_id.ne("Unknown") & rows.ward_key.notna() & rows.ward_key.ne("Unknown")]
    locations = {}
    for row in known.itertuples():
        key = (row.district_analysis, row.ward_key.rsplit(":", 1)[-1])
        if ward := displayed.get(key):
            locations.setdefault(row.project_id, set()).add(ward)
    for project in options["projects"]:
        project["ward_keys"] = sorted(locations.get(project["value"], ()))


def main(candidate_version):
    bundle = OUT / candidate_version
    manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
    assert candidate_version == manifest["candidate_version"]
    assert file_sha256(bundle / "model.joblib") == manifest["model_sha256"]
    assert file_sha256(bundle / "training_ids.csv") == manifest["training_ids_sha256"]
    source_bundle = ROOT / "artifacts" / "models" / SOURCE_VERSION
    source_meta = json.loads((source_bundle / "metadata.json").read_text(encoding="utf-8"))
    assert source_meta["input"]["versions"] == manifest["runtime_versions"]
    model = joblib.load(bundle / "model.joblib")
    assert list(model.features) == manifest["features"]

    data, source, digest, fingerprint, _ = read_population()
    assert digest == manifest["prepared_input_sha256"] and fingerprint == manifest["source_artifact_fingerprint"]
    rows, assignments = match_training_rows(data)
    pd.testing.assert_frame_equal(rows[IDS].reset_index(drop=True), pd.read_csv(bundle / "training_ids.csv"))
    predictions, provenance = frozen_predictions(assignments, ["hgb9"])
    score_rows = assignments.set_index(["period", "fold", "observation_id"]).sort_index()
    score_rows["prediction_vnd"] = predictions["hgb9"]
    score = temporal.metrics(score_rows.price_month_vnd, score_rows.prediction_vnd)
    assert len(score_rows) == 9880 and np.isclose(score["mae_vnd"], 1_585_982.464981, rtol=0, atol=1e-4)
    category_scores = {
        label: temporal.metrics(frame.price_month_vnd, frame.prediction_vnd)
        for label, frame in score_rows.groupby("category", sort=True)
    }

    population_path = ARCHIVE / "reconstructed_training_population.csv.gz"
    columns = ["observation_id", "source", "posted_date", "ward", "ward_key", "project_id",
               "category", "district_analysis", "source_project_name", "toilets_analysis"]
    population = pd.read_csv(population_path, usecols=columns).set_index("observation_id")
    assert population.index.is_unique
    training_population = population.loc[rows.observation_id].reset_index()
    pd.testing.assert_series_equal(training_population["observation_id"], rows.observation_id.reset_index(drop=True))
    for field in ("category", "district_analysis", "ward_key", "project_id"):
        pd.testing.assert_series_equal(training_population[field], rows[field].reset_index(drop=True))
    options = property_options(training_population)
    attach_project_wards(options, training_population)

    support_columns = ["category", "district_analysis", "area_analysis_m2", "bedrooms_analysis", "price_month_vnd"]
    support = json.loads(rows[support_columns].to_json(orient="records"))
    assert len(support) == 9880
    market_source = source_bundle / "market.json"
    market_data = market_source.read_bytes()
    (bundle / "market.json").write_bytes(market_data)
    assert file_sha256(bundle / "market.json") == file_sha256(market_source)
    json_file(bundle / "support.json", support)

    benchmark = {
        "evaluation_kind": KIND,
        "model_version": candidate_version,
        "evaluation_scope": "Retrospective within-month cross-validation of the nine-input HGB configuration with preprocessing fitted within each fold",
        "validation_n": len(score_rows),
        "folds": len(assignments[["period", "fold"]].drop_duplicates()),
        "months": sorted(assignments.period.unique()),
        "baseline_source": provenance["hgb9"],
        "validation_assignments": {"path": (EXTENDED / "validation_assignments.csv").relative_to(ROOT).as_posix(),
                                   "sha256": manifest["frozen_assignments_sha256"]},
        "prepared_inputs": {"path": Path(source).relative_to(ROOT).as_posix(), "sha256": digest},
        "identity_check": "Matched period, fold, observation ID and all available row identities and observed rents against frozen assignments. All IDs match this final fit's development cohort.",
        "overall": score,
        "per_category": category_scores,
        "published_market": {"source_version": SOURCE_VERSION, "sha256": file_sha256(market_source)},
    }
    wape = 100 * (
        score_rows.price_month_vnd.sub(score_rows.prediction_vnd).abs().sum()
        / score_rows.price_month_vnd.sum()
    )
    json_file(bundle / "report_benchmark.json", {
        "model_version": candidate_version,
        "model_sha256": manifest["model_sha256"],
        "evaluation": {
            "evaluation_kind": KIND,
            "input_count": len(model.features),
            "n": benchmark["validation_n"],
            "folds": benchmark["folds"],
            "months": len(benchmark["months"]),
            "mae_vnd": score["mae_vnd"],
            "wape_pct": wape,
        },
        "provenance": benchmark,
    })
    posted = training_population.posted_date.dropna()
    updated = dict(source_meta)
    updated.update({
        "version": candidate_version,
        "run_fingerprint": manifest["candidate_fingerprint"],
        "preview_only": False,
        "model_sha256": manifest["model_sha256"],
        "supported_districts": sorted(model.districts_),
        "feature_schema": manifest["features"],
        "category_feature_schema": {category: model.features_for_category(category) for category in temporal.CATEGORIES},
        "evaluated_at": datetime.now(temporal.ZONE).isoformat(),
        "date_range": manifest["date_range"],
        "property_options": options,
        "benchmark": score,
        "category_metrics": category_scores,
        "evaluation_kind": KIND,
        "development_n": len(rows),
        "internal_test_n": len(score_rows),
        "independent_test_n": None,
        "behavior": manifest["behavior"],
        "dataset": {
            "rows": len(rows), "eligible_rows": len(rows),
            "posting_start": str(posted.min()), "posting_end": str(posted.max()),
            "source_counts": training_population.source.value_counts().to_dict(),
            "area_distribution": area_distribution(rows),
        },
        "training_category_medians": rows.groupby("category").price_month_vnd.median().to_dict(),
        "fit_metrics": manifest["fit_metrics"],
        "fit_metrics_scope": manifest["fit_metrics_scope"],
        "report_benchmark_sha256": file_sha256(bundle / "report_benchmark.json"),
        "market_sha256": file_sha256(bundle / "market.json"),
        "training_ids_sha256": manifest["training_ids_sha256"],
    })
    json_file(bundle / "metadata.json", updated)
    assert not (bundle / "project_wards.json").exists(), "Candidate ward keys belong in property options."
    print(f"Prepared {candidate_version}: OOF MAE {score['mae_vnd']:.6f}, n={len(score_rows)}, {benchmark['folds']} folds.")
    print(f"Candidate support {len(support)} rows, {len(options['wards'])} ward choices, {len(options['projects'])} project choices.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_version")
    main(parser.parse_args().candidate_version)
