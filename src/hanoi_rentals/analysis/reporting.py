"""Question-driven summaries, standalone figures and a report from the frozen analysis CSV."""

from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import LogFormatterMathtext, LogLocator, MaxNLocator, NullFormatter
import seaborn as sns

from hanoi_rentals.analysis.audit import (
    ROOT,
    CATEGORIES,
    SOURCES,
    LABELS,
    SEED,
    audit_summary,
    markdown_table,
)

COLORS = {"nhatot": "#2678A6", "alonhadat": "#D17C32", "phongtro123": "#398269"}
MISSING_COLS = ["area_m2", "bedrooms", "toilets", "furniture"]
ANALYSIS_MISSING_COLS = {
    "area_m2": "area_analysis_m2",
    "bedrooms": "bedrooms_analysis",
    "toilets": "toilets_analysis",
    "furniture": "furniture_analysis",
}
NUMERIC_EDA_COLS = [
    "price_month_vnd",
    "area_analysis_m2",
    "bedrooms_analysis",
    "toilets_analysis",
]
NUMERIC_EDA_LABELS = ["Rent", "Area", "Bedrooms", "WC"]
CORRELATION_MIN_PAIRS = 30
FEATURES = [
    "category",
    "district_analysis",
    "area_analysis_m2",
    "bedrooms_analysis",
    "toilets_analysis",
    "furniture",
    "source",
]


def load_analysis(root=ROOT):
    df = pd.read_csv(Path(root) / "data/analysis/listings_analysis.csv")
    for c in [
        "quality_flags",
        "exclusion_reason",
        "duplicate_group_id",
        "review_note",
        "scope_decision",
        "price_decision",
        "area_decision",
    ]:
        df[c] = df[c].fillna("")
    for c in ["include_price", "include_ppm2"]:
        if df[c].dtype != bool:
            raise ValueError(
                f"{c} must be Boolean in the analysis CSV; rerun the audit."
            )
    if not df.loc[df.include_price, "price_month_vnd"].gt(0).all():
        raise ValueError("The price set contains invalid prices.")
    if not (df.include_ppm2 <= df.include_price).all():
        raise ValueError("The price/m² set must be a subset of the price set.")
    return df


def summarize(df, keys, value="price_million"):
    return (
        df.groupby(keys, dropna=False, observed=True)[value]
        .agg(
            n="count",
            median="median",
            q1=lambda x: x.quantile(0.25),
            q3=lambda x: x.quantile(0.75),
            p90=lambda x: x.quantile(0.9),
        )
        .reset_index()
    )


def missing_summary(df):
    return (
        df.groupby(["source", "category"])[MISSING_COLS]
        .agg(lambda x: 100 * x.isna().mean())
        .round(1)
    )


def missing_comparison(df):
    """Compare original and audited fields on identical rows within each group."""
    rows = []
    for (source, category), group in df.groupby(["source", "category"]):
        for original, analysis in ANALYSIS_MISSING_COLS.items():
            missing = {}
            for stage, column in [("before", original), ("after", analysis)]:
                values = group[column]
                unknown = values.isna() | values.astype("string").str.strip().isin(
                    ["", "Unknown"]
                )
                missing[stage] = int(unknown.sum())
            rows.append(
                {
                    "source": source,
                    "category": category,
                    "field": original,
                    "analysis_field": analysis,
                    "n": len(group),
                    "before_missing_n": missing["before"],
                    "after_missing_n": missing["after"],
                    "before_known_n": len(group) - missing["before"],
                    "after_known_n": len(group) - missing["after"],
                    "before_missing_pct": round(100 * missing["before"] / len(group), 1),
                    "after_missing_pct": round(100 * missing["after"] / len(group), 1),
                }
            )
    return pd.DataFrame(rows)


