"""Compare the report's exploratory analysis on eligible and scored observations."""

from itertools import combinations_with_replacement
from pathlib import Path
import sys
from unittest.mock import patch

import numpy as np
import pandas as pd


OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
sys.path.insert(0, str(ROOT / "report"))
import generate_figures as report_figures
import eda_figures
from eda_figures import NUMERIC_FIELDS, PROPERTY_TYPES, pairwise_spearman


BENCHMARK = ROOT / ".work" / "temporal-same-period-extended"
RECOVERY = report_figures.RECOVERY
PRICE, AREA, BEDROOMS, BATHROOMS = (field for field, _ in NUMERIC_FIELDS)
CATEGORIES = [category for category, _, _ in PROPERTY_TYPES]
RENT_QUANTILES = {"p25": 0.25, "median": 0.50, "p75": 0.75, "p95": 0.95, "p99": 0.99}


def load_samples():
    eligible = pd.read_csv(RECOVERY / "training_model_inputs.csv.gz", keep_default_na=False)
    recovered = pd.read_csv(
        RECOVERY / "reconstructed_training_population.csv.gz",
        usecols=["observation_id", "source"], keep_default_na=False,
    )
    eligible = eligible.merge(recovered, on="observation_id", validate="one_to_one")
    assert len(eligible) == len(recovered) == 13_354
    eligible["period"] = eligible["valuation_date"].str[:7]

    coverage = pd.read_csv(BENCHMARK / "period_coverage.csv")
    months = coverage.loc[coverage.grain.eq("month") & coverage.status.eq("both_types"), "period"]
    assigned = pd.read_csv(BENCHMARK / "validation_assignments.csv")
    assigned = assigned.loc[assigned.period.isin(months)]
    assert len(assigned) == 9_880 and assigned.observation_id.is_unique
    assert len(assigned[["period", "fold"]].drop_duplicates()) == 35
    assert assigned.period.nunique() == 9

    keys = ["observation_id", "property_id", "split_group", "category", "valuation_date", "period", PRICE]
    scored = eligible.loc[eligible.observation_id.isin(assigned.observation_id)].copy()
    pd.testing.assert_frame_equal(
        scored[keys].sort_values("observation_id").reset_index(drop=True),
        assigned[keys].sort_values("observation_id").reset_index(drop=True),
    )
    representatives = eligible.sort_values(["valuation_date", "observation_id"]).drop_duplicates(
        ["period", "split_group"]
    )
    assert len(representatives) == 9_899
    assert set(representatives.loc[representatives.period.isin(months), "observation_id"]) == set(scored.observation_id)
    return eligible, scored


def rent_summary(rents):
    millions = rents / 1e6
    quantiles = {name: millions.quantile(level) for name, level in RENT_QUANTILES.items()}
    return {"n": len(rents), **quantiles, "above_p99": int(millions.gt(quantiles["p99"]).sum())}


def chapter_tables(listings):
    data = listings.copy()
    for field, _ in NUMERIC_FIELDS:
        data[field] = pd.to_numeric(data[field], errors="coerce")
    data[AREA] = data[AREA].where(data[AREA].gt(0))
    assert data[PRICE].notna().all()

    periods = pd.period_range("2025-11", "2026-11", freq="M").astype(str)
    time = data.groupby("period").size().reindex(periods, fill_value=0).rename("n").rename_axis("period").reset_index()
    time["share"] = time.n / len(data)
    sources = data.groupby(["source", "category"], as_index=False).size().rename(columns={"size": "n"})
    sources["share_within_source"] = sources.n / sources.groupby("source").n.transform("sum")
    prices = [{"category": category, **rent_summary(group[PRICE])} for category, group in data.groupby("category")]
    districts = []
    named = data.loc[data["district_analysis"].str.strip().str.casefold().map(lambda value: value not in ("", "unknown"))]
    for district, group in named.groupby("district_analysis"):
        counts = group.category.value_counts()
        supported = all(counts.get(category, 0) >= 30 for category in CATEGORIES)
        for category, subset in group.groupby("category"):
            districts.append({
                "district": district, "category": category, "shown_at_30_per_type": supported,
                "total_in_district": len(group), **rent_summary(subset[PRICE]),
            })

    area_rent, fields, distributions, correlations = [], [], [], []
    for category, group in data.groupby("category"):
        values = group[[field for field, _ in NUMERIC_FIELDS]].to_numpy(dtype=float)
        coefficients, counts = pairwise_spearman(values)
        known = group[AREA].notna()
        area_rent.append({
            "category": category, "area_known_n": int(known.sum()), "area_missing_n": int((~known).sum()),
            "area_missing_share": float((~known).mean()), "rho": coefficients[0, 1],
            "median_rent_million_if_known": group.loc[known, PRICE].median() / 1e6,
            "median_rent_million_if_missing": group.loc[~known, PRICE].median() / 1e6,
            "missing_area_nhatot_n": int((~known & group.source.eq("nhatot")).sum()),
        })
        for field in [AREA, BEDROOMS, BATHROOMS, "furniture_analysis", "ward_key", "project_id"]:
            if field in (AREA, BEDROOMS, BATHROOMS):
                observed = group[field].dropna()
                field_median = observed.median()
            else:
                observed = group.loc[~group[field].str.casefold().isin(["unknown", ""]), field]
                field_median = np.nan
            fields.append({
                "category": category, "field": field, "n": len(group), "known_n": len(observed),
                "missing_n": len(group) - len(observed), "missing_share": 1 - len(observed) / len(group),
                "known_median": field_median,
            })
            if field == AREA:
                edges = np.geomspace(5, 700, 20)
                entries = [
                    (f"[{start:.8f}, {end:.8f}{']' if index == len(edges) - 2 else ')'}", int(count))
                    for index, (start, end, count) in enumerate(zip(edges[:-1], edges[1:], np.histogram(observed, bins=edges)[0]))
                ]
            elif field in (BEDROOMS, BATHROOMS, "furniture_analysis"):
                entries = observed.value_counts().sort_index().items()
            else:
                continue
            distributions.extend(
                {"category": category, "field": field, "level": level, "n": n, "share_of_known": n / len(observed)}
                for level, n in entries
            )
        for i, j in combinations_with_replacement(range(len(NUMERIC_FIELDS)), 2):
            correlations.append({
                "category": category, "field_1": NUMERIC_FIELDS[i][1], "field_2": NUMERIC_FIELDS[j][1],
                "paired_n": counts[i, j], "rho": coefficients[i, j],
            })

    nhatot = data.loc[data.source.eq("nhatot") & data.period.isin(["2026-10", "2026-11"])]
    apartments = nhatot.loc[
        nhatot.category.eq(CATEGORIES[0]) & nhatot.district_analysis.eq("Nam Từ Liêm")
        & nhatot[AREA].gt(40) & nhatot[AREA].le(60)
    ]
    rooms = nhatot.loc[
        nhatot.category.eq(CATEGORIES[1]) & nhatot.district_analysis.eq("Hoàng Mai")
        & nhatot[AREA].gt(10) & nhatot[AREA].le(20)
    ]
    within = [
        ("Nam Từ Liêm apartments (40–60 m²)", f"{level} bedroom(s)", apartments.loc[apartments[BEDROOMS].eq(level)])
        for level in (1, 2)
    ] + [
        ("Hoàng Mai rooms (10–20 m²)", level, rooms.loc[rooms.furniture_analysis.eq(level)])
        for level in ("Furnished", "Unfurnished")
    ]
    within = [
        {"group": name, "attribute": level, "median_area": group[AREA].median(), **rent_summary(group[PRICE])}
        for name, level, group in within
    ]
    return {
        "monthly-coverage": time, "source-composition": sources, "rent-by-type": prices,
        "rent-by-district": districts, "area-and-rent": area_rent, "input-availability": fields,
        "input-distributions": distributions, "within-group-comparisons": within, "pairwise-spearman": correlations,
    }


