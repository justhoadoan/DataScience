# Hanoi Rent Insight report experiments

This directory contains the Python used to generate the report figures and summarize the grouped baselines. The benchmark scripts retain their original paths under `.work/` so the pointers in the report and the imports between the original scripts still resolve. `output/eda-sample-comparison/run.py` compares the eligible sample with the exact held-out sample.

The [summary tables](results/) contain the aggregate figures reported in the PDF.

## Environment and inputs

Run the commands from the repository root using Python with the dependencies in `requirements.lock`. The benchmarks check the archived model dependency versions and, where available, compare fold assignments and source checksums with the saved run.

Use the recovered release `.work/hanoi-rent-insight-45b83f36021b9ce9-recovery/` as benchmark input. It supplies the recovered `src/` snapshot, model metadata, `SHA256SUMS`, and `training_model_inputs.csv.gz`. The EDA scripts also need `reconstructed_training_population.csv.gz`. Run scripts that import archived model code with the recovery directory's `src/` on `PYTHONPATH`. The versioned model and archived training code are under `artifacts/models/45b83f36021b9ce9/`.

Several checks consume predictions, validation assignments and manifests from earlier stages. Preserve the stage directory structure when using a saved run. For example, the EDA sample comparison uses `period_coverage.csv` and `validation_assignments.csv` from `.work/temporal-same-period-extended/`. The scripts are versioned here. Recovered listing data, per-observation predictions and generated outputs require the corresponding experiment inputs or saved run.

## Entry points

| Analysis | Command or script |
| --- | --- |
| Report EDA for 13,354 eligible and 9,880 scored observations | `python output/eda-sample-comparison/run.py` |
| Report figures, including the group-level November distribution | `python report/generate_figures.py` |
| Same-month splits, reference estimates, and tree models | `.work/temporal-same-period/compare_same_period.py`, `.work/temporal-same-period-full/compare_all_periods.py`, `.work/temporal-same-period-extended/compare_prior_models.py` |
| Ordinary and polynomial regression | `.work/temporal-ols-comparison/run_ols.py`, `.work/temporal-polynomial-regression/run_poly.py` |
| HGB feature comparison | `.work/temporal-experiment-sequence/feature/compare_ward.py`, `.work/temporal-experiment-sequence/summarize_sequence.py` |
| Grouped mean and median, then the monthly summary | `.work/benchmark-followup/run_grouped_baselines_6_9.py`, `report/summarize_grouped_baselines.py` |
| Date encoding, target scale, RF feature comparison and November cutoff | `.work/benchmark-followup/run_model_followup.py` (stages `restore`, `time` and `target`), `run_rf_input_ablation.py`, `run_october_cutoff.py` in the same directory |
| Monthly leaf-size diagnostics and relative error by property type | `.work/benchmark-followup/check_hgb_monthly_leaves.py`, `feb_median_diagnostic.py`, `test_area_wape.py` in the same directory |
| November cutoff with one training observation per group and month | `python .work/cutoff-training-group-month-comparison/run.py` |
| Final app fit on the 9,880 benchmark observations | Run `.work/app-9880-candidate/run.py`, then run `.work/app-9880-candidate/prepare_release.py` with the candidate version printed by the first command. |

The November cutoff runner saves predictions for eligible observations. The report figure selects the earliest November observation per property group and checks those representatives against the benchmark assignments.
