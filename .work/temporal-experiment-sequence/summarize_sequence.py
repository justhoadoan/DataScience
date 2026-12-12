"""Check the new paired predictions and compile one table per question."""

from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parent
PREVIOUS = ROOT.parent / "temporal-same-period-extended"
OUTPUT = ROOT / "analysis"
APARTMENT = "can_ho_chung_cu"
ROOM = "nha_tro"
FEATURES = (
    "median_category", "median_district_category", "recovered_no_date",
    "hgb_pooled", "recovered_ward", "recovered_project", "enriched",
)
FAMILIES = ("hgb_pooled", "hgb_split", "rf_pooled", "rf_split", "ridge_pooled", "ridge_split")
SCOPES = ("hgb_pooled", "hgb_train_quarter", "hgb_train_archive")
KEYS = ["period", "fold", "observation_id"]


def read(path):
    return pd.read_csv(path, float_precision="round_trip")


def verify_stage(folder, assignments, periods, names):
    previous = assignments.loc[assignments.period.isin(periods)].set_index(KEYS).sort_index()
    predictions = read(folder / "predictions.csv.gz")
    assert set(predictions.variant) == set(names)
    estimates = []
    for name, rows in predictions.groupby("variant"):
        scored = rows.set_index(KEYS).sort_index()
        assert scored.index.is_unique
        pd.testing.assert_index_equal(scored.index, previous.index)
        for field in ("property_id", "category", "split_group", "valuation_date", "price_month_vnd"):
            pd.testing.assert_series_equal(scored[field], previous[field])
        error = (scored.price_month_vnd - scored.prediction_vnd).abs()
        np.testing.assert_allclose(error, scored.absolute_error_vnd, rtol=0, atol=1e-8)
        assert np.isfinite(scored.prediction_vnd).all()
        estimates.append(error.groupby(level="period").agg(["size", "mean"]).assign(variant=name))

    actual = pd.concat(estimates).reset_index().set_index(["period", "variant"]).sort_index()
    declared = read(folder / "comparison.csv").set_index(["period", "variant"]).sort_index()
    pd.testing.assert_index_equal(actual.index, declared.index)
    np.testing.assert_array_equal(actual["size"], declared.validation_n)
    np.testing.assert_allclose(actual["mean"], declared.mae_vnd, rtol=1e-12)
    return declared.reset_index(), predictions


def aggregate(scores, coverage, variants):
    keys = ["period", "grain", "apartment_groups", "room_groups", "groups"]
    rows = scores.merge(coverage[keys], on="period", how="inner", validate="many_to_one")
    assert rows.validation_n.eq(rows.groups).all()
    for _, group in rows.groupby("grain"):
        assert set(group.variant) == set(variants)
        assert group.groupby("variant").period.nunique().nunique() == 1
    results = []
    for (grain, name), group in rows.groupby(["grain", "variant"], sort=False):
        n = int(group.validation_n.sum())
        apt = int(group.apartment_groups.sum())
        room = int(group.room_groups.sum())
        apt_error = float((group.apartment_mae_vnd * group.apartment_groups).sum() / apt)
        room_error = float((group.room_mae_vnd * group.room_groups).sum() / room)
        weighted = float((group.mae_vnd * group.validation_n).sum() / n)
        assert apt + room == n
        assert np.isclose((apt * apt_error + room * room_error) / n, weighted, rtol=1e-12)
        results.append({
            "grain": grain,
            "variant": name,
            "period_count": len(group),
            "validation_n": n,
            "weighted_mae_vnd": weighted,
            "equal_period_mae_vnd": float(group.mae_vnd.mean()),
            "apartment_n": apt,
            "apartment_mae_vnd": apt_error,
            "room_n": room,
            "room_mae_vnd": room_error,
            "equal_type_mae_vnd": (apt_error + room_error) / 2,
        })
    summary = pd.DataFrame(results)
    summary["sequence"] = summary.variant.map({name: i for i, name in enumerate(variants)})
    return summary.sort_values(["grain", "sequence"]).drop(columns="sequence"), rows


def main():
    assignments = read(PREVIOUS / "validation_assignments.csv")
    coverage = read(PREVIOUS / "period_coverage.csv")
    both = coverage.loc[coverage.status.eq("both_types")]
    months = set(both.loc[both.grain.eq("month"), "period"])
    saved = read(PREVIOUS / "comparison.csv")
    ward, ward_predictions = verify_stage(ROOT / "feature", assignments, set(both.period), ("recovered_ward",))
    scope, scope_predictions = verify_stage(ROOT / "scope", assignments, months, SCOPES)
    assert len(ward_predictions) == 9880 + 8691 and len(scope_predictions) == 3 * 9880

    feature_input = pd.concat([saved.loc[saved.variant.isin(FEATURES)], ward], ignore_index=True)
    feature_input = feature_input.drop(columns=["grain", "status", "origin", "previous_name", "rank_in_period"])
    family_input = saved.loc[saved.variant.isin(FAMILIES)].drop(columns=["grain", "status", "origin", "previous_name", "rank_in_period"])
    questions = (
        ("features", feature_input, both, FEATURES),
        ("family_and_split", family_input, both, FAMILIES),
        ("training_scope", scope, both.loc[both.grain.eq("month")], SCOPES),
    )
    OUTPUT.mkdir(exist_ok=True)
    per_period = []
    for question, values, periods, variants in questions:
        scores, detailed = aggregate(values, periods, variants)
        scores.to_csv(OUTPUT / (question + ".csv"), index=False)
        per_period.append(detailed.assign(question=question))
        print(question, flush=True)
        print(scores[["grain", "variant", "weighted_mae_vnd", "equal_period_mae_vnd", "apartment_mae_vnd", "room_mae_vnd"]].to_string(index=False), flush=True)
    bridge = scope.pivot(index="period", columns="variant", values="mae_vnd")
    assert len(bridge) == 9
    assert np.isclose(
        scope.loc[scope.variant.eq("hgb_pooled"), "mae_vnd"].mean(),
        saved.loc[saved.variant.eq("hgb_pooled") & saved.period.isin(months), "mae_vnd"].mean(),
        rtol=1e-12,
    )
    pd.concat(per_period, ignore_index=True).to_csv(OUTPUT / "per_period_and_type.csv", index=False)
    print(bridge.to_string(), flush=True)


if __name__ == "__main__":
    main()
