"""Audit the published monthly folds and summarize saved out-of-fold predictions."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, PercentFormatter
import numpy as np
import pandas as pd
from scipy.stats import ks_2samp, spearmanr, wasserstein_distance

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / ".work"
EXTENDED = WORK / "temporal-same-period-extended"
FULL = WORK / "temporal-same-period-full"
INPUT = (
    WORK / "hanoi-rent-insight-45b83f36021b9ce9-recovery"
    / "training_model_inputs.csv.gz"
)
OUTPUT = ROOT / "output" / "benchmark-followup"
TABLES = OUTPUT / "tables"
FIGURES = OUTPUT / "figures"
KEY = ["period", "fold", "observation_id"]
PRICE = "price_month_vnd"
PREDICTION = "prediction_vnd"
AREA = "area_analysis_m2"
APARTMENT = "can_ho_chung_cu"
ROOM = "nha_tro"
CATEGORIES = {APARTMENT: "Căn hộ", ROOM: "Phòng trọ"}
MILLION = 1_000_000
BOOTSTRAP_TRIALS = 2_000


def ordered(frame):
    return frame.sort_values(KEY).reset_index(drop=True)


def quantiles(values):
    return dict(zip(("p50", "p90", "p95"), np.quantile(values, [0.5, 0.9, 0.95])))


def write_csv(name, frame):
    frame.to_csv(TABLES / name, index=False, encoding="utf-8-sig", float_format="%.10g")


def audit_saved_predictions(assignments, months):
    original = EXTENDED / "01-original-baselines" / "predictions.csv.gz"
    stats = FULL / "01-statistics" / "predictions.csv.gz"
    models = FULL / "02-models" / "predictions.csv.gz"
    hgb_trials = EXTENDED / "02-previous-hgb" / "predictions.csv.gz"
    specs = [
        ("Median toàn thành phố", original, "median_global", 4.093),
        ("Median theo loại nhà", stats, "median_category", 2.860),
        ("Median quận × loại nhà", stats, "median_district_category", 2.608),
        ("OLS", WORK / "temporal-ols-comparison/predictions.csv.gz", "ols_pooled", 2.083),
        ("Ridge", EXTENDED / "03-previous-rf-ridge/predictions.csv.gz", "ridge_pooled", 1.945),
        ("Polynomial Ridge", WORK / "temporal-polynomial-regression/predictions.csv.gz",
         "poly_area2_area_by_apartment", 1.848),
        ("Random Forest", models, "rf_pooled", 1.683),
        ("HGB 6", models, "hgb_pooled", 1.628),
        ("HGB 5", hgb_trials, "recovered_no_date", 1.628),
        ("HGB 6 + mã dự án", hgb_trials, "recovered_project", 1.627),
        ("HGB 6 + phường/xã", WORK / "temporal-experiment-sequence/feature/predictions.csv.gz",
         "recovered_ward", 1.609),
        ("HGB 9", original, "enriched", 1.586),
    ]
    identity = KEY + ["split_group", "category", "valuation_date", PRICE]
    saved = {}
    audits = []
    for label, path, variant, shown in specs:
        if path not in saved:
            saved[path] = pd.read_csv(path, float_precision="round_trip")
        source = saved[path]
        rows = ordered(source.loc[source.period.isin(months) & source.variant.eq(variant)])
        pd.testing.assert_frame_equal(rows[identity], assignments[identity], check_dtype=False)
        actual_error = (rows[PREDICTION] - rows[PRICE]).abs()
        np.testing.assert_allclose(actual_error, rows.absolute_error_vnd, rtol=1e-9, atol=1e-6)
        mae = actual_error.mean() / MILLION
        assert round(mae, 3) == shown, (label, mae)
        audits.append({
            "model": label, "variant": variant, "n": len(rows), "folds": 35, "months": 9,
            "mae_million_vnd": mae, "mae_reported_million_vnd": shown,
            "source": path.relative_to(ROOT).as_posix(),
        })
        if variant == "enriched":
            hgb9 = rows
    write_csv("doi-chieu-benchmark.csv", pd.DataFrame(audits))
    return hgb9


def summarize_distributions(population, heldout, fold_counts):
    rows = []
    examples = {}
    for (period, fold), validation in heldout.groupby(["period", "fold"], sort=True):
        candidates = heldout.loc[heldout.period.eq(period)]
        train = candidates.loc[candidates.fold.ne(fold)]
        assert set(train.split_group).isdisjoint(validation.split_group)
        counts = fold_counts.loc[(period, fold)]
        for category, label in CATEGORIES.items():
            train_prices = train.loc[train.category.eq(category), PRICE].to_numpy()
            test = validation.loc[validation.category.eq(category)]
            test_prices = test[PRICE].to_numpy()
            predictions = test[PREDICTION].to_numpy()
            suffix = "apartments" if category == APARTMENT else "rooms"
            assert len(train_prices) == counts[f"train_{suffix}"]
            assert len(test_prices) == counts[f"validation_{suffix}"]
            row = {"period": period, "fold": fold, "property_type": label}
            series = {"train": train_prices, "heldout": test_prices, "prediction": predictions}
            for name, values in series.items():
                row[f"{name}_n"] = len(values)
                row.update({f"{name}_{q}_vnd": v for q, v in quantiles(values).items()})
            row["train_heldout_ecdf_gap_pp"] = 100 * ks_2samp(train_prices, test_prices).statistic
            row["heldout_prediction_ecdf_gap_pp"] = 100 * ks_2samp(test_prices, predictions).statistic
            row["train_heldout_wasserstein_vnd"] = wasserstein_distance(train_prices, test_prices)
            row["heldout_prediction_wasserstein_vnd"] = wasserstein_distance(test_prices, predictions)
            rows.append(row)
            if (period, fold) == ("2026-11", 1):
                examples[category] = [
                    ("Giá thật train", train_prices, "#67778b", "--"),
                    ("Giá thật held-out", test_prices, "#174c79", "-"),
                    ("Dự đoán held-out", predictions, "#b4512f", "-."),
                ]
    write_csv("phan-bo-theo-fold.csv", pd.DataFrame(rows))

    aggregate = []
    overall = {}
    for category, label in CATEGORIES.items():
        eda = population.loc[population.category.eq(category), PRICE].to_numpy()
        test = heldout.loc[heldout.category.eq(category)]
        actual, predicted = test[PRICE].to_numpy(), test[PREDICTION].to_numpy()
        overall[category] = [
            ("Giá thật EDA", eda, "#67778b", "--"),
            ("Giá thật ngoài fold", actual, "#174c79", "-"),
            ("Dự đoán ngoài fold", predicted, "#b4512f", "-."),
        ]
        for name, values in zip(("EDA", "Giá thật OOF", "Dự đoán OOF"), (eda, actual, predicted)):
            stats = quantiles(values)
            aggregate.append({
                "sample": name, "property_type": label, "n": len(values),
                **{f"{q}_vnd": value for q, value in stats.items()},
            })
    write_csv("phan-bo-tong-hop.csv", pd.DataFrame(aggregate))
    return examples, overall


def bootstrap_wape(rows, rng):
    totals = rows.groupby("split_group", sort=True)[[PRICE, "absolute_error"]].sum().to_numpy()
    n_groups = len(totals)
    estimates = []
    for start in range(0, BOOTSTRAP_TRIALS, 100):
        draw = rng.integers(n_groups, size=(min(100, BOOTSTRAP_TRIALS - start), n_groups))
        totals_sampled = totals[draw].sum(axis=1)
        estimates.extend(100 * totals_sampled[:, 1] / totals_sampled[:, 0])
    return np.asarray(estimates)


def summarize_errors(heldout):
    heldout = heldout.assign(absolute_error=(heldout[PREDICTION] - heldout[PRICE]).abs())
    observed = heldout[AREA].gt(0) & np.isfinite(heldout[AREA])
    late_months = heldout.period.isin(["2026-10", "2026-11"])
    subsets = {
        "all": heldout,
        "recorded_area": heldout.loc[observed],
        "oct_nov": heldout.loc[late_months],
        "oct_nov_recorded_area": heldout.loc[observed & late_months],
    }
    assert heldout.groupby("split_group").category.nunique().max() == 1
    rng = np.random.default_rng(42)
    metrics, intervals = [], []
    for subset, sample in subsets.items():
        boots, values = {}, {}
        for category, label in CATEGORIES.items():
            rows = sample.loc[sample.category.eq(category)]
            wape = 100 * rows.absolute_error.sum() / rows[PRICE].sum()
            boots[category] = bootstrap_wape(rows, rng)
            low, high = np.quantile(boots[category], [0.025, 0.975])
            area_rows = rows.loc[rows[AREA].gt(0) & np.isfinite(rows[AREA])]
            values[category] = wape
            metrics.append({
                "sample": subset, "property_type": label, "n": len(rows),
                "groups": rows.split_group.nunique(),
                "n_area": len(area_rows),
                "spearman_area_price": spearmanr(area_rows[AREA], area_rows[PRICE]).statistic,
                "median_actual_vnd": rows[PRICE].median(),
                "mae_vnd": rows.absolute_error.mean(),
                "wape_pct": wape, "wape_ci_low_pct": low, "wape_ci_high_pct": high,
                "signed_error_vnd": (rows[PREDICTION] - rows[PRICE]).mean(),
            })
        gap = boots[APARTMENT] - boots[ROOM]
        low, high = np.quantile(gap, [0.025, 0.975])
        intervals.append({
            "sample": subset, "apartment_minus_room_wape_pp": values[APARTMENT] - values[ROOM],
            "ci_low_pp": low, "ci_high_pp": high, "draws": BOOTSTRAP_TRIALS, "seed": 42,
        })
    metrics = pd.DataFrame(metrics)
    write_csv("sai-so-theo-loai.csv", metrics)
    write_csv("wape-bootstrap.csv", pd.DataFrame(intervals))
    return metrics


def plot_distributions(path, title, series):
    fig, axes = plt.subplots(1, 2, figsize=(11.5, 4.2), sharey=True, layout="constrained")
    fig.suptitle(title, fontsize=16, weight="bold", color="#17243b")
    low = 0.93 * min(v.min() for panels in series.values() for _, v, _, _ in panels) / MILLION
    high = 1.07 * max(v.max() for panels in series.values() for _, v, _, _ in panels) / MILLION
    ticks = [v for v in (0.5, 1, 2, 3, 5, 10, 20, 40, 80, 160, 320) if low <= v <= high]
    for ax, (category, label) in zip(axes, CATEGORIES.items()):
        for name, values, color, linestyle in series[category]:
            prices, counts = np.unique(values / MILLION, return_counts=True)
            x = np.concatenate(([low], prices, [high]))
            y = np.concatenate(([0.0], counts.cumsum() / len(values), [1.0]))
            ax.step(x, y, where="post", color=color, linestyle=linestyle, linewidth=2.05,
                    label=f"{name} (n={len(values):,})".replace(",", "."))
        ax.set_xscale("log")
        ax.set_xlim(low, high)
        ax.set_xticks(ticks)
        ax.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}"))
        ax.yaxis.set_major_formatter(PercentFormatter(1))
        ax.set_ylim(-0.025, 1.025)
        ax.set_title(label, loc="left", fontweight="bold")
        ax.set_xlabel("Giá thuê (triệu đồng/tháng, trục log)")
        ax.grid(axis="y", alpha=0.18)
        ax.spines[["top", "right"]].set_visible(False)
        ax.legend(loc="lower right", frameon=True, framealpha=0.96, fontsize=8.5)
    axes[0].set_ylabel("Tỷ lệ quan sát tích lũy")
    fig.savefig(FIGURES / path, dpi=180, facecolor="white")
    plt.close(fig)


def plot_errors(metrics):
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.9), layout="constrained")
    fig.suptitle("Sai số HGB 9 đầu vào theo loại nhà", fontsize=16, weight="bold", color="#17243b")
    rows = metrics.loc[metrics["sample"].eq("all")]
    for ax, col, title, scale in zip(
        axes, ("mae_vnd", "wape_pct"), ("MAE (triệu đồng/tháng)", "WAPE (%)"), (MILLION, 1),
    ):
        labels = [f"{row.property_type}\nn={row.n:,}".replace(",", ".") for row in rows.itertuples()]
        values = rows[col].to_numpy() / scale
        xerr = None
        if col == "wape_pct":
            xerr = np.vstack([values - rows.wape_ci_low_pct, rows.wape_ci_high_pct - values])
        ax.barh(labels, values, color=["#174c79", "#b4512f"], xerr=xerr, capsize=3)
        ax.invert_yaxis()
        ax.set(xlabel=title, xlim=(0, max(values) * 1.28))
        ax.spines[["top", "right"]].set_visible(False)
        for y, value in enumerate(values):
            x = value if xerr is None else value + xerr[1, y]
            precision = 3 if col == "mae_vnd" else 2
            ax.text(x + max(values) * 0.03, y, f"{value:.{precision}f}".replace(".", ","),
                    va="center", weight="bold", color="#17243b")
    fig.savefig(FIGURES / "sai-so-theo-loai.png", dpi=180, facecolor="white")
    plt.close(fig)


def main():
    TABLES.mkdir(parents=True, exist_ok=True)
    FIGURES.mkdir(parents=True, exist_ok=True)
    population = pd.read_csv(INPUT, float_precision="round_trip")
    assert len(population) == 13_354 and population.observation_id.is_unique
    assert population.category.value_counts().to_dict() == {APARTMENT: 8_102, ROOM: 5_252}
    coverage = pd.read_csv(EXTENDED / "period_coverage.csv")
    months = coverage.loc[coverage.grain.eq("month") & coverage.status.eq("both_types"), "period"]
    assignments = pd.read_csv(EXTENDED / "validation_assignments.csv", float_precision="round_trip")
    assignments = ordered(assignments.loc[assignments.period.isin(months)])
    assert len(assignments) == 9_880 and len(months) == 9
    assert assignments.groupby(["period", "fold"]).ngroups == 35
    assert not assignments.duplicated(["period", "split_group"]).any()
    assert not assignments.duplicated(KEY).any()
    candidates = population.assign(period=population.valuation_date.str.slice(0, 7))
    candidates = candidates.loc[candidates.period.isin(months)]
    representatives = candidates.sort_values(["valuation_date", "observation_id"]).drop_duplicates(
        ["period", "split_group"]
    )
    match_fields = ["period", "observation_id", "split_group", "valuation_date", "category", PRICE]
    join_order = ["period", "observation_id"]
    pd.testing.assert_frame_equal(
        representatives[match_fields].sort_values(join_order).reset_index(drop=True),
        assignments[match_fields].sort_values(join_order).reset_index(drop=True),
        check_dtype=False,
    )
    heldout = audit_saved_predictions(assignments, months).merge(
        population[["observation_id", AREA]], on="observation_id", validate="one_to_one"
    )
    assert (heldout[[PRICE, PREDICTION]] > 0).all().all()
    fold_counts = pd.read_csv(EXTENDED / "fold_counts.csv").set_index(["period", "fold"])
    examples, overall = summarize_distributions(population, heldout, fold_counts)
    metrics = summarize_errors(heldout)
    plot_distributions("phan-bo-fold-thang-11.png", "Phân bố giá trong fold 1, tháng 11/2026", examples)
    plot_distributions("phan-bo-ngoai-fold.png", "Giá EDA và dự đoán ngoài fold", overall)
    plot_errors(metrics)
    print(f"Verified 12 configurations, 35 folds and {len(heldout):,} held-out observations.")


if __name__ == "__main__":
    main()
