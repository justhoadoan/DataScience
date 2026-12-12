"""Versioned evaluated models and explicit champion promotion rules."""

import json
import shutil
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from hanoi_rentals.modeling.behavior import CONTRACT_VERSION, behavior_probe
from hanoi_rentals.features.bedrooms import LAYOUT_POLICY
from hanoi_rentals.modeling import metrics
from hanoi_rentals.paths import source_files

DEFAULT_POLICY = {
    # Monthly `train` uses property features; dated models use chronological development validation.
    "require_valuation_date": False,
    # Paired bootstrap on the benchmark: the gain's 95% lower bound must exceed zero.
    "require_significant_champion_gain": True,
    "min_development_rows": 500,
    "min_benchmark_rows": 100,
    "min_category_rows": 30,
    "max_mae_vnd": 2_500_000,
    "max_category_mae_vnd": {"can_ho_chung_cu": 3_500_000, "nha_tro": 1_500_000},
    "min_baseline_improvement_pct": 10,
    "min_champion_improvement_pct": 1,
    "max_category_regression_pct": 5,
    "max_exclusion_rate": 0.15,
    "max_area_missing_rate": 0.5,
    "max_area_psi": 0.25,
    "max_contract_repair_regression_pct": 10,
}


def read_json(path, default=None):
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def gain_lower_bound(champion_errors, candidate_errors, repeats=2000, seed=42):
    """2.5th percentile of the paired-bootstrap MAE gain (%) over the champion."""
    old = np.asarray(champion_errors, dtype=float)
    new = np.asarray(candidate_errors, dtype=float)
    index = np.random.default_rng(seed).integers(0, len(old), (repeats, len(old)))
    gains = 100 * (1 - new[index].mean(axis=1) / old[index].mean(axis=1))
    return float(np.percentile(gains, 2.5))


def evaluate_gate(candidate, baseline, categories, quality, champion=None, policy=None):
    """Gate saved holdout metrics; never tune candidates against the benchmark."""
    policy = {**DEFAULT_POLICY, **(policy or {})}
    reasons = []
    if policy.get("require_valuation_date") and not quality.get(
        "date_features_in_both_categories"
    ):
        reasons.append(
            "Candidate lacks the required valuation date predictor for both categories"
        )
    if quality.get("behavior_violations", 0):
        reasons.append("Prediction behavior violates area/bedroom monotonicity")
    if quality["development_n"] < policy["min_development_rows"]:
        reasons.append("Too few development rows")
    if candidate["n"] < policy["min_benchmark_rows"]:
        reasons.append("Too few frozen benchmark rows")
    candidate_valid = np.isfinite(candidate["mae_vnd"]) and candidate["mae_vnd"] >= 0
    if not candidate_valid or candidate["mae_vnd"] > policy["max_mae_vnd"]:
        reasons.append("Overall MAE exceeds quality budget")
    baseline_valid = np.isfinite(baseline["mae_vnd"]) and baseline["mae_vnd"] > 0
    gain = (
        100 * (1 - candidate["mae_vnd"] / baseline["mae_vnd"])
        if baseline_valid and candidate_valid
        else 0
    )
    if not baseline_valid:
        reasons.append(
            "Baseline metric is invalid or has zero error; explicit review required"
        )
    if gain < policy["min_baseline_improvement_pct"]:
        reasons.append("Insufficient improvement over category baseline")
    for category, limit in policy["max_category_mae_vnd"].items():
        score = categories.get(category)
        if score is None or score["n"] < policy["min_category_rows"]:
            reasons.append(f"Insufficient benchmark coverage: {category}")
        elif not np.isfinite(score["mae_vnd"]) or score["mae_vnd"] > limit:
            reasons.append(f"Category MAE exceeds budget: {category}")
    if quality["exclusion_rate"] > policy["max_exclusion_rate"]:
        reasons.append("Too many invalid or unresolved listings")
    if quality["area_missing_rate"] > policy["max_area_missing_rate"]:
        reasons.append("Area missingness exceeds budget")
    if quality.get("crawl_errors") or quality.get("crawl_incomplete"):
        reasons.append("Crawl failed or stopped before its documented boundary")
    if quality.get("area_psi", 0) > policy["max_area_psi"]:
        reasons.append("Area drift requires review")
    champion_gain = None
    if champion:
        champion_gain = 100 * (
            1 - candidate["mae_vnd"] / champion["overall"]["mae_vnd"]
        )
        repairing = champion.get("behavior", {}).get("violations", 0) > 0
        if repairing and champion_gain < -policy.get(
            "max_contract_repair_regression_pct", 10
        ):
            reasons.append("Contract repair exceeds the allowed MAE regression budget")
        elif not repairing and champion_gain < policy["min_champion_improvement_pct"]:
            reasons.append("Candidate does not improve champion enough")
        elif (
            not repairing
            and policy.get("require_significant_champion_gain")
            and champion.get("gain_ci_low_pct") is not None
            and champion["gain_ci_low_pct"] <= 0
        ):
            reasons.append(
                "Gain over champion is within benchmark noise (bootstrap 95% lower bound <= 0)"
            )
        for category, old in champion["categories"].items():
            current = categories.get(category)
            if current and current["mae_vnd"] > old["mae_vnd"] * (
                1 + policy["max_category_regression_pct"] / 100
            ):
                reasons.append(f"Category regresses against champion: {category}")
    return {
        "promoted": not reasons,
        "reasons": reasons,
        "baseline_improvement_pct": gain,
        "champion_improvement_pct": champion_gain,
    }


