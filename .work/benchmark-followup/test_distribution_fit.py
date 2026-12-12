"""Measure agreement between paired out-of-fold predictions and observed distributions."""

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import wasserstein_distance

from test_area_wape import APARTMENT, AREA, OUT, PRICE, ROOM


DRAWS = 20_000
SEED = 42
BATCH = 128


@dataclass
class EcdfDistance:
    group_index: np.ndarray
    sign: np.ndarray
    log_price_width: np.ndarray
    last_at_price: np.ndarray

    @classmethod
    def from_pairs(cls, actual, prediction, group_index):
        log_prices = np.log(np.concatenate([actual, prediction]))
        order = np.argsort(log_prices, kind="stable")
        widths = np.diff(log_prices[order])
        return cls(
            np.tile(group_index, 2)[order],
            np.repeat([1, -1], len(actual))[order].astype(np.int32),
            widths,
            widths > 0,
        )

    def score(self, group_weights, totals):
        events = group_weights[:, self.group_index] * self.sign
        # ECDF differences after all events tied at each price have been counted.
        differences = np.abs(events.cumsum(axis=1, dtype=np.int32)[:, :-1])
        w1_log = (differences * self.log_price_width).sum(axis=1) / totals
        ks_pp = 100 * differences[:, self.last_at_price].max(axis=1) / totals
        return w1_log, ks_pp


def fit_distances(rows, columns, rng):
    group_index, groups = pd.factorize(rows.split_group, sort=True)
    group_sizes = np.bincount(group_index)
    actual = rows[PRICE].to_numpy()
    metrics = {}
    for column in columns:
        prediction = rows[column].to_numpy()
        cdf = EcdfDistance.from_pairs(actual, prediction, group_index)
        log_w1, ks_pp = cdf.score(np.ones((1, len(groups)), dtype=np.int32), len(rows))
        np.testing.assert_allclose(log_w1[0], wasserstein_distance(np.log(actual), np.log(prediction)), atol=1e-13)
        metrics[column] = {
            "cdf": cdf,
            "w1": log_w1[0],
            "ks_pp": ks_pp[0],
            "draws_w1": np.empty(DRAWS),
        }
    # Each draw resamples groups in the same way for the two model versions.
    for first in range(0, DRAWS, BATCH):
        last = min(first + BATCH, DRAWS)
        sampled = rng.integers(len(groups), size=(last - first, len(groups)))
        offset = (len(groups) * np.arange(last - first))[:, None]
        weights = np.bincount((sampled + offset).ravel(), minlength=(last - first) * len(groups))
        weights = weights.reshape(last - first, len(groups)).astype(np.int32)
        totals = (weights * group_sizes).sum(axis=1)
        for metric in metrics.values():
            metric["draws_w1"][first:last], _ = metric["cdf"].score(weights, totals)
    return metrics, len(groups)


def analyze_scope(rows, scope, columns):
    rng = np.random.default_rng(SEED)
    metrics, summary = {}, []
    for category in (APARTMENT, ROOM):
        subset = rows.loc[rows.category.eq(category)]
        metrics[category], groups = fit_distances(subset, columns, rng)
        for column, values in metrics[category].items():
            summary.append({
                "population": scope, "category": category, "model": column,
                "n": len(subset), "groups": groups, "log_wasserstein": values["w1"],
                "max_ecdf_gap_pp": values["ks_pp"],
            })
        print(scope, category, [(name, values["w1"], values["ks_pp"])
                                for name, values in metrics[category].items()], flush=True)
    apt, room = metrics[APARTMENT], metrics[ROOM]
    gap = apt["prediction_full"]["w1"] - room["prediction_full"]["w1"]
    gap_draws = apt["prediction_full"]["draws_w1"] - room["prediction_full"]["draws_w1"]
    contrasts = [("apt_minus_room_full", "less", gap, gap_draws)]
    if "prediction_no_area" in columns:
        gap_no_area = apt["prediction_no_area"]["w1"] - room["prediction_no_area"]["w1"]
        gap_no_area_draws = apt["prediction_no_area"]["draws_w1"] - room["prediction_no_area"]["draws_w1"]
        contrasts.append(("area_removal_penalty_apt_minus_room", "greater",
                          gap_no_area - gap, gap_no_area_draws - gap_draws))
    tests = []
    for name, alternative, observed, draws in contrasts:
        centered = draws - observed
        tails = centered <= observed if alternative == "less" else centered >= observed
        count = np.count_nonzero(tails)
        low, high = np.quantile(draws, (0.025, 0.975))
        tests.append({
            "population": scope, "contrast": name, "alternative": alternative,
            "effect": observed, "ci95_low": low, "ci95_high": high,
            "p_one_sided": (count + 1) / (DRAWS + 1), "tail_count": count, "draws": DRAWS,
            "seed": SEED,
        })
    return summary, tests


if __name__ == "__main__":
    predictions = pd.read_csv(OUT / "area_ablation_predictions.csv.gz", float_precision="round_trip")
    assert len(predictions) == 9880 and predictions.observation_id.is_unique
    assert predictions.groupby(["period", "fold"]).ngroups == 35
    assert predictions.groupby("split_group").category.nunique().eq(1).all()
    prices = predictions[[PRICE, "prediction_full", "prediction_no_area"]].to_numpy()
    assert np.isfinite(prices).all() and (prices > 0).all()
    matched = predictions.loc[predictions[AREA].notna()]
    assert matched.category.value_counts().to_dict() == {APARTMENT: 4030, ROOM: 2507}
    all_scores, all_tests = analyze_scope(predictions, "all_heldout", ["prediction_full"])
    matched_scores, matched_tests = analyze_scope(matched, "recorded_area", ["prediction_full", "prediction_no_area"])
    scores = pd.DataFrame(all_scores + matched_scores)
    tests = pd.DataFrame(all_tests + matched_tests)
    scores.to_csv(OUT / "distribution_fit_scores.csv", index=False)
    tests.to_csv(OUT / "distribution_fit_tests.csv", index=False)
    print(tests.to_string(index=False), flush=True)