def numeric_eda_groups(df):
    """Keep audited prices and observed numeric values, separately by property type."""
    price = df.loc[df.include_price]
    for category in CATEGORIES:
        group = price.loc[price.category.eq(category), NUMERIC_EDA_COLS]
        numeric = group.apply(pd.to_numeric, errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
        yield category, numeric


def numeric_eda_summary(df):
    rows = []
    for category, numeric in numeric_eda_groups(df):
        for field in NUMERIC_EDA_COLS:
            values = numeric[field].dropna()
            rows.append(
                {
                    "category": category,
                    "field": field,
                    "total_n": len(numeric),
                    "known_n": len(values),
                    "missing_n": len(numeric) - len(values),
                    "minimum": values.min(),
                    "q25": values.quantile(0.25),
                    "median": values.median(),
                    "q75": values.quantile(0.75),
                    "p99": values.quantile(0.99),
                    "maximum": values.max(),
                    "above_p99_n": int(values.gt(values.quantile(0.99)).sum()),
                }
            )
    return pd.DataFrame(rows)


def correlation_tables(df, min_pairs=CORRELATION_MIN_PAIRS):
    """Use each pair's observed cases; do not impute or pool property categories."""
    output = {}
    for category, numeric in numeric_eda_groups(df):
        observed = numeric.notna().astype("int64")
        output[category] = {
            "n_pairs": observed.T @ observed,
            "pearson": numeric.corr(method="pearson", min_periods=min_pairs),
            "spearman": numeric.corr(method="spearman", min_periods=min_pairs),
        }
    return output


def feature_coverage(df):
    rows = []
    for label, group in [
        ("ALL", df),
        *[(f"{s}/{c}", g) for (s, c), g in df.groupby(["source", "category"])],
    ]:
        for f in FEATURES:
            rows.append(
                {
                    "group": label,
                    "feature": f,
                    "n": len(group),
                    "available": group[f].notna().sum(),
                    "coverage_pct": group[f].notna().mean() * 100,
                }
            )
    return pd.DataFrame(rows)


def area_missing_comparison(df):
    x = df.assign(area_available=df.area_analysis_m2.notna())
    return summarize(x, ["source", "category", "area_available"])


def source_comparison(price):
    active = [source for source in SOURCES if price.source.eq(source).any()]
    usable = price[price.area_band.ne("Unknown") & price.district_analysis.notna()]
    keys = ["category", "district_analysis", "area_band"]
    counts = (
        usable.groupby(keys + ["source"])
        .size()
        .unstack("source", fill_value=0)
        .reindex(columns=active, fill_value=0)
    )
    counts["all_sources"] = len(active) > 1 and counts[active].gt(0).all(axis=1)
    counts["eligible"] = len(active) > 1 and counts[active].ge(10).all(axis=1)
    counts["main"] = len(active) > 1 and counts[active].ge(30).all(axis=1)
    counts["n_total"] = counts[active].sum(axis=1)
    counts = counts.reset_index()
    qualified = usable.merge(counts.loc[counts.eligible, keys], on=keys, how="inner")
    return counts, summarize(qualified, keys + ["source"]), qualified


def select_controlled(price, feature, nhatot_only=False):
    """Choose a well-covered stratum by counts alone, never by size of price difference."""
    x = price[price.area_band.ne("Unknown") & price.district_analysis.notna()].copy()
    if nhatot_only:
        x = x[x.source.eq("nhatot")]
    # Relax geography only when fully matched cells cannot support a comparison.
    for geography in [True, False]:
        keys = (
            ["category"]
            + (["district_analysis"] if geography else [])
            + ["area_band"]
            + ([] if nhatot_only else ["source"])
        )
        groups = []
        for key, g in x.groupby(keys):
            counts = g.loc[g[feature].ne("Unknown"), feature].value_counts()
            if counts.ge(10).sum() >= 2:
                groups.append((len(g), str(key), key, g))
        if groups:
            _, _, key, g = max(groups, key=lambda item: (item[0], item[1]))
            label = " / ".join(LABELS.get(str(value), str(value)) for value in key) + (
                " / nhatot" if nhatot_only else ""
            )
            if not geography:
                label += "\nExploratory: district not controlled (fully matched groups are too small)"
            return g, label
    return x.iloc[
        :0
    ], "No stratum has at least two known groups with ≥10 listings each."


def sensitivity_sets(df):
    base = df[df.include_price].copy()
    # Add unresolved scope only; price/unit errors and explicit commercial exclusions stay out.
    pending = df[df.exclusion_reason.eq("scope_pending") & df.price_month_vnd.notna()]
    trimmed = []
    thresholds = []
    for cat, g in base.groupby("category"):
        if len(g) >= 30:
            lo, hi = g.price_month_vnd.quantile([0.01, 0.99])
            keep = g.price_month_vnd.between(lo, hi)
            trimmed.append(g[keep])
            thresholds.append(
                {
                    "category": cat,
                    "p01_vnd": lo,
                    "p99_vnd": hi,
                    "removed": (~keep).sum(),
                }
            )
        else:
            trimmed.append(g)
    # One representative per candidate group is a sensitivity scenario, not a claim of true deduplication.
    candidates = base.sort_values("listing_id").drop_duplicates("split_group")
    sets = {
        "base": base,
        "plus_pending_scope": pd.concat([base, pending]),
        "one_per_candidate_group": candidates,
        "trim_p01_p99": pd.concat(trimmed) if trimmed else base,
        "nhatot_only": base[base.source.eq("nhatot")],
        "alonhadat_only": base[base.source.eq("alonhadat")],
    }
    rows = []
    districts = []
    for scenario, g in sets.items():
        for cat, group in g.groupby("category"):
            pair = group.dropna(subset=["area_analysis_m2", "price_month_vnd"])
            corr = (
                pair.area_analysis_m2.corr(pair.price_month_vnd, method="spearman")
                if len(pair) >= 10
                else np.nan
            )
            rows.append(
                {
                    "scenario": scenario,
                    "category": cat,
                    "n": len(group),
                    "median": group.price_million.median(),
                    "q1": group.price_million.quantile(0.25),
                    "q3": group.price_million.quantile(0.75),
                    "area_pairs": len(pair),
                    "spearman": corr,
                }
            )
        t = summarize(g, ["category", "district_analysis"])
        t["scenario"] = scenario
        districts.append(t)
    out = pd.DataFrame(rows)
    reference = out[out.scenario.eq("base")].set_index("category")["median"]
    out["median_change_pct"] = (out["median"] / out.category.map(reference) - 1) * 100
    return out, pd.DataFrame(thresholds), pd.concat(districts, ignore_index=True), sets


def proposed_split_coverage(price):
    """Feasibility only; this snapshot has already been inspected and is not an untouched test."""
    groups = sorted(price.split_group.unique())
    rng = np.random.default_rng(SEED)
    rng.shuffle(groups)
    n_test = max(1, round(0.2 * len(groups))) if len(groups) > 1 else 0
    test_groups = set(groups[:n_test])
    x = price.assign(
        proposed_partition=np.where(
            price.split_group.isin(test_groups), "test_candidate", "train_candidate"
        )
    )
    assert set(
        x.loc[x.proposed_partition.eq("test_candidate"), "split_group"]
    ).isdisjoint(x.loc[x.proposed_partition.eq("train_candidate"), "split_group"])
    return (
        x.groupby(["proposed_partition", "source", "category"])
        .agg(n=("listing_id", "size"), groups=("split_group", "nunique"))
        .reset_index()
    )


def setup():
    sns.set_theme(style="whitegrid", font="DejaVu Sans", context="notebook")
    plt.rcParams.update(
        {"axes.spines.top": False, "axes.spines.right": False, "savefig.dpi": 160}
    )


def save(fig, name, note, root):
    fig.text(0.01, 0.01, note, fontsize=9, va="bottom", wrap=True)
    fig.tight_layout(rect=(0, 0.08, 1, 0.96))
    dest = Path(root) / "reports/figures"
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / f"{name}.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def plot_composition(df, root):
    fig, ax = plt.subplots(
        1, 2, figsize=(15, 7), gridspec_kw={"width_ratios": [1, 1.5]}
    )
    pd.crosstab(df.category, df.source).reindex(
        index=CATEGORIES, columns=SOURCES, fill_value=0
    ).rename(index=LABELS).plot.bar(ax=ax[0], color=[COLORS[s] for s in SOURCES], rot=0)
    ax[0].set(
        xlabel="",
        ylabel="Listings",
        title=f"Source × property-type composition (n={len(df):,})",
    )
    for container in ax[0].containers:
        ax[0].bar_label(container, fontsize=9)
    df.district_analysis.fillna("Unknown").value_counts().sort_index().plot.barh(
        ax=ax[1], color="#467B74"
    )
    ax[1].set(
        xlabel="Listings", ylabel="", title="District coverage — full input dataset"
    )
    return save(
        fig,
        "01_composition",
        "Collected listing counts, not market shares or total market supply.",
        root,
    )


def plot_missing(df, root):
    table = missing_summary(df)
    table.index = [f"{s} / {LABELS[c]}" for s, c in table.index]
    fig, ax = plt.subplots(figsize=(11, 5))
    sns.heatmap(
        table,
        annot=True,
        fmt=".1f",
        vmin=0,
        vmax=100,
        cmap="YlOrBr",
        ax=ax,
        cbar_kws={"label": "% missing"},
    )
    ax.set(
        title=f"Original-field missingness by source × property type (n={len(df):,})",
        ylabel="",
    )
    return save(
        fig,
        "02_missingness",
        "Missingness is calculated within each group; missing values are not replaced with zero.",
        root,
    )


def plot_missing_comparison(df, root):
    comparison = missing_comparison(df)
    destination = Path(root) / "reports/tables/missingness_before_after.csv"
    destination.parent.mkdir(parents=True, exist_ok=True)
    comparison.to_csv(destination, index=False)
    fig, axes = plt.subplots(1, 2, figsize=(21, 7))
    for stage, ax, title in [
        ("before", axes[0], "Before audit — original fields"),
        ("after", axes[1], "After audit — analysis fields"),
    ]:
        values = comparison.pivot(
            index=["source", "category"],
            columns="field",
            values=f"{stage}_missing_pct",
        ).reindex(columns=MISSING_COLS)
        values.index = [
            f"{source} / {LABELS[category]}" for source, category in values.index
        ]
        if stage == "after":
            values = values.rename(columns=ANALYSIS_MISSING_COLS)
        sns.heatmap(
            values,
            annot=True,
            fmt=".1f",
            vmin=0,
            vmax=100,
            cmap="YlOrBr",
            ax=ax,
            cbar_kws={"label": "% missing / unknown"},
        )
        ax.set(title=title, xlabel="", ylabel="")
        ax.tick_params(axis="x", labelrotation=25, labelsize=10)
        for label in ax.get_xticklabels():
            label.set_horizontalalignment("right")
    fig.suptitle(
        f"Missing or unknown information — same {len(df):,} listings", fontsize=16
    )
    return save(
        fig,
        "02b_missingness_before_after",
        "Same rows in both panels; before median imputation. Unknown furnishing remains missing.\n"
        "Audit can recover title evidence or reject unreliable source values.",
        root,
    )


def plot_distributions(price, value, name, xlabel, root):
    fig, axes = plt.subplots(1, len(CATEGORIES), figsize=(12, 4.8))
    for cat, ax in zip(CATEGORIES, axes):
        g = price.loc[price.category.eq(cat)].dropna(subset=[value])
        for source in SOURCES:
            x = g.loc[g.source.eq(source), value]
            if len(x):
                sns.ecdfplot(
                    x=x, ax=ax, color=COLORS[source], label=f"{source} (n={len(x)})"
                )
        ax.set_xscale("log")
        ax.set(
            title=f"{LABELS[cat]} · n={len(g)}",
            xlabel=xlabel,
            ylabel="Cumulative proportion",
        )
        ax.legend(fontsize=8)
    return save(
        fig,
        name,
        "Eligible residential price set; missing axis values excluded separately. Log scale; distribution tails retained.",
        root,
    )


def plot_district(price, ppm, root):
    g = price[price.include_ppm2].copy() if ppm else price.copy()
    value = "price_per_m2" if ppm else "price_million"
    if ppm:
        g[value] = g[value] / 1000
    cats = ["can_ho_chung_cu", "nha_tro"] if ppm else CATEGORIES
    fig, axes = plt.subplots(1, len(cats), figsize=(6 * len(cats), 7), squeeze=False)
    for cat, ax in zip(cats, axes[0]):
        t = summarize(
            g[g.category.eq(cat) & g.district_analysis.notna()],
            ["district_analysis"],
            value,
        ).sort_values("district_analysis")
        labels = []
        for i, row in enumerate(t.itertuples()):
            labels.append(f"{row.district_analysis} (n={row.n})")
            if row.n < 10:
                continue
            color = "#2678A6" if row.n >= 30 else "#999999"
            ax.plot([row.q1, row.q3], [i, i], color=color, linewidth=2)
            ax.scatter(row.median, i, color=color, s=35)
        ax.set_yticks(range(len(t)), labels, fontsize=9)
        ax.set(
            title=LABELS[cat],
            xlabel="Thousand VND/m²/month" if ppm else "Million VND/month",
        )
        ax.invert_yaxis()
    return save(
        fig,
        "06_ppm2_district" if ppm else "05_price_district",
        "Median and Q1–Q3, not a CI. Blue: n≥30; gray: 10–29; n<10: counts only. Area/source composition is not controlled.",
        root,
    )


def plot_area_price(price, root):
    fig, axes = plt.subplots(1, len(CATEGORIES), figsize=(12, 5))
    for cat, ax in zip(CATEGORIES, axes):
        g = price[price.category.eq(cat)].dropna(
            subset=["area_analysis_m2", "price_million"]
        )
        for source, s in g.groupby("source"):
            ax.scatter(
                s.area_analysis_m2,
                s.price_million,
                s=16,
                alpha=0.4,
                color=COLORS[source],
                label=f"{source} (n={len(s)})",
            )
        ax.set(
            xscale="log",
            yscale="log",
            xlabel="Area (m², log)",
            ylabel="Million VND/month (log)",
            title=f"{LABELS[cat]} · n={len(g)}",
        )
        ax.legend(fontsize=8)
    return save(
        fig,
        "07_area_price",
        "Price set with usable area. Houses: exploratory because area definitions differ; no causal interpretation.",
        root,
    )


def plot_controlled(price, feature, name, root, furniture=False):
    g, label = select_controlled(price, feature, nhatot_only=furniture)
    fig, ax = plt.subplots(figsize=(11, 5))
    if len(g):
        order = sorted(g[feature].unique())
        counts = g[feature].value_counts()
        plot_data = g[g[feature].map(counts).ge(10)]
        sns.boxplot(
            data=plot_data,
            x=feature,
            y="price_million",
            order=order,
            color="#81B5B0",
            ax=ax,
        )
        ax.set_xticks(range(len(order)), [f"{x}\nn={counts[x]}" for x in order])
        ax.set(
            xlabel="Furnishing" if furniture else "Bedrooms",
            ylabel="Million VND/month",
            title=label,
        )
    else:
        ax.text(0.5, 0.5, label, ha="center", va="center", transform=ax.transAxes)
        ax.set_axis_off()
    return save(
        fig,
        name,
        "Stratum selected by sample size, not price differences. Controls shown in title; n<10: counts only; 10–29: exploratory.",
        root,
    )


def plot_sources(price, root):
    counts, _, matched = source_comparison(price)
    keys = ["category", "district_analysis", "area_band"]
    selected = (
        counts[counts.eligible]
        .sort_values(["n_total", *keys], ascending=[False, True, True, True])
        .head(4)
    )
    nplots = max(1, len(selected))
    fig, axes = plt.subplots(1, nplots, figsize=(5 * nplots, 5), squeeze=False)
    if selected.empty:
        axes[0, 0].text(
            0.5, 0.5, "No eligible groups with ≥10 listings per source.", ha="center"
        )
    for (_, row), ax in zip(selected.iterrows(), axes[0]):
        m = np.ones(len(matched), dtype=bool)
        for key in keys:
            m &= matched[key].eq(row[key]).to_numpy()
        g = matched[m]
        for source, s in g.groupby("source"):
            sns.ecdfplot(
                data=s,
                x="price_million",
                label=f"{source} n={len(s)}",
                color=COLORS[source],
                ax=ax,
            )
        ax.set(
            title=f"{LABELS[row.category]} / {row.district_analysis}\n{row.area_band} m²",
            xlabel="Million VND/month",
            ylabel="Cumulative proportion",
        )
        ax.legend(fontsize=8)
    return save(
        fig,
        "10_source_comparison",
        "Largest strata within category + district + area band. Each source has ≥10 listings; residual property differences remain.",
        root,
    )


def plot_price_histograms(df, root):
    summary = numeric_eda_summary(df)
    destination = Path(root) / "reports/tables/numeric_eda_summary.csv"
    destination.parent.mkdir(parents=True, exist_ok=True)
    summary.to_csv(destination, index=False)
    fig, axes = plt.subplots(2, 3, figsize=(17, 8.5))
    for row, (category, numeric) in enumerate(numeric_eda_groups(df)):
        values = numeric.price_month_vnd.dropna() / 1e6
        if values.empty:
            for ax in axes[row]:
                ax.text(0.5, 0.5, "No observed prices", ha="center", transform=ax.transAxes)
            continue
        color = "#2678A6" if category == CATEGORIES[0] else "#398269"
        limit = values.quantile(0.99)
        zoom = values.loc[values.le(limit)]
        axes[row, 0].hist(values, bins=60, color=color, edgecolor="white")
        axes[row, 0].set(
            title=f"{LABELS[category]} — all {len(values):,} prices",
            xlabel="Million VND/month (full range)",
            ylabel="Listings",
        )
        axes[row, 1].hist(
            zoom, bins=np.linspace(0, limit, 36), color=color, edgecolor="white"
        )
        axes[row, 1].axvline(
            values.median(), color="#222222", linestyle="--",
            label=f"Median = {values.median():g} million",
        )
        axes[row, 1].set(
            title=f"Zoom ≤ P99 ({limit:g}m) — {len(zoom):,} shown; {len(values)-len(zoom)} above",
            xlabel="Million VND/month (linear zoom)",
            ylabel="Listings",
            xlim=(0, limit),
        )
        axes[row, 1].legend(fontsize=8)
        sns.boxplot(
            x=values, ax=axes[row, 2], color=color, showfliers=True,
            flierprops={"markersize": 3, "alpha": 0.35},
        )
        axes[row, 2].set(
            title=f"All {len(values):,} prices — boxplot",
            xscale="log", xlabel="Million VND/month (log)", ylabel="",
        )
    return save(
        fig, "11_price_histogram_boxplot",
        "Left and boxplot retain all eligible prices. Middle only zooms to P99; no rows are deleted from the data.\n"
        "Box: median and Q25–Q75; dots outside whiskers are not automatically data errors.",
        root,
    )


def plot_numeric_distributions(df, root):
    fig, axes = plt.subplots(3, 2, figsize=(12, 10))
    fields = ["area_analysis_m2", "bedrooms_analysis", "toilets_analysis"]
    labels = ["Usable area (m²)", "Separate bedrooms (0 = studio)", "Bathrooms / WC"]
    for column, (category, numeric) in enumerate(numeric_eda_groups(df)):
        color = "#2678A6" if column == 0 else "#398269"
        for row, (field, label) in enumerate(zip(fields, labels)):
            values = numeric[field].dropna()
            ax = axes[row, column]
            if values.empty:
                ax.text(0.5, 0.5, "No observed values", ha="center", transform=ax.transAxes)
            elif field == "area_analysis_m2":
                ax.hist(values, bins=40, color=color, edgecolor="white")
            else:
                counts = values.value_counts().sort_index()
                bars = ax.bar(counts.index, counts.values, color=color)
                ax.bar_label(bars, fontsize=9, padding=2)
                ax.set_xticks(counts.index)
                ax.margins(y=0.2)
            ax.set(
                title=f"{LABELS[category]} — known {len(values):,}/{len(numeric):,}",
                xlabel=label, ylabel="Listings",
            )
    return save(
        fig, "12_numeric_distributions",
        "Audited fields in the eligible monthly-price set. Unknown values omitted separately for each panel.\n"
        "Missing bedrooms are not converted to studio; missing WC values are not filled with zero.",
        root,
    )


def plot_numeric_correlations(df, root):
    tables = correlation_tables(df)
    destination = Path(root) / "reports/tables"
    destination.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(2, 3, figsize=(16, 10))
    max_n = max(int(values["n_pairs"].to_numpy().max()) for values in tables.values())
    for row, category in enumerate(CATEGORIES):
        for column, method in enumerate(["pearson", "spearman", "n_pairs"]):
            values = tables[category][method]
            values.to_csv(destination / f"correlation_{category}_{method}.csv")
            display = values.copy()
            display.index = NUMERIC_EDA_LABELS
            display.columns = NUMERIC_EDA_LABELS
            ax = axes[row, column]
            if method == "n_pairs":
                sns.heatmap(
                    display, annot=True, fmt="d", vmin=0, vmax=max_n,
                    cmap="Blues", ax=ax, cbar_kws={"label": "Observed pairs"},
                )
            else:
                ax.set_facecolor("#eeeeee")
                sns.heatmap(
                    display, annot=True, fmt=".2f", vmin=-1, vmax=1, center=0,
                    cmap="coolwarm", mask=display.isna(), ax=ax,
                )
                for y, x in np.argwhere(display.isna().to_numpy()):
                    ax.text(x + 0.5, y + 0.5, "—", ha="center", va="center", color="#555555")
            ax.set(title=f"{LABELS[category]} — {method.replace('_', ' ').title()}")
    return save(
        fig, "13_numeric_correlations",
        f"Each cell uses its own observed pairs in the eligible price set, separately by category; no imputation.\n"
        f"—: fewer than {CORRELATION_MIN_PAIRS} pairs or no variation. Correlation is not causation or model accuracy.",
        root,
    )


def plot_numeric_pairs(df, root):
    outputs = []
    labels = ["Rent (million VND, log)", "Area (m², log)", "Bedrooms", "WC"]
    for category, numeric in numeric_eda_groups(df):
        data = numeric.copy()
        data["price_month_vnd"] = data.price_month_vnd / 1e6
        fig, axes = plt.subplots(4, 4, figsize=(12, 12))
        for row, yfield in enumerate(NUMERIC_EDA_COLS):
            for column, xfield in enumerate(NUMERIC_EDA_COLS):
                ax = axes[row, column]
                logarithmic_x = column < 2
                if row == column:
                    values = data[xfield].dropna()
                    if len(values):
                        if logarithmic_x and values.max() > values.min():
                            bins = np.geomspace(values.min(), values.max(), 26)
                        elif not logarithmic_x:
                            bins = np.arange(values.min() - 0.5, values.max() + 1.5)
                        else:
                            bins = 1
                        ax.hist(values, bins=bins, color="#467B74")
                    ax.text(0.04, 0.92, f"n={len(values)}", transform=ax.transAxes, fontsize=8)
                else:
                    pair = data[[xfield, yfield]].dropna()
                    if len(pair) >= CORRELATION_MIN_PAIRS:
                        ax.scatter(pair[xfield], pair[yfield], s=7, alpha=0.22, color="#75618c")
                        ax.text(0.04, 0.92, f"n={len(pair)}", transform=ax.transAxes, fontsize=8)
                    else:
                        ax.text(0.5, 0.5, f"n={len(pair)}\nBelow {CORRELATION_MIN_PAIRS} pairs",
                                ha="center", va="center", transform=ax.transAxes, fontsize=9)
                    if row < 2:
                        ax.set_yscale("log")
                        ax.yaxis.set_major_locator(LogLocator(base=10, numticks=4))
                        ax.yaxis.set_major_formatter(LogFormatterMathtext())
                        ax.yaxis.set_minor_formatter(NullFormatter())
                    else:
                        ax.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=4))
                if logarithmic_x:
                    ax.set_xscale("log")
                    ax.xaxis.set_major_locator(LogLocator(base=10, numticks=4))
                    ax.xaxis.set_major_formatter(LogFormatterMathtext())
                    ax.xaxis.set_minor_formatter(NullFormatter())
                else:
                    ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=4))
                if row == 3:
                    ax.set_xlabel(labels[column], fontsize=9)
                if column == 0:
                    ax.set_ylabel(
                        labels[row] + ("\n(diagonal: listings)" if row == 0 else ""),
                        fontsize=9,
                    )
                ax.tick_params(labelsize=8)
        fig.suptitle(f"{LABELS[category]} — pairwise observed numeric relationships", fontsize=15)
        name = "14_numeric_pairs_apartments" if category == CATEGORIES[0] else "15_numeric_pairs_rooms"
        outputs.append(save(
            fig, name,
            "Columns are X, rows are Y; diagonal panels show each variable's distribution. Each panel uses its own observed cases.\n"
            f"Rent and area use log axes; bedrooms/WC keep zero where known. Below {CORRELATION_MIN_PAIRS} pairs: counts only.",
            root,
        ))
    return outputs


