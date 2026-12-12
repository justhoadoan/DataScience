# Training with one observation per property group and month

We compared two versions of the app's nine-feature HGB configuration on the retrospective November 2026 holdout. The first fit used all eligible observations through 31 October. The second kept the earliest observation in each property group and month, with observation ID breaking ties on date. This removed 100 training rows, reducing the sample from 3,452 to 3,352 observations across the same 3,314 property groups.

Both fits used identical model settings and predicted the earliest November observation from each of 5,318 property groups. These groups were excluded from both training sets. The fit using all eligible observations reproduced every archived November prediction for model configuration `45b83f36021b9ce9` to within 0.000000004 VND per month.

| November test sample | Observations | MAE with all rows | MAE with one row per group and month | WAPE with all rows | WAPE with one row per group and month |
| --- | ---: | ---: | ---: | ---: | ---: |
| Overall | 5,318 | 1,637,308 | 1,647,853 | 20.788% | 20.922% |
| Apartments | 3,029 | 2,260,849 | 2,281,099 | 20.668% | 20.853% |
| Rooms | 2,289 | 812,185 | 809,889 | 21.243% | 21.183% |

MAE is in VND per month. Selecting one row per group and month raised overall MAE by **10,546 VND per month** (95% interval **4,890 to 16,173**) and WAPE by **0.134 percentage points** (95% interval **0.062 to 0.205**). Apartment MAE rose by 20,250 VND per month. The interval for the room MAE difference includes zero. The intervals use 10,000 paired bootstrap samples of November property groups, drawn within each property type with both fits held fixed.

The fit using all earlier observations had the lower error on this November holdout. The app bundle was later set to use the report's 9,880-observation training population for consistency with the course project. The cutoff comparison covers one historical test month.

[Exact metrics](november-training-policy-metrics.csv) · [Training coverage](november-training-policy-coverage.csv) · [Bootstrap intervals](november-training-policy-bootstrap.csv) · [Run metadata](november-training-policy-manifest.json)
