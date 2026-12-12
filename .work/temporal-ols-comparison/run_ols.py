from pathlib import Path
import sys,json,time
from unittest.mock import patch
import numpy as np,pandas as pd
from sklearn.linear_model import LinearRegression

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'.work/temporal-same-period-full'))
import compare_all_periods as cv
base=cv.original
archived=base.bench.original
OUT=Path(__file__).resolve().parent; OUT.mkdir(exist_ok=True)
pop,source,digest,fingerprint,deps=base.read_population()
folds,assignments,coverage,counts=cv.build_folds(pop)
eligible=set(coverage.loc[coverage.status.eq('both_types'),'period'])
assignments=assignments[assignments.period.isin(eligible)].copy()
frozen=pd.read_csv(ROOT/'.work/temporal-same-period-extended/validation_assignments.csv')
frozen=frozen[frozen.period.isin(eligible)].copy()
cols=list(frozen.columns)
pd.testing.assert_frame_equal(assignments[cols].sort_values(['period','fold','observation_id']).reset_index(drop=True),frozen[cols].sort_values(['period','fold','observation_id']).reset_index(drop=True),check_dtype=False)
assert len(assignments)==18571 and assignments.period.nunique()==14
ridge=pd.read_csv(ROOT/'.work/temporal-experiment-sequence/analysis/family_and_split.csv')
ridge=ridge[ridge.variant.eq('ridge_pooled')].set_index('grain')
assert int(ridge.loc['month','validation_n'])==9880 and int(ridge.loc['quarter','validation_n'])==8691
import hanoi_rentals.modeling.training as training
preds=[]; coverage_rows=[]; rank_rows=[]; started=time.perf_counter()
with patch.object(training,'Ridge',LinearRegression):
 for period,grain in zip(coverage.period,coverage.grain):
  if period not in eligible: continue
  for fold,train,valid in folds[period]:
   model=archived.make_model('recovered').set_params(family='ridge',params={})
   assert len(model.features)==6,model.features
   model.fit(train,train.price_month_vnd)
   reg=model.pipeline_.named_steps['regressor']
   rank_rows.append({'period':period,'fold':fold,'rank':int(reg.rank_),'n_design_columns':int(reg.n_features_in_),'n_singular_values':int(len(reg.singular_)),'smallest_singular':float(np.min(reg.singular_)),'largest_singular':float(np.max(reg.singular_))})
   raw=model.predict_raw(valid); predicted=model.predict(valid)
   assert len(predicted)==len(valid) and np.isfinite(predicted).all()
   rows=base.make_predictions(valid,period,fold,'ols_pooled',predicted,np.zeros(len(valid),dtype=bool));preds.append(rows)
   coverage_rows.append({'period':period,'grain':grain,'fold':fold,'train_n':len(train),'validation_n':len(valid),'raw_prediction_min':float(raw.min()),'raw_prediction_max':float(raw.max()),'predictions_over_50m':int((predicted>50_000_000).sum())})
  print(f'{period} complete ({len(folds[period])} fits)',flush=True)
P=pd.concat(preds,ignore_index=True)
prior=pd.read_csv(ROOT/'.work/temporal-same-period-full/02-models/predictions.csv.gz')
prior=prior[prior.period.isin(eligible)]
R=pd.concat([prior,P],ignore_index=True)
scores,fold_metrics=base.summarize(R,assignments)
scores=scores[scores.variant.eq('ols_pooled')].copy()
scopes=coverage[['period','grain','status']]
scores=scores.merge(scopes,on='period',validate='many_to_one')
scores.to_csv(OUT/'comparison.csv',index=False)
P.to_csv(OUT/'predictions.csv.gz',index=False,compression='gzip')
pd.DataFrame(coverage_rows).to_csv(OUT/'prediction_range.csv',index=False)
pd.DataFrame(rank_rows).to_csv(OUT/'design_rank.csv',index=False)
report={'source_fingerprint':fingerprint,'model_inputs_sha256':digest,'features':list(archived.make_model('recovered').features),'family':'LinearRegression OLS replacing Ridge estimator only; original fold-fitted preprocessing and log target retained','months':9,'month_folds':35,'month_validation_n':9880,'quarters':5,'quarter_folds':25,'quarter_validation_n':8691,'fits':60,'rank_deficient_designs':int(sum(r['rank']<r['n_design_columns'] for r in rank_rows)),'max_prediction_vnd':float(P.prediction_vnd.max()),'min_prediction_vnd':float(P.prediction_vnd.min()),'predictions_over_50m':int((P.prediction_vnd>50_000_000).sum()),'seconds':round(time.perf_counter()-started,2)}
(OUT/'run.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
print(scores.to_string(index=False),flush=True);print(json.dumps(report),flush=True)
