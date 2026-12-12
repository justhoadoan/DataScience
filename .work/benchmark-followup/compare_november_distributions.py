"""Compare November ECDFs after the cutoff with property groups held apart."""

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp, wasserstein_distance

from analyze_existing import CATEGORIES, FIGURES, TABLES, plot_distributions
from run_model_followup import OUT, read_population
from run_october_cutoff import IDENTITY, MODELS, NOVEMBER_START, OCTOBER_START
from test_distribution_fit import DRAWS, SEED, fit_distances


WINDOWS = ("through_october", "october_only")
PRICE = "price_month_vnd"


def read_matched_predictions():
    data, *_ = read_population()
    expected = data.loc[data.valuation_date.ge(NOVEMBER_START), IDENTITY].sort_values("observation_id")
    expected = expected.reset_index(drop=True)
    assert len(expected) == 8579 and expected.split_group.nunique() == 5318
    cutoff = pd.read_csv(OUT / "october_cutoff_predictions.csv.gz", float_precision="round_trip")
    cutoff = cutoff.loc[cutoff.policy.eq("group_disjoint")]
    assert set(zip(cutoff.window, cutoff.model)) == {(window, model) for window in WINDOWS for model in MODELS}
    counts = pd.read_csv(TABLES / "cutoff-thang-10-mau.csv").set_index(["window", "policy"])
    frames = {}
    for window in WINDOWS:
        prior = data.loc[data.valuation_date.lt(NOVEMBER_START)]
        if window == "october_only":
            prior = prior.loc[prior.valuation_date.ge(OCTOBER_START)]
        train = prior.loc[~prior.split_group.isin(expected.split_group)]
        assert len(train) == counts.loc[(window, "group_disjoint"), "train_n"]
        assert set(train.split_group).isdisjoint(expected.split_group)
        assert train.valuation_date.max() < expected.valuation_date.min()
        matched = expected.copy()
        for model in MODELS:
            rows = cutoff.loc[cutoff.window.eq(window) & cutoff.model.eq(model)]
            rows = rows.sort_values("observation_id").reset_index(drop=True)
            pd.testing.assert_frame_equal(rows[IDENTITY], expected)
            assert np.isfinite(rows.prediction_vnd).all() and rows.prediction_vnd.gt(0).all()
            matched[model] = rows.prediction_vnd
        frames[window] = matched
    return frames


def distribution_scores(frames):
    metrics = []
    for window, frame in frames.items():
        for category, rows in frame.groupby("category"):
            actual = rows[PRICE].to_numpy()
            for model in MODELS:
                estimates = rows[model].to_numpy()
                gap = ks_2samp(actual, estimates, method="asymp")
                record = {
                    "train_window": window, "model": model, "category": category,
                    "n": len(rows), "groups": rows.split_group.nunique(),
                    "max_ecdf_gap_pp": 100 * gap.statistic, "max_gap_threshold_vnd": gap.statistic_location,
                    "max_gap_sign_gt_minus_prediction": gap.statistic_sign,
                    "log_wasserstein": wasserstein_distance(np.log(actual), np.log(estimates)),
                }
                for quantile in (5, 50, 95):
                    record[f"actual_p{quantile:02}_vnd"] = np.quantile(actual, quantile / 100)
                    record[f"predicted_p{quantile:02}_vnd"] = np.quantile(estimates, quantile / 100)
                metrics.append(record)
    return pd.DataFrame(metrics)


def cross_type_tests(frame):
    rng = np.random.default_rng(SEED)
    assert frame.groupby("split_group").category.nunique().eq(1).all()
    apartment, room = [fit_distances(frame.loc[frame.category.eq(category)], MODELS, rng)[0]
                       for category in CATEGORIES]
    results = []
    for model in MODELS:
        effect = apartment[model]["w1"] - room[model]["w1"]
        draws = apartment[model]["draws_w1"] - room[model]["draws_w1"]
        tail_count = np.count_nonzero(draws - effect <= effect)
        lo, hi = np.quantile(draws, (0.025, 0.975))
        results.append({
            "train_window": "through_october", "model": model, "contrast": "apt_minus_room_log_wasserstein",
            "effect": effect, "ci95_low": lo, "ci95_high": hi,
            "p_apt_closer": (tail_count + 1) / (DRAWS + 1), "tail_count": tail_count,
            "draws": DRAWS, "seed": SEED,
        })
    return pd.DataFrame(results)


if __name__ == "__main__":
    frames = read_matched_predictions()
    primary = frames["through_october"]
    series = {}
    for category in CATEGORIES:
        rows = primary.loc[primary.category.eq(category)]
        series[category] = [
            ("Giá thật", rows[PRICE].to_numpy(), "#334155", "-"),
            ("HGB 6", rows["hgb6"].to_numpy(), "#087e8b", "--"),
            ("HGB 9", rows["hgb9"].to_numpy(), "#bc4b20", "-.")
        ]
    plot_distributions(FIGURES / "phan-bo-thang-11-cutoff.png", "Giá thật và dự đoán tháng 11/2026", series)
    metrics = distribution_scores(frames)
    metrics.to_csv(TABLES / "phan-bo-thang-11-cutoff.csv", index=False)
    print(metrics.to_string(index=False), flush=True)
    inference = cross_type_tests(primary)
    inference.to_csv(TABLES / "phan-bo-thang-11-cutoff-kiem-dinh.csv", index=False)
    print(inference.to_string(index=False), flush=True)
