"""Build exploratory figures from a supplied cohort of recovered observations."""

from collections import Counter
from datetime import date

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.ticker import FixedLocator, NullFormatter, PercentFormatter, StrMethodFormatter


INK = "#213047"
APARTMENT = "#195681"
ROOM = "#A74D2A"
PROPERTY_TYPES = (
    ("can_ho_chung_cu", "Apartments", APARTMENT),
    ("nha_tro", "Rooms", ROOM),
)
NUMERIC_FIELDS = (
    ("price_month_vnd", "Rent"),
    ("area_analysis_m2", "Area"),
    ("bedrooms_analysis", "Bedrooms"),
    ("bathroom_count", "WC"),
)
COUNT_FORMAT = StrMethodFormatter("{x:,.0f}")
RENT_TICKS = [1, 2, 5, 10, 20, 50, 100, 200]
AREA_TICKS = [5, 10, 20, 50, 100, 200, 500]


def numeric(value):
    if value in ("", "Unknown"):
        return np.nan
    return float(value)


def save_figure(figure, output):
    figure.savefig(
        output, dpi=180,
        metadata={"Creator": "Hanoi Rent Insight", "CreationDate": None},
    )
    plt.close(figure)


def set_log_ticks(axis, ticks):
    axis.set_major_locator(FixedLocator(ticks))
    axis.set_major_formatter(StrMethodFormatter("{x:g}"))
    axis.set_minor_formatter(NullFormatter())


