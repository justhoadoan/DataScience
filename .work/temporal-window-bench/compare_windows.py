"""Run the four historical-window benchmarks on the original validation cases."""

from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import perf_counter

import numpy as np
import pandas as pd


OUTPUT = Path(__file__).resolve().parent
PREVIOUS = OUTPUT.parent / "temporal-original-comparison"
sys.path.insert(0, str(PREVIOUS))
import compare as original


APARTMENT = "can_ho_chung_cu"
ROOM = "nha_tro"
HGB = "recovered_split"
APP = "enriched"
MEDIAN = "baseline_category"
HISTORY_ROUTES = {"history_district_category", "window_category", "history_category", "history_global"}
STAT_MIN = 10
WINDOW_MODEL_MIN = 50
DISTRICT_MODEL_MIN = 100
RF_PARAMS = {"min_samples_leaf": 10, "max_features": 0.7, "max_depth": None}
FOLD_KEYS = ["fold", "observation_id"]
ROW_KEYS = [*original.IDENTITY, "category", "price_month_vnd"]

STAGES = {
    "01-stats-rolling": (
        ("median_1m", "median", "month"),
        ("mean_1m", "mean", "month"),
        ("median_3m", "median", "rolling_quarter"),
        ("mean_3m", "mean", "rolling_quarter"),
    ),
    "02-stats-calendar": (
        ("median_calendar_quarter", "median", "calendar_quarter"),
        ("mean_calendar_quarter", "mean", "calendar_quarter"),
    ),
    "03-random-forest": (
        ("rf_pooled_all", "forest", "pooled"),
        ("rf_split_all", "forest", "category"),
        ("rf_split_1m", "forest", "month"),
        ("rf_split_3m", "forest", "rolling_quarter"),
    ),
    "04-geographic-rf-ridge": (
        ("rf_split_calendar_quarter", "forest", "calendar_quarter"),
        ("rf_district_type_all", "forest", "district_category"),
        ("ridge_pooled_all", "ridge", "pooled"),
        ("ridge_split_all", "ridge", "category"),
    ),
}


def offset_month(month, offset):
    year, number = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, number + 1, 1)


def window_bounds(cutoff, window):
    if window == "month":
        return offset_month(cutoff, -1), cutoff
    if window == "rolling_quarter":
        return offset_month(cutoff, -3), cutoff
    if window == "calendar_quarter":
        quarter_start = offset_month(cutoff, -((cutoff.month - 1) % 3))
        return offset_month(quarter_start, -3), quarter_start
    raise ValueError(f"Unknown time window: {window}")


def cut_window(frame, cutoff, window):
    start, end = window_bounds(cutoff, window)
    return frame.loc[frame.valuation_date.between(start.isoformat(), end.isoformat(), inclusive="left")]


def price_groups(frame, fields, method, minimum):
    grouped = frame.groupby(fields).price_month_vnd
    counts = grouped.size()
    return grouped.agg(method).loc[counts.ge(minimum)].to_dict()


def statistical_prices(train, preferred, valid, method):
    district_type = ["district_analysis", "category"]
    tiers = (
        ("window_district_category", price_groups(preferred, district_type, method, STAT_MIN)),
        ("history_district_category", price_groups(train, district_type, method, STAT_MIN)),
        ("window_category", price_groups(preferred, "category", method, STAT_MIN)),
        ("history_category", price_groups(train, "category", method, 1)),
    )
    global_price = float(train.price_month_vnd.agg(method))
    prices, routes = [], []
    for district, category in valid[district_type].itertuples(index=False, name=None):
        for (route, lookup), key in zip(tiers, ((district, category), (district, category), category, category), strict=True):
            if key in lookup:
                prices.append(lookup[key])
                routes.append(route)
                break
        else:
            prices.append(global_price)
            routes.append("history_global")
    return np.asarray(prices), np.asarray(routes)


def fit_estimator(frame, family):
    estimator = original.make_model("recovered")
    if family == "forest":
        estimator.set_params(family="monotone_forest_single", params=RF_PARAMS.copy())
    elif family == "ridge":
        estimator.set_params(family="ridge", params={"alpha": 10})
    else:
        raise ValueError(f"Unknown model family: {family}")
    return estimator.fit(frame, frame.price_month_vnd)


