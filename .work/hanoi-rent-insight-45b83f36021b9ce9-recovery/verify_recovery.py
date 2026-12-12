"""Verify the recovered original population/folds; optionally refit enriched folds."""
import argparse
from hashlib import sha256
import importlib.metadata
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

import hanoi_rentals.modeling.temporal as temporal
from hanoi_rentals.features.enrichment import enrich
from hanoi_rentals.modeling.training import metrics


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--refit', action='store_true', help='Refit enriched on all eight original folds')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    assert Path(temporal.__file__).resolve().is_relative_to(root / 'src'), 'Set PYTHONPATH to this recovery folder\'s src directory.'
    version = '45b83f36021b9ce9'
    bundle = root / 'artifacts/models' / version
    metadata = json.loads((bundle / 'metadata.json').read_text())
    evaluation = json.loads((root / 'reports/temporal/evaluation.json').read_text())
    for name, expected in metadata['input']['versions'].items():
        assert importlib.metadata.version(name) == expected, f'Dependency mismatch: {name}'
    code = {name: sha256((root / 'src/hanoi_rentals' / name).read_bytes()).hexdigest()
            for name in metadata['input']['code']}
    assert code == metadata['input']['code'], 'Archived training source differs from metadata'
    data, audit = temporal.dated_population(root)
    data = enrich(data)
    ids = pd.read_csv(bundle / 'training_ids.csv', dtype=str)
    identity = ['observation_id', 'property_id', 'split_group', 'valuation_date']
    actual = data[identity].astype(str).sort_values('observation_id').reset_index(drop=True)
    expected = ids[identity].sort_values('observation_id').reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, expected)
    assert len(data) == 13354
    population = data.sort_values('observation_id').to_csv(index=False).encode()
    fingerprint = sha256(population + json.dumps({'code': code, 'variant': 'enriched'}, sort_keys=True).encode()).hexdigest()
    assert fingerprint == metadata['run_fingerprint'], f'Original population fingerprint differs: {fingerprint}'
    data.to_csv(root / 'reconstructed_training_population.csv.gz', index=False, compression='gzip')
    model_inputs = temporal.variant_frame(data, 'enriched')
    columns = list(dict.fromkeys(identity + ['price_month_vnd'] + list(metadata['feature_schema'])))
    model_inputs[columns].to_csv(root / 'training_model_inputs.csv.gz', index=False, compression='gzip')
    folds = list(temporal.chronological_folds(data))
    assert len(folds) == 8
    frames = []
    for fold, (train, valid, purged) in enumerate(folds):
        summary = dict(fold=fold, training_end=train.valuation_date.max(),
                       validation_date=valid.valuation_date.min(), validation_end=valid.valuation_date.max(),
                       training_n=len(train), validation_n=len(valid), purged_training_rows=purged, group_overlap=0)
        assert summary == evaluation['folds'][fold]
        for role, rows in [('training', train), ('validation', valid)]:
            frame = rows[identity].copy()
            frame['fold'], frame['role'] = fold, role
            frames.append(frame)
    assignments = pd.concat(frames, ignore_index=True)
    saved = pd.read_csv(root / 'reports/temporal/fold_assignments.csv', dtype=str)
    keys = ['fold', 'role', 'observation_id']
    pd.testing.assert_frame_equal(
        assignments.astype(str).sort_values(keys).reset_index(drop=True),
        saved.astype(str).sort_values(keys).reset_index(drop=True),
    )
    validation = assignments.loc[assignments.role.eq('validation')]
    assert len(validation) == 9742
    predictions = pd.read_csv(root / 'reports/temporal/predictions.csv')
    metrics_check = {}
    for variant, rows in predictions.groupby('variant'):
        assert len(rows) == len(validation)
        expected_keys = set(zip(validation.fold, validation.observation_id))
        assert set(zip(rows.fold, rows.observation_id)) == expected_keys
        score = metrics(rows.price_month_vnd, rows.prediction_vnd)
        for key, value in evaluation['comparisons'][variant]['overall'].items():
            assert np.isclose(score[key], value, rtol=1e-12, atol=1e-6), (variant, key)
        metrics_check[variant] = score
    report = dict(
        version=version, matched_original_ids=len(data), missing_original_ids=0,
        date_min=data.valuation_date.min(), date_max=data.valuation_date.max(),
        original_run_fingerprint=metadata['run_fingerprint'], reproduced_run_fingerprint=fingerprint,
        population_fingerprint_exact=True, archived_source_modules=len(code),
        archived_source_hashes_match=True, original_fold_assignments_exact=True,
        folds=len(folds), validation_predictions_per_variant=len(validation),
        saved_prediction_metrics_verified=metrics_check, audit=audit,
        model_refit_performed=False,
    )
    if args.refit:
        recomputed = []
        for fold, (train, valid, _) in enumerate(folds):
            model = temporal.estimator('enriched').fit(temporal.variant_frame(train, 'enriched'), train.price_month_vnd)
            frame = valid[['observation_id', 'valuation_date', 'price_month_vnd']].copy()
            frame['prediction_vnd'] = model.predict(temporal.variant_frame(valid, 'enriched'))
            frame['fold'] = fold
            recomputed.append(frame)
            print(json.dumps({'refit_fold': fold, 'validation_n': len(valid)}), flush=True)
        refit = pd.concat(recomputed, ignore_index=True)
        joined = refit.merge(predictions.loc[predictions.variant.eq('enriched'), ['fold', 'observation_id', 'prediction_vnd']],
                            on=['fold', 'observation_id'], suffixes=('_refit', '_original'), validate='one_to_one')
        assert len(joined) == 9742
        maximum_difference = float((joined.prediction_vnd_refit - joined.prediction_vnd_original).abs().max())
        assert maximum_difference < 1e-4, f'Prediction difference: {maximum_difference} VND'
        score = metrics(refit.price_month_vnd, refit.prediction_vnd)
        november = refit.loc[refit.valuation_date.str.startswith('2026-11')]
        november_score = metrics(november.price_month_vnd, november.prediction_vnd)
        assert len(november) == 5318
        report.update(model_refit_performed=True, refitted_enriched_metrics=score,
                      refitted_november_metrics=november_score,
                      maximum_prediction_difference_vnd=maximum_difference)
        refit.to_csv(root / 'refitted_enriched_predictions.csv.gz', index=False, compression='gzip')
    connection = sqlite3.connect((root / 'data/processed/observations.sqlite3').as_uri() + '?mode=ro', uri=True)
    assert connection.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    connection.close()
    (root / 'verification_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: value for key, value in report.items() if key not in ['saved_prediction_metrics_verified', 'audit']}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
