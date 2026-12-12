"""Investigate the February exception in the frozen same-month benchmark."""

import numpy as np
import pandas as pd
from scipy.stats import binomtest

from run_model_followup import (
    EXTENDED,
    FULL,
    KEYS,
    OUT,
    archive_values,
    frozen_predictions,
    make_model,
    read_fold_archive,
    read_population,
)


PERIOD = "2026-02"
BASELINE = "median_district_category"
DRAWS = 100_000
SEED = 8172
VND = 1_000_000


def verify_baselines(assignments):
    stats = pd.read_csv(FULL / "01-statistics/predictions.csv.gz", float_precision="round_trip")
    original = pd.read_csv(EXTENDED / "01-original-baselines/predictions.csv.gz", float_precision="round_trip")
    values = {}
    for source, variant in ((stats, BASELINE), (stats, "median_category"), (original, "median_global")):
        matched = source.loc[source.period.eq(PERIOD) & source.variant.eq(variant)].copy()
        matched = matched.set_index(KEYS).sort_index()
        metadata = ["category", "split_group", "price_month_vnd", "valuation_date"]
        pd.testing.assert_frame_equal(matched[metadata], assignments[metadata])
        values[variant] = matched.prediction_vnd
    np.testing.assert_array_equal(values[BASELINE], values["median_category"])
    return values


def leaf_sensitivity(splits, archived):
    rows = []
    new_predictions = []
    for leaf in (20, 10, 5):
        for fold, train, valid in splits:
            assert set(train.split_group).isdisjoint(valid.split_group)
            assert len(train) == 26 and len(valid) == 13
            for name in ("hgb6", "hgb9"):
                model = make_model(name, "elapsed", "log")
                model.set_params(params=model.params | {"min_samples_leaf": leaf})
                model.fit(train, train.price_month_vnd)
                values = model.predict(valid)
                predictor = model.pipeline_.named_steps["regressor"].estimator_
                trees_with_splits = sum(len(trees[0].nodes) > 1 for trees in predictor._predictors)
                if leaf == 20:
                    np.testing.assert_allclose(values, archive_values(archived[name], valid, PERIOD, fold), rtol=0, atol=1e-4)
                    np.testing.assert_allclose(values, np.exp(np.log(train.price_month_vnd).mean()), rtol=0, atol=1e-4)
                    assert 2 * leaf > len(train) and trees_with_splits == 0
                rows.append({"model": name, "min_samples_leaf": leaf, "fold": fold,
                             "trees_with_splits": trees_with_splits, "unique_predictions": len(np.unique(values)),
                             "mae_vnd": abs(values - valid.price_month_vnd).mean()})
                if leaf != 20:
                    new_predictions.append(valid[["observation_id", "split_group", "category", "price_month_vnd"]].assign(
                        fold=fold, model=name, min_samples_leaf=leaf, prediction_vnd=values
                    ))
    results = pd.DataFrame(rows)
    results.to_csv(OUT / "feb_leaf_checks.csv", index=False)
    pd.concat(new_predictions).to_csv(OUT / "feb_leaf_predictions.csv.gz", index=False)
    print(results.groupby(["model", "min_samples_leaf"])[["mae_vnd", "trees_with_splits", "unique_predictions"]].mean())


def paired_tests(rows, baseline):
    delta_column = f"delta_{baseline}_vnd"
    delta = rows[delta_column].to_numpy() / VND
    observed = delta.mean()
    rng = np.random.default_rng(SEED)
    # Resample held-out groups inside each fold, holding their fitted predictors fixed.
    assert rows.split_group.is_unique
    sums = np.zeros(DRAWS)
    for _, frame in rows.groupby("fold"):
        differences = frame[delta_column].to_numpy() / VND
        sizes = (DRAWS, len(frame))
        sums += differences[rng.integers(len(frame), size=sizes)].sum(axis=1)
    draws = sums / len(rows)
    bootstrap_p = (1 + np.count_nonzero(draws - observed >= observed)) / (DRAWS + 1)
    low, high = np.quantile(draws, (0.025, 0.975))
    # Sensitivity check under the stronger within-pair exchangeability null.
    sign = 2 * rng.integers(0, 2, size=(DRAWS, len(rows))) - 1
    signflip_p = (1 + np.count_nonzero((sign * delta).mean(axis=1) >= observed - 1e-12)) / (DRAWS + 1)
    median_wins, hgb_wins = np.count_nonzero(delta > 1e-12), np.count_nonzero(delta < -1e-12)
    sign_p = binomtest(median_wins, median_wins + hgb_wins, alternative="greater").pvalue
    result = pd.DataFrame([{"baseline": baseline, "n": len(rows), "mean_delta_million": observed,
                            "ci95_low_million": low, "ci95_high_million": high,
                            "bootstrap_p": bootstrap_p, "bootstrap_p_bonferroni9": min(9 * bootstrap_p, 1),
                            "signflip_p": signflip_p, "median_wins": median_wins, "hgb_wins": hgb_wins,
                            "sign_p": sign_p, "draws": DRAWS, "seed": SEED}])
    return result


def main():
    population, *_ = read_population()
    folds, assignments, _ = read_fold_archive(population)
    archive, _ = frozen_predictions(assignments, ("hgb6", "hgb9"))
    subset = assignments.loc[assignments.period.eq(PERIOD)].set_index(KEYS).sort_index()
    values = verify_baselines(subset)
    values.update({name: archive[name].reindex(subset.index) for name in ("hgb6", "hgb9")})
    np.testing.assert_array_equal(values["hgb6"], values["hgb9"])
    subset = subset.assign(**values).reset_index()
    for variant in values:
        subset[f"abs_error_{variant}"] = abs(subset["price_month_vnd"] - subset[variant])
    for variant in (BASELINE, "median_global"):
        subset[f"delta_{variant}_vnd"] = subset["abs_error_hgb9"] - subset[f"abs_error_{variant}"]
    subset.to_csv(OUT / "feb_paired_rows.csv", index=False)
    tests = pd.concat([paired_tests(subset, variant) for variant in (BASELINE, "median_global")], ignore_index=True)
    tests.to_csv(OUT / "feb_paired_tests.csv", index=False)
    print(tests.to_string(index=False))
    summaries = EXTENDED / "comparison.csv"
    comparison = pd.read_csv(summaries)
    monthly = comparison.loc[comparison.grain.eq("month") & comparison.status.eq("both_types")]
    wide = monthly.pivot(index="period", columns="variant", values="mae_vnd")
    wins = int(wide.enriched.lt(wide[BASELINE]).sum())
    assert wins == 8 and len(wide) == 9
    print("Monthly HGB wins and sign-test p (assuming independent months):", wins, len(wide),
          binomtest(wins, len(wide), alternative="greater").pvalue)
    values_by = [f"abs_error_{BASELINE}", "abs_error_hgb9", f"delta_{BASELINE}_vnd"]
    print(subset.groupby("fold")[values_by].mean())
    print(subset.groupby("category")[values_by].mean())
    leaf_sensitivity(folds[PERIOD], archive)


if __name__ == "__main__":
    main()
