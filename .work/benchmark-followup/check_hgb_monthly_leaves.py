"""Audit tree splits of the archived monthly HGB 9 model."""

import numpy as np
import pandas as pd

from run_model_followup import (
    EXTENDED,
    KEYS,
    OUT,
    archive_values,
    frozen_predictions,
    make_model,
    original_cv,
    read_fold_archive,
    read_population,
    threadpool_limits,
)


def check_folds(folds, reference):
    rows = []
    with threadpool_limits(limits=2):
        for period, month_folds in folds.items():
            for fold, train, valid in month_folds:
                assert set(train.split_group).isdisjoint(valid.split_group)
                model = make_model("hgb9", "elapsed", "log")
                model.fit(train, train.price_month_vnd)
                estimate = model.predict(valid)
                frozen = archive_values(reference, valid, period, fold)
                np.testing.assert_allclose(estimate, frozen, rtol=0, atol=1e-4)
                predictor = model.pipeline_.named_steps["regressor"].estimator_
                leaves = [np.count_nonzero(trees[0].nodes["is_leaf"]) for trees in predictor._predictors]
                leaf_size = predictor.min_samples_leaf
                assert max(leaves) <= max(1, len(train) // leaf_size)
                rows.append({
                    "period": period, "fold": fold, "train_n": len(train), "test_n": len(valid),
                    "minimum_samples_per_leaf": leaf_size, "iterations": len(leaves),
                    "trees_with_split": np.count_nonzero(np.array(leaves) > 1),
                    "max_leaves_in_any_tree": max(leaves), "unique_test_predictions": len(np.unique(estimate)),
                    "max_prediction_delta_vnd": np.max(np.abs(estimate - frozen)),
                })
            print(f"Matched frozen predictions and checked tree leaves for {period}", flush=True)
    return pd.DataFrame(rows)


if __name__ == "__main__":
    data, *_ = read_population()
    slide_folds, assignments, _ = read_fold_archive(data)
    frozen, _ = frozen_predictions(assignments, ["hgb9"])
    slide = check_folds(slide_folds, frozen["hgb9"])
    assert len(slide) == 35 and slide.test_n.sum() == 9880
    monthly = slide.groupby("period").agg(
        folds=("fold", "size"), test_n=("test_n", "sum"), min_train_n=("train_n", "min"),
        max_train_n=("train_n", "max"), min_trees_split=("trees_with_split", "min"),
        max_trees_split=("trees_with_split", "max"), max_leaves=("max_leaves_in_any_tree", "max"),
    )
    baseline = pd.read_csv(EXTENDED / "comparison.csv", usecols=["period", "variant", "mae_vnd"])
    baseline = baseline.loc[baseline.period.isin(monthly.index)]
    baseline = baseline.pivot(index="period", columns="variant", values="mae_vnd")
    monthly = monthly.join(baseline[["enriched", "median_district_category"]].rename(columns={
        "enriched": "hgb9_mae_vnd", "median_district_category": "median_district_type_mae_vnd"}))
    assert (monthly.hgb9_mae_vnd.lt(monthly.median_district_type_mae_vnd)).sum() == 8

    april = "2026-04"
    all_folds, _, _, _ = original_cv.build_folds(data)
    original = pd.read_csv(EXTENDED / "01-original-baselines" / "predictions.csv.gz", float_precision="round_trip")
    april_reference = original.loc[original.period.eq(april) & original.variant.eq("enriched")]
    check_april = check_folds({april: all_folds[april]}, april_reference.set_index(KEYS).prediction_vnd)
    assert len(check_april) == 3 and check_april.test_n.sum() == 18

    slide.assign(in_slide_benchmark=True).to_csv(OUT / "monthly_hgb_slide_leaf_checks.csv", index=False)
    check_april.assign(in_slide_benchmark=False).to_csv(OUT / "monthly_hgb_april_leaf_checks.csv", index=False)
    monthly.to_csv(OUT.parents[1] / "output" / "benchmark-followup" / "tables" / "hgb-kich-thuoc-fold-theo-thang.csv")
    print(monthly.to_string(), flush=True)
    print(check_april.to_string(index=False), flush=True)