def plot_monthly_coverage(listings, output, *, count_label="Eligible observations"):
    dates = [date.fromisoformat(listing["valuation_date"]) for listing in listings]
    month_counts = Counter(item.year * 12 + item.month - 1 for item in dates)
    period = list(range(min(month_counts), max(month_counts) + 1))
    labels = [date(month // 12, month % 12 + 1, 1).strftime("%b\n%Y") for month in period]
    counts = [month_counts[month] for month in period]
    colors = [APARTMENT if label in ("Oct\n2026", "Nov\n2026") else "#8CA9BB" for label in labels]

    figure, axis = plt.subplots(figsize=(7.5, 2.75), layout="constrained")
    axis.bar(labels, counts, color=colors, width=0.68)
    axis.set_yscale("symlog", linthresh=10)
    axis.set_ylim(0, max(counts) * 2)
    axis.yaxis.set_major_locator(FixedLocator([0, 10, 100, 1000, 10000]))
    axis.yaxis.set_major_formatter(COUNT_FORMAT)
    axis.yaxis.set_minor_formatter(NullFormatter())
    axis.set_ylabel(count_label)
    for index, count in enumerate(counts):
        axis.annotate(f"{count:,}", (index, count), xytext=(0, 3),
                      textcoords="offset points", ha="center", va="bottom", fontsize=8)
    save_figure(figure, output)


def plot_rent_distributions(groups, output):
    figure, axes = plt.subplots(
        2, 2, figsize=(7.5, 3.55), sharex="col", sharey="row",
        gridspec_kw={"height_ratios": (3, 1)}, layout="constrained",
    )
    bins = np.geomspace(1, 200, 25)
    for column, (values, label, color) in enumerate(groups):
        rents = values[:, 0] / 1_000_000
        histogram, box = axes[:, column]
        midpoint = np.median(rents)
        histogram.hist(rents, bins=bins, weights=np.full(len(rents), 1 / len(rents)),
                       color=color, alpha=0.87, edgecolor="white", linewidth=0.55)
        histogram.axvline(midpoint, color=INK, linestyle="--", linewidth=1.1)
        histogram.set_title(f"{label}  (n = {len(rents):,})", loc="left", weight="bold")
        histogram.yaxis.set_major_formatter(PercentFormatter(1))

        box.boxplot(rents, orientation="horizontal", widths=0.45, patch_artist=True,
                    boxprops={"facecolor": color, "alpha": 0.55, "edgecolor": color},
                    medianprops={"color": INK, "linewidth": 1.5},
                    whiskerprops={"color": color}, capprops={"color": color},
                    flierprops={"marker": ".", "markersize": 2.5,
                                "markerfacecolor": color, "markeredgecolor": color,
                                "alpha": 0.55})
        box.set_xscale("log")
        box.set_xlim(0.9, 200)
        set_log_ticks(box.xaxis, RENT_TICKS)
        box.set_yticks([])
        box.spines["left"].set_visible(False)
    axes[0, 0].set_ylabel("Share within type")
    figure.supxlabel("Monthly asking rent (million VND, log scale)", fontsize=10)
    save_figure(figure, output)


def plot_area_and_rent(groups, output):
    figure, axes = plt.subplots(
        1, 2, figsize=(7.5, 3.55), sharex=True, sharey=True, layout="constrained",
    )
    for axis, (values, label, color) in zip(axes, groups):
        observed = values[np.isfinite(values[:, 1]) & (values[:, 1] > 0)]
        axis.scatter(observed[:, 1], observed[:, 0] / 1_000_000, s=7, alpha=0.22,
                     color=color, edgecolors="none", rasterized=True)
        axis.set_title(f"{label}  (n = {len(observed):,})", loc="left", weight="bold")
        axis.set_xscale("log")
        axis.set_yscale("log")
        axis.set_xlim(5.3, 690)
        axis.set_ylim(0.9, 215)
        set_log_ticks(axis.xaxis, AREA_TICKS)
        set_log_ticks(axis.yaxis, RENT_TICKS)
    axes[0].set_ylabel("Monthly asking rent (million VND, log scale)")
    figure.supxlabel("Floor area (m², log scale)", fontsize=10)
    save_figure(figure, output)


def plot_input_distributions(groups, output):
    figure, axes = plt.subplots(
        3, 2, figsize=(7.5, 4.75), sharex="row", sharey="row", layout="constrained",
    )
    labels = ("Floor area (m², log scale)", "Bedrooms", "Bathrooms")
    for column, (values, label, color) in enumerate(groups):
        for row, axis in enumerate(axes[:, column]):
            known = values[np.isfinite(values[:, row + 1]), row + 1]
            heights = np.full(known.size, 1 / known.size)
            if row == 0:
                axis.hist(known, bins=np.geomspace(5, 700, 20), weights=heights,
                          color=color, edgecolor="white", linewidth=0.5)
                axis.set_xscale("log")
                set_log_ticks(axis.xaxis, AREA_TICKS)
            else:
                observed_counts = np.bincount(known.astype(int), minlength=8)
                starts_at = int(row == 2)
                levels = np.arange(starts_at, 8)
                axis.bar(levels, observed_counts[starts_at:] / known.size, width=0.65,
                         color=color)
                axis.set_xticks(levels)
            if row != 0:
                axis.set_ylim(0, 1.05)
                axis.yaxis.set_major_locator(FixedLocator([0, 0.5, 1]))
            if column == 0:
                axis.set_ylabel("Share of known")
            axis.yaxis.set_major_formatter(PercentFormatter(1))
            axis.set_title(f"n = {known.size:,}   |   missing = {len(values) - known.size:,}",
                           loc="left", fontsize=8.5, pad=4)
            if row == 0:
                axis.set_xlabel(labels[row], labelpad=2)
                axis.text(0, 1.43, label, transform=axis.transAxes, ha="left",
                          va="bottom", color=color, weight="bold", fontsize=10)
            else:
                axis.set_xlabel(labels[row], labelpad=2)
    figure.set_constrained_layout_pads(h_pad=0.065, hspace=0.09)
    save_figure(figure, output)


def average_ranks(values):
    _, group, counts = np.unique(values, return_inverse=True, return_counts=True)
    group_ranks = counts.cumsum() - (counts - 1) / 2
    return group_ranks[group]


def pairwise_spearman(values):
    known = np.isfinite(values)
    correlations = np.full((values.shape[1], values.shape[1]), np.nan)
    counts = known.astype(int).T @ known.astype(int)
    for row in range(values.shape[1]):
        for column in range(row + 1):
            paired = known[:, row] & known[:, column]
            left, right = values[paired, row], values[paired, column]
            if paired.sum() < 30 or not (np.ptp(left) and np.ptp(right)):
                continue
            rho = np.corrcoef(average_ranks(left), average_ranks(right))[0, 1]
            correlations[row, column] = correlations[column, row] = rho
    return correlations, counts


def plot_spearman(groups, output):
    figure, axes = plt.subplots(
        1, 2, figsize=(7.5, 4.25), sharey=True, layout="constrained",
    )
    labels = [label for _, label in NUMERIC_FIELDS]
    palette = plt.get_cmap("RdBu").with_extremes(bad="#EDF2F6")
    for panel, (axis, (values, label, color)) in enumerate(zip(axes, groups)):
        correlations, counts = pairwise_spearman(values)
        image = axis.imshow(correlations, vmin=-1, vmax=1, cmap=palette, aspect="auto")
        axis.grid(False)
        axis.set_xticks(np.arange(len(labels)), labels)
        axis.set_yticks(np.arange(len(labels)))
        if panel == 0:
            axis.set_yticklabels(labels)
        else:
            axis.tick_params(axis="y", labelleft=False)
        axis.tick_params(length=0)
        axis.set_title(label, loc="left", weight="bold", color=color)
        for (row, column), count in np.ndenumerate(counts):
            rho = correlations[row, column]
            message = f"n={count:,}" if np.isnan(rho) else f"{rho:.2f}\nn={count:,}"
            axis.text(column, row, message, ha="center", va="center", fontsize=9.2,
                      color="white" if abs(rho) > 0.63 else INK)
    figure.colorbar(image, ax=axes, orientation="horizontal", shrink=0.58,
                    aspect=40, pad=0.07, ticks=[-1, -0.5, 0, 0.5, 1],
                    label="Spearman rank correlation")
    save_figure(figure, output)


def generate_eda_figures(listings, figure_dir, *, monthly_count_label="Eligible observations"):
    groups = []
    for category, label, color in PROPERTY_TYPES:
        values = np.array([
            [numeric(listing[field]) for field, _ in NUMERIC_FIELDS]
            for listing in listings if listing["category"] == category
        ])
        groups.append((values, label, color))

    plot_monthly_coverage(listings, figure_dir / "monthly-coverage.pdf", count_label=monthly_count_label)
    plot_rent_distributions(groups, figure_dir / "rent-distributions.pdf")
    plot_area_and_rent(groups, figure_dir / "area-rent-scatter.pdf")
    plot_input_distributions(groups, figure_dir / "input-distributions.pdf")
    plot_spearman(groups, figure_dir / "numeric-spearman.pdf")
