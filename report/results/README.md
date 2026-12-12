# Summary tables for the Hanoi Rent Insight report

## Exploratory data analysis

The [EDA tables](eda/) describe the 9,880 held-out observations shown in Chapter 4. Each observation represents one property group in a given month. The district table includes districts with at least 30 observations per property type, matching the report figure. Rent quantiles in these tables are in million VND per month. The [EDA script](../../output/eda-sample-comparison/run.py) computes the tables from the recovered sample and benchmark fold assignments.

## Benchmark and feature experiments

| Table | Report coverage |
| --- | --- |
| [Monthly coverage](benchmark/monthly-coverage.csv) | Counts before and after taking one representative per property group and month. The nine months marked `both_types` supply the main benchmark. |
| [Fold counts](benchmark/fold-counts.csv) | Training and held-out counts by property type for all 35 folds in the main benchmark. |
| [Main model scores](benchmark/main-model-scores.csv) | Median baselines and six-input regressors in Section 6.1. Each held-out observation receives equal weight in the overall MAE. |
| [HGB feature results](benchmark/hgb-feature-results.csv) and [RF–HGB comparison](benchmark/rf-hgb-dau-vao.csv) | Results on the same 35 folds for the input configurations discussed in Section 6.2. |
| [Grouped mean and median](benchmark/mean-median-6-9.csv) and [bootstrap intervals](benchmark/mean-median-9-vs-6-bootstrap.csv) | Summary scores, matching counts and intervals in Appendix B.1. |
| [Monthly HGB and median scores](benchmark/median9-hgb9-monthly.csv) | Nine-input scores on the same monthly test rows in Section 6.3. |
| [November cutoff](benchmark/november-cutoff-by-group.csv) | Section 6.4 and Appendix B.5. Each score uses the earliest eligible observation from each of the same 5,318 November property groups. Observation ID breaks ties on date. Use `training_rows` for the training counts in Section 6.4 and `training_property_groups` for the counts in Appendix B.5. |
| [November training-row comparison](benchmark/november-training-policy.md) | Compares all eligible pre-cutoff observations with one observation per group and month, scored on the same November groups. |

Benchmark MAE columns ending in `_vnd` are in VND per month. Divide by one million to compare them with the PDF. The November cutoff table uses the same test groups for both training windows. The `group_disjoint` split excludes those groups from training. The `date_only` split permits earlier observations from them.

The [reproduction guide](../README.md) lists the scripts and the recovered inputs needed to rerun the experiments from individual observations.
