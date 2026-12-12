"""Compare WAPE and the value of recorded area on the original same-month folds."""

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from run_model_followup import (
    KEYS,
    OUT,
    archive_values,
    frozen_predictions,
    make_model,
    read_fold_archive,
    read_population,
    threadpool_limits,
)


AREA = "area_analysis_m2"
PRICE = "price_month_vnd"
APARTMENT = "can_ho_chung_cu"
ROOM = "nha_tro"
DRAWS = 100_000
SEED = 42
BATCH_SIZE = 256


def area_removed_predictions(train, valid):
    """Remove variation in floor area while holding its missingness flag fixed."""
    training_median = train[AREA].median()
    assert np.isfinite(training_median) and training_median > 0
    reduced_train = train.assign(**{AREA: train[AREA].where(train[AREA].isna(), training_median)})
    reduced_valid = valid.assign(**{AREA: valid[AREA].where(valid[AREA].isna(), training_median)})
    model = make_model("hgb9", "elapsed", "log")
    model.fit(reduced_train, train[PRICE])
    numeric = model.pipeline_.named_steps["preprocess"].named_transformers_["numeric"]
    imputer = numeric.named_steps["impute_and_indicate"]
    numeric_columns = [c for c in model.features if c in (AREA, "bedrooms_analysis")]
    area_index = numeric_columns.index(AREA)
    for reduced, original in ((reduced_train, train), (reduced_valid, valid)):
        transformed = numeric.transform(reduced[numeric_columns])
        assert (transformed[:, area_index] == training_median).all()
        np.testing.assert_array_equal(
            transformed[:, len(numeric_columns) + area_index], original[AREA].isna()
        )
    assert imputer.medians_[area_index] == training_median
    return model.predict(reduced_valid)


def build_predictions():
    data, *_ = read_population()
    folds, assignments, _ = read_fold_archive(data)
    frozen, _ = frozen_predictions(assignments, ("hgb9",))
    rows = []
    with threadpool_limits(limits=2):
        for period, splits in folds.items():
            for fold, train, valid in splits:
                assert set(train.split_group).isdisjoint(valid.split_group)
                rows.append(valid[["observation_id", "split_group", "category", PRICE, AREA]].assign(
                    period=period,
                    fold=fold,
                    prediction_full=archive_values(frozen["hgb9"], valid, period, fold),
                    prediction_no_area=area_removed_predictions(train, valid),
                ))
            print(f"Area ablation fitted and confirmed: {period}", flush=True)
    rows = pd.concat(rows, ignore_index=True).sort_values(KEYS).reset_index(drop=True)
    columns = [*KEYS, "split_group", "category", PRICE]
    pd.testing.assert_frame_equal(rows[columns], assignments[columns])
    assert rows.groupby("split_group").category.nunique().eq(1).all()
    assert np.isfinite(rows[["prediction_full", "prediction_no_area", PRICE]]).all().all()
    observed = rows[AREA].dropna()
    assert np.isfinite(observed).all() and observed.gt(0).all()
    assert rows.loc[rows[AREA].notna()].category.value_counts().to_dict() == {APARTMENT: 4030, ROOM: 2507}
    rows.to_csv(OUT / "area_ablation_predictions.csv.gz", index=False)
    return rows


def group_totals(rows):
    errors = rows.assign(
        error_full=(rows["prediction_full"] - rows[PRICE]).abs(),
        error_no_area=(rows["prediction_no_area"] - rows[PRICE]).abs(),
    )
    return errors.groupby("split_group")[[PRICE, "error_full", "error_no_area"]].sum().to_numpy()


def wapes(totals):
    return 100 * totals[..., 1:] / totals[..., :1]


def group_bootstrap(totals, rng):
    scores = np.empty((DRAWS, 2))
    for first in range(0, DRAWS, BATCH_SIZE):
        last = min(DRAWS, first + BATCH_SIZE)
        sampled = rng.integers(len(totals), size=(last - first, len(totals)))
        scores[first:last] = wapes(totals[sampled].sum(axis=1))
    return scores


def test_contrasts(rows, label):
    rng = np.random.default_rng(SEED)
    metrics = {}
    for category in (APARTMENT, ROOM):
        subgroup = rows.loc[rows.category.eq(category)]
        observed = subgroup.dropna(subset=[AREA])
        totals = group_totals(subgroup)
        scores = wapes(totals.sum(axis=0))
        metrics[category] = (scores, group_bootstrap(totals, rng))
        print(f"{label} | {category} | n={len(subgroup)} groups={len(totals)} "
              f"rho={spearmanr(observed[AREA], observed[PRICE]).statistic:.10f} "
              f"full={scores[0]:.10f} no_area={scores[1]:.10f} gain={scores[1] - scores[0]:.10f}")

    apt, apt_draws = metrics[APARTMENT]
    room, room_draws = metrics[ROOM]
    full_gap, removed_gap = apt - room
    full_gap_draws, removed_gap_draws = (apt_draws - room_draws).T
    tests = (
        ("full_wape_apt_minus_room", full_gap, full_gap_draws, "less"),
        ("removal_penalty_apt_minus_room", removed_gap - full_gap,
         removed_gap_draws - full_gap_draws, "greater"),
    )
    results = []
    for name, effect, draws, alternative in tests:
        # Center draws at the boundary of each composite null hypothesis.
        null_draws = draws - effect
        tail = null_draws <= effect if alternative == "less" else null_draws >= effect
        tail_count = np.count_nonzero(tail)
        low, high = np.quantile(draws, [0.025, 0.975])
        results.append({
            "population": label,
            "contrast": name,
            "alternative": alternative,
            "effect_pp": effect,
            "ci95_low_pp": low,
            "ci95_high_pp": high,
            "p_one_sided": (tail_count + 1) / (DRAWS + 1),
            "tail_count": tail_count,
            "draws": DRAWS,
            "seed": SEED,
        })
    return results


if __name__ == "__main__":
    predictions = build_predictions()
    tests = test_contrasts(predictions.loc[predictions[AREA].notna()], "recorded_area")
    tests.extend(test_contrasts(predictions, "all_heldout"))
    results = pd.DataFrame(tests)
    results.to_csv(OUT / "area_wape_tests.csv", index=False)
    print(results.to_string(index=False), flush=True)