class RoutedPredictor:
    """Route by property type, with an optional model for a district and type."""

    def __init__(self, train, categories, routes, districts=None):
        self.categories = categories
        self.routes = routes
        self.districts = districts or {}
        self.features = original.make_model("recovered").features
        self.districts_ = set(train.district_analysis)
        self.date_range_ = (train.valuation_date.min(), train.valuation_date.max())

    def predict_with_route(self, frame):
        prices = np.empty(len(frame), dtype=float)
        routes = np.empty(len(frame), dtype=object)
        keys = ["category", "district_analysis"] if self.districts else "category"
        for key, indices in frame.groupby(keys).indices.items():
            category = key[0] if self.districts else key
            if key in self.districts:
                model, route = self.districts[key], "history_district_category"
            else:
                model, route = self.categories[category], self.routes[category]
            prices[indices] = model.predict(frame.iloc[indices])
            routes[indices] = route
        return prices, routes

    def predict(self, frame):
        return self.predict_with_route(frame)[0]


def split_models(frame, family):
    return {category: fit_estimator(part, family) for category, part in frame.groupby("category")}


def fit_setting(train, cutoff, family, setting, forest_history):
    if setting == "pooled":
        return fit_estimator(train, family)
    history = forest_history if family == "forest" else split_models(train, family)
    if setting == "category":
        return RoutedPredictor(train, history, dict.fromkeys(history, "history_category"))
    fallback_routes = dict.fromkeys(history, "history_category_fallback")
    if setting == "district_category":
        districts = {
            key: fit_estimator(part, family)
            for key, part in train.groupby(["category", "district_analysis"])
            if len(part) >= DISTRICT_MODEL_MIN
        }
        return RoutedPredictor(train, history, fallback_routes, districts)
    selected = cut_window(train, cutoff, setting)
    models = history.copy()
    for category, part in selected.groupby("category"):
        if len(part) >= WINDOW_MODEL_MIN:
            models[category] = fit_estimator(part, family)
            fallback_routes[category] = "window_category"
    return RoutedPredictor(train, models, fallback_routes)


def prediction_frame(valid, fold, name, prices, routes, fallback):
    assert len(prices) == len(valid) and np.isfinite(prices).all() and (prices >= 0).all()
    rows = valid[ROW_KEYS].copy()
    rows["fold"] = fold
    rows["variant"] = name
    rows["prediction_vnd"] = prices
    rows["absolute_error_vnd"] = (rows.price_month_vnd - rows.prediction_vnd).abs()
    rows["route"] = routes
    rows["used_fallback"] = fallback
    return rows


def verify_inputs(previous):
    metadata = original.read_json(original.ARCHIVE / "artifacts/models" / original.ARTIFACT / "metadata.json")
    database = original.ARCHIVE / "data/processed/observations.sqlite3"
    digest = sha256(database.read_bytes()).hexdigest()
    assert digest == previous["sqlite_sha256"]
    data, audit = original.dated_population(original.ARCHIVE)
    data = original.enrich(data)
    assert len(data) == 13354 and audit == previous["training_population"]
    paths = original.ARCHIVE / "src/hanoi_rentals"
    code = {name: sha256((paths / name).read_bytes()).hexdigest() for name in metadata["input"]["code"]}
    assert code == metadata["input"]["code"]
    population = data.sort_values("observation_id").to_csv(index=False, lineterminator="\n").encode()
    context = json.dumps({"code": code, "variant": "enriched"}, sort_keys=True).encode()
    assert sha256(population + context).hexdigest() == previous["source_fingerprint"] == metadata["run_fingerprint"]
    expected = pd.read_csv(original.ARCHIVE / "reports/temporal/fold_assignments.csv", dtype=str)
    folds = []
    for number, (train, valid, _) in enumerate(original.chronological_folds(data)):
        fold = expected.loc[expected.fold.eq(str(number))]
        for role, observed in (("training", train), ("validation", valid)):
            archived = fold.loc[fold.role.eq(role), original.IDENTITY]
            pd.testing.assert_frame_equal(
                observed[original.IDENTITY].astype(str).sort_values("observation_id").reset_index(drop=True),
                archived.sort_values("observation_id").reset_index(drop=True),
            )
        cutoff = date.fromisoformat(valid.valuation_date.min()).replace(day=1)
        assert train.valuation_date.max() < cutoff.isoformat()
        assert set(train.split_group).isdisjoint(valid.split_group)
        folds.append((number, cutoff, original.variant_frame(train, "recovered"), original.variant_frame(valid, "recovered")))
    assert len(folds) == 8 and sum(len(valid) for _, _, _, valid in folds) == 9742
    return folds, database, digest


