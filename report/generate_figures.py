"""Recreate the report's vector figures from the local benchmark artifacts."""

import csv
import gzip
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Rectangle
from matplotlib.ticker import PercentFormatter

from eda_figures import RENT_TICKS, generate_eda_figures, set_log_ticks


REPORT = Path(__file__).resolve().parent
WORK = REPORT.parent / ".work"
RECOVERY = WORK / "hanoi-rent-insight-45b83f36021b9ce9-recovery"
BENCHMARK = WORK / "temporal-same-period-extended"
FIGURES = REPORT / "figures"
MONTHLY_MAE = REPORT.parent / "output" / "benchmark-followup" / "tables" / "median9-hgb9-monthly.csv"

INK = "#213047"
NAVY = "#195681"
OCHRE = "#A74D2A"
PROPERTY_TYPES = {
    "can_ho_chung_cu": ("Apartments", NAVY, "o"),
    "nha_tro": ("Rooms", OCHRE, "s"),
}
SOURCES = {"nhatot": "Nhà Tốt", "alonhadat": "Alonhadat", "phongtro123": "Phongtro123"}
FIGURE_STYLE = {
    "font.family": "DejaVu Sans",
    "font.size": 9,
    "pdf.fonttype": 42,
    "axes.labelcolor": INK,
    "axes.edgecolor": "#B3BFCA",
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "axes.grid.axis": "y",
    "axes.axisbelow": True,
    "grid.color": "#E0E6EB",
    "grid.linewidth": 0.65,
    "text.color": INK,
    "xtick.color": INK,
    "ytick.color": INK,
}


def save_figure(figure, name):
    figure.savefig(
        FIGURES / name,
        metadata={"Creator": "Hanoi Rent Insight", "CreationDate": None},
    )
    plt.close(figure)