def rent_summary(group):
    return {
        "n": len(group),
        "median_vnd": float(group.price_month_vnd.median()),
        "q25_vnd": float(group.price_month_vnd.quantile(0.25)),
        "q75_vnd": float(group.price_month_vnd.quantile(0.75)),
        "area_median": float(group.area_analysis_m2.median())
        if group.area_analysis_m2.notna().any()
        else None,
    }


def district_summaries(data):
    summary = []
    for (category, district), group in data.groupby(["category", "district_analysis"]):
        summary.append(
            {
                "category": category,
                "district": district,
                **rent_summary(group),
            }
        )
    return summary


def market_profile(analysis):
    data = analysis.loc[analysis.include_price].copy()
    # Posting-month summaries describe captured advertisements, not historical
    # price observations. Keep that distinction in the exported UI contract.
    dates = pd.to_datetime(data.posted_date, errors="coerce")
    data["posting_month"] = dates.dt.strftime("%Y-%m")
    dated = data.loc[data.posting_month.notna()]
    months = (
        pd.period_range(dated.posting_month.min(), dated.posting_month.max(), freq="M")
        if len(dated)
        else []
    )
    monthly = []
    for period in months:
        month = str(period)
        group = dated.loc[dated.posting_month.eq(month)]
        monthly.append({
            "month": month,
            "categories": [
                {"category": category, **rent_summary(rows)}
                for category, rows in group.groupby("category")
            ],
            "districts": district_summaries(group),
        })
    return {
        "rows": len(analysis),
        "eligible_rows": len(data),
        "posting_start": str(analysis.posted_date.min()),
        "posting_end": str(analysis.posted_date.max()),
        "source_counts": data.source.value_counts().to_dict(),
        "districts": district_summaries(data),
        "monthly": monthly,
        "monthly_date_basis": "posted_date",
        "undated_rows": int(dates.isna().sum()),
        "area_distribution": area_distribution(analysis),
    }


def area_distribution(frame):
    bins = [-np.inf, 15, 25, 40, 60, 90, 150, np.inf]
    counts = (
        pd.cut(frame.area_analysis_m2, bins)
        .value_counts(sort=False)
        .to_numpy(dtype=float)
    )
    counts = np.append(counts, frame.area_analysis_m2.isna().sum()) + 0.5
    return (counts / counts.sum()).tolist()