def matching_ref(frame, baseline):
    indexed = frame.set_index(FOLD_KEYS).sort_index()
    assert len(indexed) == 9742 and indexed.index.is_unique
    pd.testing.assert_index_equal(indexed.index, baseline.index)
    for field in ("category", "split_group", "price_month_vnd", "valuation_date", "property_id"):
        pd.testing.assert_series_equal(indexed[field], baseline[field])
    return indexed


def metrics(rows, baseline, app_mae, violations):
    sample = matching_ref(rows, baseline)
    errors = sample.absolute_error_vnd
    overall = float(errors.mean())
    change = float(100 * (overall / baseline.absolute_error_vnd.mean() - 1))
    category_errors = sample.groupby("category").absolute_error_vnd.mean()
    base_categories = baseline.groupby("category").absolute_error_vnd.mean()
    category_changes = 100 * (category_errors / base_categories - 1)
    month = sample.valuation_date.str[:7]
    november = float(errors.loc[month.eq("2026-11")].mean())
    assert month.eq("2026-11").sum() == 5318
    name = rows.variant.iloc[0]
    return {
        "variant": name,
        "validation_n": len(sample),
        "mae_vnd": overall,
        "delta_vs_split_pct": change,
        "delta_vs_enriched_pct": float(100 * (overall / app_mae - 1)),
        "apartment_mae_vnd": float(category_errors[APARTMENT]),
        "room_mae_vnd": float(category_errors[ROOM]),
        "apartment_delta_vs_split_pct": float(category_changes[APARTMENT]),
        "room_delta_vs_split_pct": float(category_changes[ROOM]),
        "october_mae_vnd": float(errors.loc[month.eq("2026-10")].mean()),
        "november_mae_vnd": november,
        "p90_absolute_error_vnd": float(errors.quantile(0.9)),
        "fallback_n": int(sample.used_fallback.sum()),
        "fallback_pct": float(100 * sample.used_fallback.mean()),
        "shape_violations": violations,
        "passes_trial_rule": bool(name not in (MEDIAN, HGB, APP) and change <= -1 and (category_changes <= 5).all() and violations == 0),
    }


def save_stage(stage, prediction_sets, baseline, app_mae, violations):
    directory = OUTPUT / stage
    directory.mkdir(exist_ok=True)
    predictions = pd.concat(prediction_sets, ignore_index=True)
    summary = [metrics(rows, baseline, app_mae, violations[name]) for name, rows in predictions.groupby("variant", sort=False)]
    scores = pd.DataFrame(summary)
    fold_scores = predictions.groupby(["variant", "fold"], as_index=False).agg(
        validation_start=("valuation_date", "min"), validation_end=("valuation_date", "max"),
        validation_n=("observation_id", "size"), mae_vnd=("absolute_error_vnd", "mean"),
        fallback_n=("used_fallback", "sum"),
    )
    routes = predictions.groupby(["variant", "fold", "route"], as_index=False).size().rename(columns={"size": "validation_n"})
    predictions.to_csv(directory / "predictions.csv.gz", index=False, compression="gzip")
    scores.to_csv(directory / "comparison.csv", index=False)
    fold_scores.to_csv(directory / "fold_metrics.csv", index=False)
    routes.to_csv(directory / "routes.csv", index=False)
    print(f"{stage} complete", flush=True)
    for item in summary:
        print(f"  {item['variant']}: MAE {item['mae_vnd']:,.0f}; Nov {item['november_mae_vnd']:,.0f}; fallback {item['fallback_pct']:.1f}%; shape {item['shape_violations']}", flush=True)
    return scores.assign(stage=stage), fold_scores.assign(stage=stage)


def validate_window_rules():
    november = date(2026, 11, 1)
    assert window_bounds(november, "month") == (date(2026, 10, 1), november)
    assert window_bounds(november, "rolling_quarter") == (date(2026, 8, 1), november)
    assert window_bounds(november, "calendar_quarter") == (date(2026, 7, 1), date(2026, 10, 1))
    assert window_bounds(date(2026, 1, 1), "calendar_quarter") == (date(2025, 10, 1), date(2026, 1, 1))
    history = pd.DataFrame(
        [("A", APARTMENT, 9.0)] * 10 + [("B", ROOM, 2.0)] * 10,
        columns=["district_analysis", "category", "price_month_vnd"],
    )
    valid = pd.DataFrame(
        [("A", APARTMENT), ("B", ROOM), ("C", APARTMENT), ("C", ROOM), ("X", "unseen")],
        columns=["district_analysis", "category"],
    )
    prices, routes = statistical_prices(history, history.iloc[:10], valid, "median")
    assert np.array_equal(prices, [9, 2, 9, 2, 5.5])
    assert list(routes) == ["window_district_category", "history_district_category", "window_category", "history_category", "history_global"]
    cutoff_test = pd.DataFrame({"valuation_date": ["2026-09-30", "2026-10-01", "2026-10-31", "2026-11-01"]})
    assert cut_window(cutoff_test, november, "month").valuation_date.tolist() == ["2026-10-01", "2026-10-31"]


