"""Evaluate frozen HGB configurations on all eligible post-October observations."""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from run_model_followup import (
    OUT,
    base_manifest,
    digest_file,
    raw_prediction,
    read_population,
    relative,
    score,
    threadpool_limits,
)


OCTOBER_START = "2026-10-01"
NOVEMBER_START = "2026-11-01"
MODELS = ("hgb6", "hgb9")
IDENTITY = ["observation_id", "split_group", "category", "valuation_date", "price_month_vnd"]
BATCH = 128
DRAWS = 10_000
SEED = 42


def cutoff_predictions(data):
    assert len(data) == 13_354 and data.observation_id.is_unique
    historical = data.loc[data.valuation_date.lt(NOVEMBER_START)]
    october = historical.loc[historical.valuation_date.ge(OCTOBER_START)]
    validation = data.loc[data.valuation_date.ge(NOVEMBER_START)].sort_values("observation_id")
    assert len(historical) + len(validation) == len(data) and not validation.empty
    assert validation.valuation_date.str[:7].unique().tolist() == ["2026-11"]

    predictions, counts = [], []
    with threadpool_limits(limits=2):
        for window, prior in (("through_october", historical), ("october_only", october)):
            overlap = prior.split_group.isin(validation.split_group)
            seen_in_prior = validation.split_group.isin(prior.split_group)
            for policy, train in (("date_only", prior), ("group_disjoint", prior.loc[~overlap])):
                assert train.valuation_date.max() < validation.valuation_date.min()
                assert set(train.observation_id).isdisjoint(validation.observation_id)
                if policy == "group_disjoint":
                    assert set(train.split_group).isdisjoint(validation.split_group)
                counts.append({
                    "window": window, "policy": policy, "train_n": len(train),
                    "train_groups": train.split_group.nunique(),
                    "train_start": train.valuation_date.min(), "train_end": train.valuation_date.max(),
                    "train_apartments": int(train.category.eq("can_ho_chung_cu").sum()),
                    "train_rooms": int(train.category.eq("nha_tro").sum()),
                    "purged_train_n": len(prior) - len(train),
                    "test_n": len(validation), "test_groups": validation.split_group.nunique(),
                    "test_start": validation.valuation_date.min(), "test_end": validation.valuation_date.max(),
                    "test_rows_with_group_seen_before_purge": int(seen_in_prior.sum()),
                    "test_groups_seen_before_purge": validation.loc[seen_in_prior, "split_group"].nunique(),
                })
                for model in MODELS:
                    raw = raw_prediction(train, validation, model, "elapsed", "log")
                    predictions.append(validation[IDENTITY].assign(
                        window=window, policy=policy, model=model,
                        group_seen_before_cutoff=seen_in_prior,
                        raw_prediction_vnd=raw, prediction_vnd=np.maximum(raw, 0.0),
                        used_category_fallback=False,
                    ))
                print(f"{window} | {policy} | train={len(train)}, test={len(validation)}", flush=True)
    joined = pd.concat(predictions, ignore_index=True)
    assert not joined.duplicated(["window", "policy", "model", "observation_id"]).any()
    for _, by_setting in joined.groupby(["window", "policy", "model"]):
        pd.testing.assert_frame_equal(by_setting[IDENTITY].reset_index(drop=True), validation[IDENTITY].reset_index(drop=True))
    return joined, pd.DataFrame(counts)


def metric_table(predictions):
    results = []
    for (window, policy, model), rows in predictions.groupby(["window", "policy", "model"]):
        slices = [("all", rows), *list(rows.groupby("category"))]
        if policy == "date_only":
            slices.extend(("seen_before_cutoff" if seen else "unseen_before_cutoff", subgroup)
                          for seen, subgroup in rows.groupby("group_seen_before_cutoff"))
        for sample, subset in slices:
            results.append({"window": window, "policy": policy, "model": model, "test_slice": sample, **score(subset)})
    return pd.DataFrame(results)


def paired_mae_interval(first, second):
    comparison = first[IDENTITY + ["prediction_vnd"]].merge(
        second[["observation_id", "prediction_vnd"]], on="observation_id",
        validate="one_to_one", suffixes=("_first", "_second"),
    )
    assert len(comparison) == len(first) == len(second)
    difference = (comparison.prediction_vnd_first - comparison.price_month_vnd).abs() - (
        comparison.prediction_vnd_second - comparison.price_month_vnd).abs()
    by_group = comparison.assign(difference=difference).groupby("split_group").difference.agg(["sum", "size"])
    group_error, group_count = by_group["sum"].to_numpy(), by_group["size"].to_numpy()
    rng = np.random.default_rng(SEED)
    draws = np.empty(DRAWS)
    for start in range(0, DRAWS, BATCH):
        end = min(start + BATCH, DRAWS)
        index = rng.integers(len(by_group), size=(end - start, len(by_group)))
        draws[start:end] = group_error[index].sum(axis=1) / group_count[index].sum(axis=1)
    low, high = np.quantile(draws, (0.025, 0.975))
    return {"diff_mae_vnd": difference.mean(), "ci95_low_vnd": low, "ci95_high_vnd": high}


def cutoff_contrasts(predictions):
    results = []
    for policy, rows in predictions.groupby("policy"):
        for model in MODELS:
            subset = rows.loc[rows.model.eq(model)]
            results.append({"policy": policy, "contrast": f"through_october_minus_october_only_{model}",
                            **paired_mae_interval(subset.loc[subset.window.eq("through_october")],
                                                   subset.loc[subset.window.eq("october_only")])})
        for window, subset in rows.groupby("window"):
            results.append({"policy": policy, "contrast": f"hgb9_minus_hgb6_{window}",
                            **paired_mae_interval(subset.loc[subset.model.eq("hgb9")],
                                                   subset.loc[subset.model.eq("hgb6")])})
    return pd.DataFrame(results)


if __name__ == "__main__":
    data, source, digest, fingerprint, dependencies = read_population()
    manifest = base_manifest(data, source, digest, fingerprint, dependencies)
    control_path = OUT / "model_restore_manifest.json"
    verified = json.loads(control_path.read_text(encoding="utf-8"))
    for key in ("script_sha256", "model_inputs_sha256", "dependencies"):
        assert verified[key] == manifest[key]
    assert verified["max_abs_prediction_delta_vnd"] == {model: 0 for model in MODELS}

    predictions, counts = cutoff_predictions(data)
    metrics = metric_table(predictions)
    contrasts = cutoff_contrasts(predictions)
    output = OUT.parents[1] / "output" / "benchmark-followup" / "tables"
    predictions.to_csv(OUT / "october_cutoff_predictions.csv.gz", index=False)
    counts.to_csv(output / "cutoff-thang-10-mau.csv", index=False)
    metrics.to_csv(output / "cutoff-thang-10-diem.csv", index=False)
    contrasts.to_csv(output / "cutoff-thang-10-doi-chieu.csv", index=False)
    (OUT / "october_cutoff_manifest.json").write_text(json.dumps(manifest | {
        "cutoff_start_of_test": NOVEMBER_START, "fit_count": 8,
        "test_sample": "all eligible observations after cutoff, including repeated property groups",
        "cutoff_script_sha256": digest_file(Path(__file__)),
        "model_restore_manifest": relative(control_path),
        "mae_bootstrap_draws": DRAWS, "mae_bootstrap_seed": SEED,
    }, indent=2), encoding="utf-8")
    print(counts.to_string(index=False), flush=True)
    print(metrics.loc[metrics.test_slice.eq("all")].to_string(index=False), flush=True)
    print(contrasts.to_string(index=False), flush=True)
