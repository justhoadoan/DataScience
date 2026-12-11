"""Reproduce the nine-input HGB report benchmark on a prepared observation CSV."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import StratifiedKFold

from hanoi_rentals.analysis.audit import CATEGORIES, SEED
from hanoi_rentals.features.dates import parse_dates
from hanoi_rentals.modeling.temporal import estimator


KEYS = ["observation_id", "split_group"]
TARGET = "price_month_vnd"


def evaluate(rows):
    """Fit every eligible monthly fold and return held-out predictions."""
    required = {*estimator("enriched").features, *KEYS, TARGET}
    if missing := required.difference(rows.columns):
        raise ValueError(f"Prepared CSV is missing: {', '.join(sorted(missing))}.")
    if rows[KEYS].isna().any().any() or not rows.observation_id.is_unique:
        raise ValueError("Expected unique observation IDs and a property group for each row.")
    if not rows.category.isin(CATEGORIES).all():
        raise ValueError("Expected apartment and room observations.")
    rents = rows[TARGET].to_numpy(dtype=float)
    if not np.isfinite(rents).all() or (rents <= 0).any():
        raise ValueError("Monthly asking rents must be finite and positive.")

    parse_dates(rows.valuation_date)
    data = rows.assign(period=rows.valuation_date.str[:7])
    predictions = []
    for period, month in data.groupby("period", sort=True):
        groups = month.sort_values(["valuation_date", "observation_id"]).drop_duplicates("split_group")
        type_counts = groups.category.value_counts().reindex(CATEGORIES, fill_value=0)
        folds = min(5, int(type_counts.min()) // 5)
        if folds < 2:
            continue
        splitter = StratifiedKFold(n_splits=folds, shuffle=True, random_state=SEED)
        for fold, (train_idx, test_idx) in enumerate(splitter.split(groups, groups.category), start=1):
            train, held_out = groups.iloc[train_idx], groups.iloc[test_idx]
            model = estimator("enriched").fit(train, train[TARGET])
            scores = held_out[["period", *KEYS, "valuation_date", "category", TARGET]].copy()
            scores["fold"] = fold
            scores["prediction_vnd"] = model.predict(held_out)
            predictions.append(scores)
    if not predictions:
        raise ValueError("At least one month needs ten property groups of each type.")
    return pd.concat(predictions, ignore_index=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="Prepared training_model_inputs.csv or .csv.gz")
    parser.add_argument("--predictions", type=Path, help="Optional output path for held-out predictions.")
    args = parser.parse_args()
    try:
        rows = pd.read_csv(args.csv, float_precision="round_trip")
        results = evaluate(rows)
        if args.predictions is not None:
            args.predictions.parent.mkdir(parents=True, exist_ok=True)
            results.to_csv(args.predictions, index=False)
    except (ValueError, OSError) as error:
        parser.exit(2, f"{error}\n")
    absolute_error = (results.prediction_vnd - results[TARGET]).abs()
    print(json.dumps({
        "n": len(results),
        "folds": len(results[["period", "fold"]].drop_duplicates()),
        "months": results.period.nunique(),
        "mae_vnd": absolute_error.mean(),
        "wape_pct": 100 * absolute_error.sum() / results[TARGET].sum(),
    }, indent=2))


if __name__ == "__main__":
    main()