def evaluate_stage(configs, folds, forest_cache):
    predictions, shape = [], dict.fromkeys((name for name, _, _ in configs), 0)
    for number, cutoff, train, valid in folds:
        for name, method, setting in configs:
            if method in ("median", "mean"):
                prices, routes = statistical_prices(train, cut_window(train, cutoff, setting), valid, method)
                fallback = np.isin(routes, tuple(HISTORY_ROUTES))
            else:
                if method == "forest" and setting != "pooled" and number not in forest_cache:
                    forest_cache[number] = split_models(train, "forest")
                model = fit_setting(train, cutoff, method, setting, forest_cache.get(number))
                if isinstance(model, RoutedPredictor):
                    prices, routes = model.predict_with_route(valid)
                    fallback = routes == "history_category_fallback"
                else:
                    prices = model.predict(valid)
                    routes = "history_pooled"
                    fallback = False
                shape[name] += original.behavior_probe(model)["violations"]
            predictions.append(prediction_frame(valid, number, name, prices, routes, fallback))
        print(f"  Fold {number + 1}: {len(valid):,} validation cases", flush=True)
    return predictions, shape


def main():
    start = perf_counter()
    validate_window_rules()
    previous = original.read_json(PREVIOUS / "comparison.json")
    folds, database, digest = verify_inputs(previous)
    saved = pd.read_csv(PREVIOUS / "predictions.csv.gz", float_precision="round_trip")
    references = saved.loc[saved.variant.isin([HGB, APP]), ROW_KEYS + ["fold", "variant", "prediction_vnd", "absolute_error_vnd"]].copy()
    references["route"] = "archived_comparison"
    references["used_fallback"] = False
    baseline = references.loc[references.variant.eq(HGB)].set_index(FOLD_KEYS).sort_index()
    app = matching_ref(references.loc[references.variant.eq(APP)], baseline)
    app_mae = float(app.absolute_error_vnd.mean())
    controls = [references]
    for number, _, train, valid in folds:
        medians = train.groupby("category").price_month_vnd.median()
        prices = valid.category.map(medians).fillna(train.price_month_vnd.median()).to_numpy()
        controls.append(prediction_frame(valid, number, MEDIAN, prices, "history_category", False))
    comparisons, fold_reports = [], []
    score, by_fold = save_stage("controls", controls, baseline, app_mae, {HGB: 0, APP: 0, MEDIAN: 0})
    comparisons.append(score)
    fold_reports.append(by_fold)
    forest_cache = {}
    for stage, configs in STAGES.items():
        print(f"{stage} started", flush=True)
        predictions, shape = evaluate_stage(configs, folds, forest_cache)
        score, by_fold = save_stage(stage, predictions, baseline, app_mae, shape)
        comparisons.append(score)
        fold_reports.append(by_fold)
    final = pd.concat(comparisons, ignore_index=True)
    assert len(final) == 17 and final.variant.is_unique
    assert sha256(database.read_bytes()).hexdigest() == digest
    final.to_csv(OUTPUT / "comparison.csv", index=False)
    pd.concat(fold_reports, ignore_index=True).to_csv(OUTPUT / "fold_metrics.csv", index=False)
    info = {
        "completed_at_hanoi": datetime.now(original.ZONE).isoformat(),
        "source_fingerprint": previous["source_fingerprint"],
        "evaluation_kind": previous["evaluation_kind"],
        "sqlite_sha256": digest,
        "dependencies": previous["dependencies"],
        "stat_min": STAT_MIN,
        "window_model_min": WINDOW_MODEL_MIN,
        "district_model_min": DISTRICT_MODEL_MIN,
        "rf_params": dict(RF_PARAMS, n_estimators=300, seed=42, n_jobs=2),
        "ridge_alpha": 10,
        "folds": len(folds),
        "seconds": round(perf_counter() - start, 2),
        "comparison": final.to_dict(orient="records"),
    }
    (OUTPUT / "comparison.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote all {len(final)} rows after {info['seconds']} seconds", flush=True)


if __name__ == "__main__":
    main()