def check_original_eda(original):
    prices = pd.DataFrame(original["rent-by-type"]).set_index("category")
    assert list(prices.loc[CATEGORIES, "n"]) == [8102, 5252]
    np.testing.assert_allclose(prices.loc[CATEGORIES, "median"], [10.0, 3.8])
    np.testing.assert_allclose(prices.loc[CATEGORIES, "p99"], [26.0, 9.0])
    assert list(prices.loc[CATEGORIES, "above_p99"]) == [71, 50]
    area = pd.DataFrame(original["area-and-rent"]).set_index("category")
    assert list(area.loc[CATEGORIES, "area_known_n"]) == [5221, 3173]
    np.testing.assert_allclose(area.loc[CATEGORIES, "rho"].round(3), [0.827, 0.554])
    within = pd.DataFrame(original["within-group-comparisons"])
    assert list(within.n) == [53, 70, 29, 20]
    np.testing.assert_allclose(within["median"], [9.0, 9.0, 2.8, 2.1])
    district = pd.DataFrame(original["rent-by-district"])
    assert district.loc[district.shown_at_30_per_type, "district"].nunique() == 14


def write_scored_figures(scored, figure_dir):
    records = scored.to_dict("records")
    sources = scored.set_index("observation_id")[["source"]].to_dict("index")
    save_eda = eda_figures.save_figure
    save_report = report_figures.save_figure

    def save_eda_with_scored_label(figure, path):
        if path.name == "monthly-coverage.pdf":
            figure.axes[0].set_ylabel("Scored observations")
        save_eda(figure, path)

    def save_report_with_scored_label(figure, name):
        if name == "source-composition.pdf":
            figure.axes[0].set_xlabel("Share of scored observations within each source")
        save_report(figure, name)

    with report_figures.plt.rc_context(report_figures.FIGURE_STYLE):
        with patch.object(eda_figures, "save_figure", save_eda_with_scored_label):
            eda_figures.generate_eda_figures(records, figure_dir)
        with patch.object(report_figures, "FIGURES", figure_dir), patch.object(
            report_figures, "save_figure", save_report_with_scored_label
        ):
            report_figures.source_composition(records, sources)
            report_figures.district_rent_by_type(records)


def main():
    eligible, scored = load_samples()
    raw = chapter_tables(eligible)
    matched = chapter_tables(scored)
    check_original_eda(raw)

    table_dir = OUT / "tables"
    table_dir.mkdir(exist_ok=True)
    for name in raw:
        frame = pd.concat([
            pd.DataFrame(raw[name]).assign(sample="eligible_13354"),
            pd.DataFrame(matched[name]).assign(sample="scored_9880"),
        ], ignore_index=True)
        frame[["sample", *frame.columns.drop("sample")]].to_csv(
            table_dir / f"{name}.csv", index=False, float_format="%.8g", encoding="utf-8-sig",
        )

    figure_dir = OUT / "figures-9880"
    figure_dir.mkdir(exist_ok=True)
    write_scored_figures(scored, figure_dir)
    print(f"Verified {len(eligible):,} eligible and {len(scored):,} scored observations. Wrote {len(raw)} paired tables and 7 figures.")


if __name__ == "__main__":
    main()
