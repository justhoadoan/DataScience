"""Compare RF and HGB input configurations on the report's monthly folds."""

from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

import run_model_followup as benchmark


CONFIGURATIONS = (
    ("six_inputs", "hgb6", "elapsed"),
    ("without_date", "hgb5", "none"),
    ("add_project", "hgb_project", "elapsed"),
    ("add_ward", "hgb_ward", "elapsed"),
    ("nine_inputs", "hgb9", "elapsed"),
)
OUT = benchmark.OUT
TABLE = benchmark.WORK.parent / "output" / "benchmark-followup" / "tables" / "rf-hgb-dau-vao.csv"
PREDICTIONS = OUT / "rf_input_ablation_predictions.csv.gz"


def random_forest(hgb_variant, date_mode):
    model = benchmark.make_model(hgb_variant, date_mode, "log")
    return model.set_params(family="monotone_forest_single", params=benchmark.BENCH.RF_PARAMS.copy())


def summarize(predictions):
    results = []
    for configuration, hgb_variant, date_mode in CONFIGURATIONS:
        rows = predictions.loc[predictions.variant.eq(configuration)]
        rf = benchmark.score(rows.loc[rows.family.eq("RF")])
        hgb = benchmark.score(rows.loc[rows.family.eq("HGB")])
        results.append({
            "configuration": configuration,
            "input_count": len(random_forest(hgb_variant, date_mode).features),
            "validation_n": rf["validation_n"],
            "folds": len(rows[["period", "fold"]].drop_duplicates()),
            "months": rows.period.nunique(),
            "rf_mae_vnd": rf["mae_vnd"],
            "hgb_mae_vnd": hgb["mae_vnd"],
            "rf_minus_hgb_mae_vnd": rf["mae_vnd"] - hgb["mae_vnd"],
            "rf_wape_pct": rf["wape_pct"],
            "hgb_wape_pct": hgb["wape_pct"],
        })
    summary = pd.DataFrame(results)
    summary["rf_change_vs_six_inputs_mae_vnd"] = summary.rf_mae_vnd - summary.rf_mae_vnd.iloc[0]
    summary["hgb_change_vs_six_inputs_mae_vnd"] = summary.hgb_mae_vnd - summary.hgb_mae_vnd.iloc[0]
    return summary


def main():
    start = perf_counter()
    data, source, digest, fingerprint, dependencies = benchmark.read_population()
    folds, assignments, _ = benchmark.read_fold_archive(data)
    archived, provenance = benchmark.frozen_predictions(
        assignments, ("random_forest", *(variant for _, variant, _ in CONFIGURATIONS))
    )
    print(f"Verified {len(assignments):,} archived held-out observations on {len(folds)} months", flush=True)

    predictions = []
    controls = []
    with threadpool_limits(limits=2):
        for period, splits in folds.items():
            for fold, train, valid in splits:
                assert set(train.split_group).isdisjoint(valid.split_group), (period, fold)
                for configuration, hgb_variant, date_mode in CONFIGURATIONS:
                    model = random_forest(hgb_variant, date_mode).fit(train, train.price_month_vnd)
                    rf_values = model.predict_raw(valid)
                    hgb_values = benchmark.archive_values(archived[hgb_variant], valid, period, fold)
                    if configuration == "six_inputs":
                        reference = benchmark.archive_values(archived["random_forest"], valid, period, fold)
                        np.testing.assert_allclose(rf_values, reference, rtol=0, atol=benchmark.CONTROL_ATOL_VND)
                        controls.append({
                            "period": period,
                            "fold": fold,
                            "n": len(reference),
                            "max_abs_prediction_delta_vnd": float(np.abs(rf_values - reference).max()),
                        })
                    for family, values, origin in (
                        ("RF", rf_values, "refitted"),
                        ("HGB", hgb_values, "frozen_log"),
                    ):
                        rows = benchmark.prediction_rows(
                            valid, period, fold, configuration, date_mode, "log", values, origin
                        ).assign(family=family)
                        predictions.append(rows)
            print(f"{period}: completed {len(splits)} folds", flush=True)

    predictions = pd.concat(predictions, ignore_index=True)
    benchmark.assert_predictions(
        predictions, assignments, ["family", "variant"], len(assignments), 2 * len(CONFIGURATIONS)
    )
    summary = summarize(predictions)
    TABLE.parent.mkdir(parents=True, exist_ok=True)
    summary.to_csv(TABLE, index=False, float_format="%.9f")
    predictions.to_csv(PREDICTIONS, index=False)
    benchmark.write_manifest("rf_input_ablation_manifest.json", {
        **benchmark.base_manifest(data, source, digest, fingerprint, dependencies),
        "ablation_script_sha256": benchmark.digest_file(Path(__file__)),
        "protocol": "within-month retrospective CV, original nine months with both property types",
        "assignments_sha256": benchmark.digest_file(benchmark.EXTENDED / "validation_assignments.csv"),
        "folds_per_configuration": len(controls),
        "scored_observations_per_configuration": len(assignments),
        "train_validation_group_overlap_per_fold": 0,
        "archived_sources": provenance,
        "configurations": {
            name: list(random_forest(hgb_variant, mode).features) for name, hgb_variant, mode in CONFIGURATIONS
        },
        "rf_six_input_reference_check": {
            "absolute_tolerance_vnd": benchmark.CONTROL_ATOL_VND,
            "max_abs_prediction_delta_vnd": max(row["max_abs_prediction_delta_vnd"] for row in controls),
            "per_fold": controls,
        },
        "verified_outputs": {
            benchmark.relative(path): benchmark.digest_file(path) for path in (TABLE, PREDICTIONS)
        },
    })
    print(summary.to_string(index=False), flush=True)
    print(f"Completed in {perf_counter() - start:.1f} seconds", flush=True)


if __name__ == "__main__":
    main()