def register(root, run_root, quality):
    root, run_root = Path(root), Path(run_root)
    meta = read_json(run_root / "artifacts/model_metadata.json")
    version = meta["run_fingerprint"][:16]
    destination = root / "artifacts/models" / version
    registry_path = root / "artifacts/registry.json"
    registry = read_json(registry_path, {"champion": None, "history": []})
    if registry["champion"] == version:
        return {
            "promoted": False,
            "candidate": version,
            "champion": version,
            "reasons": ["Identical evaluated model is already champion"],
        }
    comparison = pd.read_csv(run_root / "reports/model_comparison.csv")
    baseline = comparison[
        (comparison.model == "baseline_category")
        & (comparison.partition == "internal_test")
    ].iloc[0]
    pred = pd.read_csv(run_root / "reports/modeling_predictions.csv")
    pred = pred[
        (pred.model == meta["selected_model"]) & (pred.partition == "internal_test")
    ]
    categories = {
        category: metrics(g.actual_vnd, g.prediction_vnd)
        for category, g in pred.groupby("category")
    }
    overall = metrics(pred.actual_vnd, pred.prediction_vnd)
    champion_scores = None
    if registry["champion"]:
        current = root / "artifacts/models" / registry["champion"]
        old_meta = read_json(current / "metadata.json")
        if old_meta["input"].get("data/benchmark/ids.csv") != meta["input"].get(
            "data/benchmark/ids.csv"
        ):
            raise ValueError(
                "Benchmark changed: explicitly version the evaluation protocol before comparing champions."
            )
        model = joblib.load(current / "model.joblib")
        analysis = pd.read_csv(
            run_root / "data/analysis/listings_analysis.csv"
        ).set_index("listing_id")
        benchmark = analysis.loc[pred.listing_id].copy()
        prediction = model.predict(benchmark)
        champion_scores = {
            "overall": metrics(benchmark.price_month_vnd, prediction),
            "categories": {},
            "behavior": behavior_probe(model),
            "gain_ci_low_pct": gain_lower_bound(
                np.abs(prediction - benchmark.price_month_vnd.to_numpy()),
                np.abs(pred.prediction_vnd.to_numpy() - pred.actual_vnd.to_numpy()),
            ),
        }
        for category in categories:
            mask = benchmark.category.eq(category).to_numpy()
            champion_scores["categories"][category] = metrics(
                benchmark.price_month_vnd.to_numpy()[mask], prediction[mask]
            )
    policy_path = root / "config/promotion.json"
    policy = {**DEFAULT_POLICY, **read_json(policy_path, {})}
    fitted = joblib.load(run_root / "artifacts/rental_price_pipeline.joblib")
    candidate_behavior = behavior_probe(fitted)
    quality["date_features_in_both_categories"] = all(
        "valuation_date" in fitted.features_for_category(c) for c in categories
    )
    quality["behavior_violations"] = candidate_behavior["violations"]
    decision = evaluate_gate(
        overall, baseline.to_dict(), categories, quality, champion_scores, policy
    )
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        run_root / "artifacts/rental_price_pipeline.joblib",
        destination / "model.joblib",
    )
    analysis = pd.read_csv(run_root / "data/analysis/listings_analysis.csv")
    profile = market_profile(analysis)
    model = joblib.load(destination / "model.joblib")
    bundle = {
        **meta,
        "model_sha256": sha256((destination / "model.joblib").read_bytes()).hexdigest(),
        "version": version,
        "prediction_contract_version": CONTRACT_VERSION,
        "behavior": candidate_behavior,
        "layout_policy": LAYOUT_POLICY,
        "category_feature_schema": {
            c: model.features_for_category(c) for c in ["can_ho_chung_cu", "nha_tro"]
        },
        "benchmark": overall,
        "category_metrics": categories,
        "supported_districts": sorted(model.districts_),
        "scope": ["can_ho_chung_cu", "nha_tro"],
        "evaluated_at": datetime.now(UTC).isoformat(),
        "quality": quality,
        "dataset": {k: v for k, v in profile.items() if k != "districts"},
    }
    write_json(destination / "metadata.json", bundle)
    write_json(destination / "market.json", profile)
    write_json(
        destination / "evaluation.json",
        {
            "decision": decision,
            "champion_on_same_benchmark": champion_scores,
            "policy": policy,
            "benchmark_sha256": meta["input"].get("data/benchmark/ids.csv"),
        },
    )
    provenance = destination / "training_code"
    provenance.mkdir(exist_ok=True)
    for name, source in source_files().items():
        target = (
            provenance / name
            if name.startswith("config/")
            else provenance / "src/hanoi_rentals" / name
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    for name in ["pyproject.toml", "requirements.lock", "config/promotion.json"]:
        source = root / name
        if source.exists():
            shutil.copy2(source, provenance / source.name)
    splits = pd.read_csv(run_root / "data/analysis/modeling_splits.csv")
    splits[splits.partition.eq("development")][["listing_id", "split_group"]].to_csv(
        destination / "training_ids.csv", index=False
    )
    development_ids = set(splits.loc[splits.partition.eq("development"), "listing_id"])
    support = analysis.loc[
        analysis.listing_id.isin(development_ids),
        [
            "category",
            "district_analysis",
            "area_analysis_m2",
            "bedrooms_analysis",
            "price_month_vnd",
        ],
    ]
    write_json(
        destination / "support.json", json.loads(support.to_json(orient="records"))
    )
    entry = {
        "candidate": version,
        "previous_champion": registry["champion"],
        "evaluated_at": bundle["evaluated_at"],
        **decision,
    }
    registry["history"].append(entry)
    if decision["promoted"]:
        registry["champion"] = version
    write_json(registry_path, registry)
    return {**decision, "candidate": version, "champion": registry["champion"]}


def champion_directory(root):
    root = Path(root)
    registry = read_json(root / "artifacts/registry.json")
    if not registry or not registry.get("champion"):
        raise FileNotFoundError(
            "No model has passed the deployment gate. Run the training pipeline first."
        )
    return root / "artifacts/models" / registry["champion"]


def serving_directory(root):
    """Honor an explicitly selected app model while retaining the evaluated champion."""
    root = Path(root)
    registry = read_json(root / "artifacts/registry.json", {})
    selected = registry.get("serving_model")
    if selected:
        return root / "artifacts/models" / selected
    return champion_directory(root)