def load_recovered_rows(listings):
    population = RECOVERY / "reconstructed_training_population.csv.gz"
    with gzip.open(population, "rt", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    recovered = {row["observation_id"]: row for row in rows}
    model_ids = {row["observation_id"] for row in listings}
    if len(recovered) != len(rows) or len(model_ids) != len(listings) or recovered.keys() != model_ids:
        raise ValueError("The two recovered report inputs must match one-to-one by observation ID.")
    return recovered


def load_scored_eda_rows(listings):
    """Select the earliest representatives from the frozen same-month validation sample."""
    with (BENCHMARK / "period_coverage.csv").open(encoding="utf-8", newline="") as stream:
        months = {
            row["period"]: (int(row["groups"]), int(row["folds"]))
            for row in csv.DictReader(stream)
            if row["grain"] == "month" and row["status"] == "both_types"
        }
    with (BENCHMARK / "validation_assignments.csv").open(encoding="utf-8", newline="") as stream:
        assignments = [row for row in csv.DictReader(stream) if row["period"] in months]

    by_id = {row["observation_id"]: row for row in assignments}
    monthly_counts = Counter(row["period"] for row in assignments)
    folds = {(row["period"], row["fold"]) for row in assignments}
    monthly_folds = Counter(period for period, _ in folds)
    if (len(assignments) != 9880 or len(by_id) != 9880 or len(months) != 9 or len(folds) != 35
            or any((monthly_counts[period], monthly_folds[period]) != expected
                   for period, expected in months.items())):
        raise ValueError("Chapter 4 requires 9,880 unique held-out observations in 35 folds across nine months.")

    scored = [row for row in listings if row["observation_id"] in by_id]
    if len(scored) != len(by_id) or {row["observation_id"] for row in scored} != by_id.keys():
        raise ValueError("The recovered inputs do not match the scored observations one-to-one.")
    identity = ("property_id", "split_group", "category", "valuation_date")
    for row in scored:
        assignment = by_id[row["observation_id"]]
        if (row["valuation_date"][:7] != assignment["period"]
                or any(row[field] != assignment[field] for field in identity)
                or float(row["price_month_vnd"]) != float(assignment["price_month_vnd"])):
            raise ValueError(f"Benchmark identity or rent differs for observation {row['observation_id']}.")

    representatives = {}
    for row in sorted(listings, key=lambda row: (row["valuation_date"], row["observation_id"])):
        period = row["valuation_date"][:7]
        if period in months:
            representatives.setdefault((period, row["split_group"]), row["observation_id"])
    if len(representatives) != len(by_id) or set(representatives.values()) != by_id.keys():
        raise ValueError("Scored observations differ from the earliest representatives within each month.")
    return scored


def data_preview(listings, recovered):
    examples = {}
    for row in sorted(listings, key=lambda row: (row["valuation_date"], row["observation_id"])):
        source = recovered[row["observation_id"]]["source"]
        examples.setdefault((source, row["category"]), row)

    rows = []
    for source in ("alonhadat", "phongtro123", "nhatot"):
        for category in PROPERTY_TYPES:
            row = examples[source, category]
            area = row["area_analysis_m2"].strip()
            rows.append([
                f"R{len(rows) + 1:02d}",
                SOURCES[source],
                "Apartment" if category == "can_ho_chung_cu" else "Room",
                row["district_analysis"],
                row["valuation_date"],
                f'{float(row["price_month_vnd"]) / 1_000_000:g}',
                f"{float(area):g}" if area else "—",
            ])

    figure, axis = plt.subplots(figsize=(7.5, 2.16))
    axis.set_axis_off()
    table = axis.table(
        cellText=rows,
        colLabels=["Row", "Source", "Type", "District", "Price date", "Rent (million\nVND/month)", "Area (m²)"],
        colWidths=[0.075, 0.17, 0.16, 0.19, 0.17, 0.135, 0.10],
        cellLoc="left",
        colLoc="left",
        bbox=[0.005, 0.015, 0.99, 0.97],
    )
    table.auto_set_font_size(False)
    table.set_fontsize(9.5)
    for (row, _), cell in table.get_celld().items():
        cell.set_height(0.19 if row == 0 else 0.13)
        cell.set_edgecolor("white")
        cell.set_facecolor(NAVY if row == 0 else ("#F3F6F9" if row % 2 else "white"))
        cell.set_text_props(color="white" if row == 0 else INK, weight="bold" if row == 0 else "normal")
    figure.subplots_adjust(left=0, right=1, top=1, bottom=0)
    save_figure(figure, "data-preview.pdf")


def group_multiplicity(listings):
    per_group = Counter(row["split_group"] for row in listings)
    sizes = Counter(count if count < 4 else 4 for count in per_group.values())
    labels = ["1", "2", "3", "4 or more"]
    counts = [sizes[size] for size in range(1, 5)]
    positions = np.arange(len(labels))
    figure, axis = plt.subplots(figsize=(7.5, 1.9), layout="constrained")
    bars = axis.barh(positions, counts, height=0.60, color=NAVY)
    axis.bar_label(bars, labels=[f"{n:,}" for n in counts], padding=4, color=INK)
    axis.set_xlim(0, max(counts) * 1.13)
    axis.set_yticks(positions, labels)
    axis.invert_yaxis()
    axis.set_xlabel("Number of groups")
    axis.set_ylabel("Observations per group")
    axis.xaxis.set_major_formatter(lambda value, _: f"{value:,.0f}")
    axis.grid(visible=False, axis="y")
    axis.grid(visible=True, axis="x")
    save_figure(figure, "group-multiplicity.pdf")


def attribute_missingness(listings, recovered):
    fields = [
        ("Floor area", "area_m2", "area_analysis_m2"),
        ("Bedrooms", "bedrooms", "bedrooms_analysis"),
        ("Furnishing", "furniture", "furniture_analysis"),
        ("Bathrooms", "toilets", "bathroom_count"),
    ]
    unavailable = {"", "unknown"}
    figure, axes = plt.subplots(1, 2, figsize=(7.5, 3.0), sharey=True, layout="constrained")
    positions = np.arange(len(fields))
    for axis, (category, (label, _, _)) in zip(axes, PROPERTY_TYPES.items()):
        group = [row for row in listings if row["category"] == category]
        raw = [recovered[row["observation_id"]] for row in group]
        for population, index, shift, fill, legend in [
            (raw, 1, -0.17, "#AAB8C7", "Initial parsed fields"),
            (group, 2, 0.17, NAVY, "Checked analysis fields"),
        ]:
            shares = [
                sum(row[field[index]].strip().casefold() in unavailable for row in population) / len(group)
                for field in fields
            ]
            bars = axis.barh(positions + shift, shares, height=0.28, color=fill, label=legend)
            axis.bar_label(bars, labels=[f"{share:.1%}" for share in shares], padding=2, fontsize=8.2)
        axis.set_title(f"{label}  (n = {len(group):,})", loc="left", weight="bold")
        axis.set_xlim(0, 1.20)
        axis.set_xticks([0, 0.25, 0.50, 0.75, 1])
        axis.xaxis.set_major_formatter(PercentFormatter(1))
        axis.grid(visible=False, axis="y")
        axis.grid(visible=True, axis="x")
    axes[0].set_yticks(positions, [field[0] for field in fields])
    axes[0].invert_yaxis()
    handles, labels = axes[0].get_legend_handles_labels()
    figure.legend(handles, labels, loc="outside lower center", ncol=2, frameon=False)
    save_figure(figure, "attribute-missingness.pdf")


def source_composition(listings, recovered, *, share_label="Share of eligible observations within each source"):
    sources = list(SOURCES)
    categories = list(PROPERTY_TYPES)
    counts = np.zeros((len(sources), len(categories)), dtype=int)
    for listing in listings:
        source = recovered[listing["observation_id"]]["source"]
        counts[sources.index(source), categories.index(listing["category"])] += 1

    totals = counts.sum(axis=1)
    shares = counts / totals[:, None]
    figure, axis = plt.subplots(figsize=(7.5, 2.35), layout="constrained")
    positions = np.arange(len(sources))
    left = np.zeros(len(sources))
    for (label, color, _), values in zip(PROPERTY_TYPES.values(), shares.T):
        axis.barh(positions, values, left=left, height=0.52, color=color, label=label)
        for position, start, value in zip(positions, left, values):
            if value >= 0.10:
                axis.text(start + value / 2, position, f"{value:.1%}", ha="center",
                          va="center", color="white", weight="bold")
        left += values
    axis.set_yticks(positions, [f"{SOURCES[source]}  (n = {n:,})" for source, n in zip(sources, totals)])
    axis.set_ylim(len(sources) - 0.55, -0.45)
    axis.set_xlim(0, 1)
    axis.set_xticks(np.linspace(0, 1, 5))
    axis.xaxis.set_major_formatter(PercentFormatter(1))
    axis.set_xlabel(share_label)
    axis.grid(visible=False, axis="y")
    axis.grid(visible=True, axis="x")
    axis.tick_params(axis="y", length=0)
    axis.spines["left"].set_visible(False)
    axis.legend(loc="lower left", bbox_to_anchor=(0, 1.02), frameon=False, ncol=2)
    save_figure(figure, "source-composition.pdf")


def data_collection_workflow():
    figure, axis = plt.subplots(figsize=(7.5, 2.55))
    axis.set_axis_off()
    evidence_paths = [
        (0.005, "Live HTTP collection", "curl_cffi session\nJSON or HTML with receipt"),
        (0.35, "Local replay", "Cached response and receipt\nor verified dated manifest"),
        (0.695, "Historical capture", "Archived snapshot\nwith verified capture date"),
    ]
    stages = [
        (0.005, "Parse and normalize", "JSON / BeautifulSoup\nCommon listing fields"),
        (0.26, "SQLite snapshot", "14,228 observations\nwith provenance"),
        (0.515, "Dated candidates", "13,884 observations\nbefore the price audit"),
        (0.77, "Eligible dataset", "13,354 observations\n8,632 groups"),
    ]
    for boxes, bottom, width, background in [
        (evidence_paths, 0.67, 0.30, "#F3F6F9"),
        (stages, 0.14, 0.22, "#E6F1F6"),
    ]:
        for left, title, detail in boxes:
            center = left + width / 2
            axis.add_patch(Rectangle((left, bottom), width, 0.29, facecolor=background,
                                     edgecolor="#B3BFCA", linewidth=0.8))
            axis.text(center, bottom + 0.215, title, ha="center", va="center",
                      color=NAVY, weight="bold")
            axis.text(center, bottom + 0.10, detail, ha="center", va="center", fontsize=8.1)

    for left, _, _ in evidence_paths:
        axis.plot([left + 0.15] * 2, [0.56, 0.67], color=INK, linewidth=0.9)
    axis.plot([0.115, 0.845], [0.56, 0.56], color=INK, linewidth=0.9)
    axis.annotate("", xy=(0.115, 0.433), xytext=(0.115, 0.56),
                  arrowprops={"arrowstyle": "->", "color": INK, "linewidth": 0.9})
    for left, _, _ in stages[:-1]:
        axis.annotate("", xy=(left + 0.253, 0.285), xytext=(left + 0.222, 0.285),
                      arrowprops={"arrowstyle": "->", "color": INK, "linewidth": 0.9})
    axis.set(xlim=(0, 1), ylim=(0.10, 1))
    figure.subplots_adjust(left=0.01, right=0.99, bottom=0.04, top=0.98)
    save_figure(figure, "data-collection-workflow.pdf")


def district_rent_by_type(listings):
    by_district = defaultdict(lambda: defaultdict(list))
    for row in listings:
        district = row["district_analysis"].strip()
        if district and district.casefold() != "unknown":
            by_district[district][row["category"]].append(float(row["price_month_vnd"]) / 1_000_000)

    supported = [district for district, groups in by_district.items()
                 if all(len(groups[category]) >= 30 for category in PROPERTY_TYPES)]
    supported.sort(key=lambda district: (-sum(map(len, by_district[district].values())), district))
    positions = np.arange(len(supported))
    figure, (axis, counts) = plt.subplots(1, 2, figsize=(7.5, 5.0), sharey=True,
                                        gridspec_kw={"width_ratios": [5, 1.4]})
    for index, (category, (label, color, marker)) in enumerate(PROPERTY_TYPES.items()):
        groups = [by_district[district][category] for district in supported]
        quartiles, medians, upper = np.array([np.percentile(group, [25, 50, 75]) for group in groups]).T
        offset = -0.16 if index == 0 else 0.16
        axis.errorbar(medians, positions + offset, xerr=[medians - quartiles, upper - medians],
                      fmt=marker, color=color, elinewidth=1.4, markersize=3.6, label=label, zorder=3)
        column = 0.26 + 0.54 * index
        counts.text(column, 1.03, ("Apts. n", "Rooms n")[index],
                    transform=counts.transAxes, ha="center", color=color,
                    fontsize=8.5, weight="bold")
        for position, group in zip(positions, groups):
            counts.text(column, position, f"{len(group):,}", ha="center", va="center", fontsize=8.5)

    axis.set_yticks(positions, supported)
    axis.set_ylim(len(supported) - 0.45, -0.55)
    axis.set_xlim(left=0)
    axis.tick_params(axis="y", length=0, pad=7)
    axis.spines["left"].set_visible(False)
    axis.set_xlabel("Monthly asking rent (million VND)")
    axis.grid(visible=False, axis="y")
    axis.grid(visible=True, axis="x")
    counts.set_axis_off()
    figure.legend(*axis.get_legend_handles_labels(), loc="upper left", bbox_to_anchor=(0.18, 0.997),
                  frameon=False, ncol=2, columnspacing=1.3)
    figure.subplots_adjust(left=0.19, right=0.985, bottom=0.12, top=0.89, wspace=0.035)
    save_figure(figure, "district-rent-by-type.pdf")


def same_month_fold():
    period = "2026-11"
    fold_number = "1"
    with (BENCHMARK / "fold_counts.csv").open(encoding="utf-8", newline="") as stream:
        fold = next(row for row in csv.DictReader(stream)
                    if row["period"] == period and row["fold"] == fold_number)

    train_n = int(fold["train_apartments"]) + int(fold["train_rooms"])
    held_out_n = int(fold["validation_apartments"]) + int(fold["validation_rooms"])
    total = train_n + held_out_n
    month = date.fromisoformat(f"{period}-01").strftime("%B %Y")

    figure, axis = plt.subplots(figsize=(7.5, 1.9))
    axis.set_axis_off()
    axis.text(0.02, 0.87, f"{month}  /  Fold {fold_number}", fontsize=13, weight="bold")
    axis.text(0.02, 0.69, f"{total:,} group representatives observed in the same month",
              fontsize=10)

    left = 0.02
    for count, title, action, color in [
        (train_n, "Train", "Fit preprocessing and model", NAVY),
        (held_out_n, "Hold out", "Score predictions", OCHRE),
    ]:
        width = 0.96 * count / total
        axis.add_patch(Rectangle((left, 0.32), width, 0.23, facecolor=color,
                                 edgecolor="white", linewidth=1.1))
        axis.text(left + width / 2, 0.435, f"{count:,}  {title}", ha="center",
                  va="center", color="white", fontsize=10, weight="bold")
        axis.text(left + width / 2, 0.19, action, ha="center", va="center", fontsize=9.3)
        left += width

    figure.subplots_adjust(left=0.025, right=0.975, bottom=0.02, top=0.98)
    save_figure(figure, "same-month-fold.pdf")


def monthly_mae_comparison():
    with MONTHLY_MAE.open(encoding="utf-8", newline="") as stream:
        rows = sorted(csv.DictReader(stream), key=lambda row: row["period"])
    months = [row["period"] for row in rows]
    hgb = [float(row["hgb9_mae_vnd"]) / 1_000_000 for row in rows]
    median_scores = [float(row["median9_mae_vnd"]) / 1_000_000 for row in rows]
    counts = [int(row["validation_n"]) for row in rows]

    figure, (axis, count_axis) = plt.subplots(1, 2, figsize=(7.5, 4.2), sharey=True,
                                             gridspec_kw={"width_ratios": [6.6, 1]})
    positions = np.arange(len(months))
    axis.hlines(positions, hgb, median_scores, color="#B3BFCA", linewidth=1.6, zorder=2)
    axis.scatter(hgb, positions, label="HGB (9 inputs)", color=NAVY, s=35, zorder=3)
    axis.scatter(median_scores, positions, label="Grouped median (9 inputs)",
                 color=OCHRE, marker="s", s=32, zorder=3)
    axis.set_yticks(positions, [date.fromisoformat(f"{period}-01").strftime("%b %Y") for period in months])
    axis.set_ylim(len(months) - 0.45, -0.55)
    axis.set_xlim(0, max(max(hgb), max(median_scores)) * 1.07)
    axis.set_xticks(range(int(axis.get_xlim()[1]) + 1))
    axis.set_xlabel("MAE (million VND per month)")
    axis.grid(visible=False, axis="y")
    axis.grid(visible=True, axis="x")
    axis.spines["left"].set_visible(False)
    axis.tick_params(axis="y", length=0, pad=7)

    count_axis.set_axis_off()
    count_axis.text(0.5, 1.018, "Held out", transform=count_axis.transAxes,
                    ha="center", va="bottom", weight="bold")
    for position, count in zip(positions, counts):
        count_axis.text(0.5, position, f"{count:,}", ha="center", va="center")

    figure.legend(*axis.get_legend_handles_labels(), loc="upper left",
                  bbox_to_anchor=(0.123, 0.985), frameon=False, ncol=2, columnspacing=1.3)
    figure.subplots_adjust(left=0.13, right=0.99, bottom=0.16, top=0.875, wspace=0.04)
    save_figure(figure, "monthly-mae-comparison.pdf")


def november_holdout_distributions(listings, scored):
    period = "2026-11"
    cutoff = f"{period}-01"
    november = {
        row["observation_id"]: row for row in listings if row["valuation_date"] >= cutoff
    }
    if len(november) != 8_579 or any(
        not row["valuation_date"].startswith(period) for row in november.values()
    ):
        raise ValueError("The chronological holdout must contain 8,579 November observations.")

    test_groups = {row["split_group"] for row in november.values()}
    representatives = [row for row in scored if row["valuation_date"].startswith(period)]
    if (len(representatives) != 5_318
            or {row["split_group"] for row in representatives} != test_groups
            or any(row["observation_id"] not in november for row in representatives)):
        raise ValueError("The November holdout must have one archived representative per test group.")
    training = [
        row for row in listings
        if row["valuation_date"] < cutoff and row["split_group"] not in test_groups
    ]
    if len(training) != 3_452 or test_groups.intersection(row["split_group"] for row in training):
        raise ValueError("The historical training set must contain 3,452 group-disjoint observations.")

    predictions_path = WORK / "benchmark-followup" / "october_cutoff_predictions.csv.gz"
    with gzip.open(predictions_path, "rt", encoding="utf-8", newline="") as stream:
        archived = [
            row for row in csv.DictReader(stream)
            if (row["window"], row["policy"], row["model"])
            == ("through_october", "group_disjoint", "hgb9")
        ]
    predicted = {row["observation_id"]: row for row in archived}
    if len(predicted) != len(archived) or predicted.keys() != november.keys():
        raise ValueError("The HGB archive must contain one prediction per November observation.")
    for observation_id, actual in november.items():
        prediction = predicted[observation_id]
        keys = ("valuation_date", "split_group", "category")
        if any(actual[key] != prediction[key] for key in keys) or (
            float(actual["price_month_vnd"]) != float(prediction["price_month_vnd"])
        ):
            raise ValueError(f"November metadata or rent differs for observation {observation_id}.")

    series = (
        (training, "price_month_vnd", "Training rents", "#546477", "--", 1.3),
        (representatives, "price_month_vnd", "Observed November rents", NAVY, "-", 1.55),
        ([predicted[row["observation_id"]] for row in representatives],
         "prediction_vnd", "HGB (9 inputs)", OCHRE, "-.", 1.45),
    )
    rents = {
        (category, label): np.array([
            float(row[field]) / 1_000_000 for row in rows if row["category"] == category
        ])
        for rows, field, label, *_ in series
        for category in PROPERTY_TYPES
    }
    if any(len(values) == 0 or not np.all(np.isfinite(values) & (values > 0)) for values in rents.values()):
        raise ValueError("The logarithmic rent axis requires positive, finite values in each series.")
    low = min(values.min() for values in rents.values()) * 0.90
    high = max(values.max() for values in rents.values()) * 1.10

    figure, axes = plt.subplots(1, 2, figsize=(7.5, 2.95), sharex=True, sharey=True, layout="constrained")
    for axis, (category, (label, _, _)) in zip(axes, PROPERTY_TYPES.items()):
        for _, _, name, color, style, width in series:
            values = rents[category, name]
            prices, counts = np.unique(values, return_counts=True)
            cumulative = np.r_[0, counts.cumsum() / len(values), 1]
            axis.step(np.r_[low, prices, high], cumulative, where="post",
                      label=name, color=color, linestyle=style, linewidth=width)
        train_n = len(rents[category, "Training rents"])
        test_n = len(rents[category, "Observed November rents"])
        axis.set_title(f"{label}  ({train_n:,} train, {test_n:,} test)", loc="left", weight="bold")
        axis.set_xscale("log")
        axis.set_xlim(low, high)
        axis.set_ylim(-0.025, 1.025)
        axis.set_yticks(np.linspace(0, 1, 6))
        set_log_ticks(axis.xaxis, [tick for tick in RENT_TICKS if low <= tick <= high])
    axes[0].yaxis.set_major_formatter(PercentFormatter(1))
    axes[0].set_ylabel("Cumulative share")
    figure.supxlabel("Monthly asking rent (million VND, log scale)", fontsize=10)
    figure.legend(*axes[0].get_legend_handles_labels(), loc="outside upper center", frameon=False, ncol=3)
    save_figure(figure, "november-holdout-distributions.pdf")


def main():
    FIGURES.mkdir(exist_ok=True)
    plt.rcParams.update(FIGURE_STYLE)
    with gzip.open(RECOVERY / "training_model_inputs.csv.gz", "rt", encoding="utf-8", newline="") as stream:
        listings = list(csv.DictReader(stream))
    recovered = load_recovered_rows(listings)
    scored = load_scored_eda_rows(listings)
    data_collection_workflow()
    data_preview(listings, recovered)
    group_multiplicity(listings)
    attribute_missingness(listings, recovered)
    source_composition(scored, recovered, share_label="Share of scored observations within each source")
    district_rent_by_type(scored)
    generate_eda_figures(scored, FIGURES, monthly_count_label="Scored observations")
    same_month_fold()
    monthly_mae_comparison()
    november_holdout_distributions(listings, scored)


if __name__ == "__main__":
    main()