def generate_figures(df, root=ROOT):
    setup()
    price = df[df.include_price]
    return [
        plot_composition(df, root),
        plot_missing(df, root),
        plot_missing_comparison(df, root),
        plot_distributions(
            price,
            "price_million",
            "03_price_distribution",
            "Million VND/month (log)",
            root,
        ),
        plot_distributions(
            price, "area_analysis_m2", "04_area_distribution", "Area in m² (log)", root
        ),
        plot_district(price, False, root),
        plot_district(price, True, root),
        plot_area_price(price, root),
        plot_controlled(price, "bedroom_group", "08_bedrooms_price", root),
        plot_controlled(
            price, "furniture_analysis", "09_furniture_price", root, furniture=True
        ),
        plot_sources(price, root),
        plot_price_histograms(df, root),
        plot_numeric_distributions(df, root),
        plot_numeric_correlations(df, root),
        *plot_numeric_pairs(df, root),
    ]


def write_report(df, figures, root=ROOT):
    price = df[df.include_price].copy()
    counts, source_stats, matched = source_comparison(price)
    sens, thresholds, district_sens, sets = sensitivity_sets(df)
    category_stats = summarize(price, ["category"])
    ppm_stats = summarize(df[df.include_ppm2], ["category"], "price_per_m2")
    cover = feature_coverage(price)
    grouped = (
        price.groupby(["source", "category"])
        .agg(
            n=("listing_id", "size"), independent_candidates=("split_group", "nunique")
        )
        .reset_index()
    )
    body = [
        "# EDA — Asking rents in the Hanoi listing sample",
        "Generated from `data/analysis/listings_analysis.csv`. This analysis includes apartments and rental rooms only. The observation unit is a listing, not a transaction or a verified unique property. These findings describe an inspected snapshot, not performance on an untouched holdout. Original listing text, source category codes and place names are preserved.",
        "## 1. Data and scope",
        f"Input: {len(df):,} listings. Posting dates: {df.posted_date.min()} to {df.posted_date.max()}. `scraped_at`: {', '.join(sorted(df.scraped_at.unique()))}; this records parser execution, not a verified collection date.",
        markdown_table(audit_summary(df)),
        "Excluded rows remain in the analysis dataset. The review queue stores flags, decisions and evidence. Codex reviewed titles and CSV fields only; source websites were not verified. Unresolved scope/price cases are excluded from the main price set; unresolved area alone removes area from the relevant calculations. Percentile flags do not automatically exclude a listing.",
        markdown_table(
            df.groupby(["source", "category"])
            .agg(
                input_n=("listing_id", "size"),
                price_n=("include_price", "sum"),
                ppm2_n=("include_ppm2", "sum"),
            )
            .reset_index()
        ),
        "## 2. Key findings",
    ]
    composition = pd.crosstab(df.source, df.category).reindex(
        columns=CATEGORIES, fill_value=0
    )
    shares = composition.div(composition.sum(axis=1), axis=0) * 100
    room_shares = ", ".join(
        f"{source} ({share:.1f}%)" for source, share in shares["nha_tro"].items()
    )
    body += [
        f"**1. Sample composition differs between sources.** Rental room shares by source are {room_shares}. An aggregate price comparison cannot separate this composition difference. See Figure 01."
    ]
    rawmissing = df.groupby("source").area_m2.agg(lambda x: x.isna().mean() * 100)
    missing_shares = ", ".join(
        f"{source} ({share:.1f}%)" for source, share in rawmissing.items()
    )
    body += [
        f"**2. Area availability differs between sources.** Original area missingness by source is {missing_shares}. The price/m² set contains {df.include_ppm2.sum():,} apartment and room listings with usable area; it does not represent the entire price set. See Figure 02 and the area-availability comparison below."
    ]
    lines = [
        f"{LABELS[r.category]}: {r.median:.2f} million VND/month, Q1–Q3 {r.q1:.2f}–{r.q3:.2f}, n={r.n}"
        for r in category_stats.itertuples()
    ]
    body += [
        "**3. Asking rents differ by property type.** "
        + "; ".join(lines)
        + ". These are asking rents in the filtered sample, not transaction prices. See Figure 03.",
        markdown_table(category_stats),
    ]
    district_example = summarize(
        price[price.category.eq("can_ho_chung_cu")], ["district_analysis"]
    )
    district_example = (
        district_example[district_example.n.ge(30)]
        .sort_values(["n", "district_analysis"], ascending=[False, True])
        .head(2)
    )
    body += [
        "**4. District comparisons should stay within the same property type.** The two largest apartment groups meeting n≥30 are shown below, selected by sample size rather than price. Read median differences alongside Q1–Q3. Area and source composition still differ, so the gap cannot be attributed to location alone. This is not a market-wide ranking. See Figure 05.",
        markdown_table(district_example),
    ]
    body += [
        "**5. The area–price relationship depends on property type.** The table uses valid price/area pairs; missing area may bias the subset. See Figure 07.",
        markdown_table(
            sens[sens.scenario.eq("base")][["category", "area_pairs", "spearman"]]
        ),
    ]
    qualified_n = int(counts.eligible.sum())
    body += [
        f"**6. Matched source comparisons have limited coverage.** There are {len(counts)} strata with usable area and district, {int(counts.all_sources.sum())} with all represented sources, {qualified_n} with ≥10 listings per source, and {int(counts.main.sum())} with ≥30 per source. The ≥10 groups cover {len(matched)}/{len(price)} listings in the price set; the remainder are outside this comparison. See Figure 10."
    ]
    if qualified_n:
        top = (
            counts[counts.eligible]
            .sort_values(
                ["n_total", "category", "district_analysis", "area_band"],
                ascending=[False, True, True, True],
            )
            .iloc[0]
        )
        t = source_stats[
            (source_stats.category.eq(top.category))
            & source_stats.district_analysis.eq(top.district_analysis)
            & source_stats.area_band.eq(top.area_band)
        ]
        body += [
            f"Largest matched group, selected by n: **{LABELS[top.category]} / {top.district_analysis} / {top.area_band} m²**. Median rents are shown by source. Furnishing, location and posting practices may still differ within the matched group.",
            markdown_table(t),
        ]
    furniture, stratum = select_controlled(price, "furniture_analysis", True)
    if len(furniture):
        body += [
            f"**7. Furnishing comparisons require overlapping groups.** Stratum: {stratum}, n={len(furniture)}. Unknown is kept separate; property quality is not fully controlled. See Figure 09.",
            markdown_table(summarize(furniture, ["furniture_analysis"])),
        ]
    else:
        body += [
            "**7. Furnishing comparisons lack enough observations even after relaxing district matching, with ≥10 listings per known level.** Do not infer a furnishing premium from pooled data. Figure 09 records this limitation."
        ]
    basic_sens = sens[
        sens.scenario.isin(
            ["plus_pending_scope", "one_per_candidate_group", "trim_p01_p99"]
        )
    ]
    max_change = basic_sens.median_change_pct.abs().max() if len(basic_sens) else 0
    body += [
        f"**8. Stability depends on sample-selection decisions.** Across adding unresolved-scope listings, keeping one listing per candidate duplicate group, and trimming P1/P99, the largest absolute change in a category median is {max_change:.1f}%. Details follow. Stable medians do not guarantee stable distributions or district-level findings."
    ]
    body += [
        "## 3. Missingness and secondary metrics",
        "Original-field missingness by source × property type (%):",
        markdown_table(missing_summary(df).reset_index()),
        "Price-set comparison by audited area availability (million VND/month). This describes sample differences, not the missingness mechanism:",
        markdown_table(area_missing_comparison(price)),
        "Apartment/room asking rent per m² (VND/m²/month):",
        markdown_table(ppm_stats),
        "## 4. Sensitivity analysis",
        "Each scenario changes one decision. `one_per_candidate_group` retains the smallest listing ID in each candidate group; it does not establish complete deduplication. `plus_pending_scope` adds only unresolved-scope listings with valid prices, not price errors or confirmed out-of-scope commercial listings.",
        markdown_table(sens),
        "Monthly-rent P1/P99 thresholds in the main set, VND:",
        markdown_table(thresholds),
    ]
    district_base = district_sens[district_sens.scenario.eq("base")][
        ["category", "district_analysis", "n", "median"]
    ].rename(columns={"n": "base_n", "median": "base_median"})
    comparisons = district_sens.merge(
        district_base, on=["category", "district_analysis"]
    )
    comparisons = comparisons[
        comparisons.n.ge(30)
        & comparisons.base_n.ge(30)
        & comparisons.scenario.isin(
            ["plus_pending_scope", "one_per_candidate_group", "trim_p01_p99"]
        )
    ].copy()
    comparisons["change_pct"] = (
        comparisons["median"] / comparisons.base_median - 1
    ) * 100
    body += [
        "Relative district comparisons within category, restricted to cells with ≥30 listings in both base and scenario. Area/source composition is not controlled:",
        markdown_table(
            comparisons[
                [
                    "scenario",
                    "category",
                    "district_analysis",
                    "base_n",
                    "n",
                    "base_median",
                    "median",
                    "change_pct",
                ]
            ]
        ),
    ]
    body += [
        "## 5. Modeling inputs and evaluation protocol",
        "- **Target:** `price_month_vnd`. Consider a log target during validation; convert predictions back to VND/month for evaluation. Do not choose using the test set.",
        "- **Proposed core features:** category, district_analysis and area_analysis_m2, with an area-missing indicator. Bedrooms are optional after coverage checks. Leave toilets out of the baseline because of extensive missingness. Keep Unknown furnishing and compare models with/without furnishing. Use source diagnostically and compare models with/without source.",
        "- **Leakage:** exclude all price fields and transformations from predictors: price_vnd, price_raw, price_million, price_per_m2 and log_price when not used as the target. Exclude title from the baseline; URL/ID are identifiers only. Price-dependent audit/review flags are not predictors either.",
        "- **Missing values:** no EDA imputation. During modeling, use Unknown for categorical features and fit numeric imputation/missing indicators only on training data. Missing rooms/bathrooms do not mean zero.",
        "- **Split:** keep the frozen benchmark IDs outside development and quarantine new peers in their candidate-duplicate groups. Grouped CV uses seed=42. Title matching may miss reworded reposts and cross-source duplicates.",
        "- **Baseline:** training-set median by category, falling back to the overall training median. Primary metric: MAE in VND/month; secondary: RMSE, with source/category breakdowns. Do not trim test-target tails to improve scores.",
        "- **Final evaluation:** the entire snapshot has been explored; prefer a new unseen snapshot for final evaluation. Holding out one source is an additional transfer check requiring sufficient feature overlap.",
        "Feature coverage in the price set (%):",
        markdown_table(cover[cover.group.eq("ALL")]),
        "Coverage by source/category (%):",
        markdown_table(
            cover.pivot(
                index="group", columns="feature", values="coverage_pct"
            ).reset_index()
        ),
        "Listing counts and candidate independent groups:",
        markdown_table(grouped),
        "The modeling report records the final development and fixed-benchmark counts after quarantining duplicate peers. No hypothetical random split is used as the deployment benchmark.",
        "## 6. Limitations and unresolved checks",
        f"- {df.review_status.eq('pending').sum()} listings have pending scope/price/area decisions and are excluded from the corresponding calculations; see review_queue.csv. The normal label does not mean verified residential use.",
        f"- {df.quality_flags.str.contains('bedrooms_unit_ambiguous').sum()} listings have invalid bedroom counts or counts that may describe entire buildings; bedrooms_analysis is missing rather than guessed.",
        "- The main scope is whole residential units/rooms, not shared beds or per-person rents. Listings with unclear total room rent remain pending; shared floor area is not automatically used to compute price/m².",
        "- Addresses have not been reconciled across administrative versions. No ward maps or temporal trends are produced.",
        "- Raw/interim data are unavailable for recovering records excluded by the earlier pipeline. CSV-only review can miss errors. Do not generalize to the whole market or infer causality.",
        "## 7. Figures",
    ]
    for path in figures:
        body += [f"### {path.stem}", f"![{path.stem}](figures/{path.name})"]
    text = "\n\n".join(body) + "\n"
    path = Path(root) / "reports/eda_report.md"
    path.write_text(text, encoding="utf-8")
    return path
