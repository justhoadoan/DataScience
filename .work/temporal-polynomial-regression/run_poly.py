from pathlib import Path
import sys, json, time
import numpy as np, pandas as pd
from sklearn.linear_model import Ridge
from sklearn.preprocessing import StandardScaler
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'.work/temporal-same-period-full'))
import compare_all_periods as cv
base=cv.original; archived=base.bench.original
OUT=Path(__file__).resolve().parent
pop,source,digest,fingerprint,deps=base.read_population()
folds,assignments,coverage,counts=cv.build_folds(pop)
eligible=set(coverage.loc[coverage.status.eq('both_types'),'period'])
assignments=assignments[assignments.period.isin(eligible)].copy()
frozen=pd.read_csv(ROOT/'.work/temporal-same-period-extended/validation_assignments.csv')
frozen=frozen[frozen.period.isin(eligible)].copy(); cols=list(frozen.columns)
key=['period','fold','observation_id']
pd.testing.assert_frame_equal(assignments[cols].sort_values(key).reset_index(drop=True),frozen[cols].sort_values(key).reset_index(drop=True),check_dtype=False)
assert len(assignments)==18571 and assignments.period.nunique()==14
saved=pd.read_csv(ROOT/'.work/temporal-same-period-extended/03-previous-rf-ridge/predictions.csv.gz')
saved=saved[(saved.period.isin(eligible)) & saved.variant.eq('ridge_pooled')]
assert len(saved)==18571 and not saved.duplicated(['period','fold','observation_id']).any()
variants=['poly_area2','poly_area2_area_by_apartment']; predrows=[]; started=time.perf_counter(); controls=0; ranges=[]
for period,grain in zip(coverage.period,coverage.grain):
 if period not in eligible: continue
 for fold,train,valid in folds[period]:
  assert set(train.split_group).isdisjoint(valid.split_group)
  model=archived.make_model('recovered').set_params(family='ridge',params={'alpha':10})
  assert model.target=='log'
  model.fit(train,train.price_month_vnd)
  prep=model.pipeline_.named_steps['preprocess']
  Xtr=prep.transform(model._frame(train)); Xva=prep.transform(model._frame(valid))
  original=np.exp(model.pipeline_.named_steps['regressor'].predict(Xva))
  assert np.isfinite(original).all()
  prior=saved[(saved.period==period)&(saved.fold==fold)].sort_values('observation_id')
  check=base.make_predictions(valid,period,fold,'ridge_pooled',original,np.zeros(len(valid),dtype=bool)).sort_values('observation_id')
  np.testing.assert_allclose(check.prediction_vnd.to_numpy(),prior.prediction_vnd.to_numpy(),rtol=1e-9,atol=1e-5); controls+=1
  # area is first numeric output: imputed/scaled area column; preserve original design unchanged
  area_tr=np.asarray(Xtr)[:,0]; area_va=np.asarray(Xva)[:,0]
  cat_tr=train.category.eq(base.bench.APARTMENT).to_numpy(dtype=float); cat_va=valid.category.eq(base.bench.APARTMENT).to_numpy(dtype=float)
  for name,extra_tr,extra_va in [
   (variants[0],np.column_stack([area_tr**2]),np.column_stack([area_va**2])),
   (variants[1],np.column_stack([area_tr**2,area_tr*cat_tr]),np.column_stack([area_va**2,area_va*cat_va]))]:
   scaler=StandardScaler().fit(extra_tr); et=scaler.transform(extra_tr); ev=scaler.transform(extra_va)
   reg=Ridge(alpha=10).fit(np.column_stack([Xtr,et]),np.log(train.price_month_vnd.to_numpy()))
   logpred=reg.predict(np.column_stack([Xva,ev])); yp=np.exp(logpred)
   assert np.isfinite(logpred).all() and np.isfinite(yp).all()
   rows=base.make_predictions(valid,period,fold,name,yp,np.zeros(len(valid),dtype=bool)); predrows.append(rows)
   ranges.append({'period':period,'fold':fold,'variant':name,'pred_min':float(yp.min()),'pred_max':float(yp.max()),'over_50m':int((yp>50e6).sum())})
 print(f'{period} complete',flush=True)
P=pd.concat(predrows,ignore_index=True); allpred=pd.concat([saved,P],ignore_index=True)
scores,foldmetrics=base.summarize(allpred,assignments); scores=scores[scores.variant.isin(variants)].merge(coverage[['period','grain','status']],on='period',validate='many_to_one')
P.to_csv(OUT/'predictions.csv.gz',index=False,compression='gzip'); scores.to_csv(OUT/'period_type_mae.csv',index=False); foldmetrics.to_csv(OUT/'fold_metrics.csv',index=False); pd.DataFrame(ranges).to_csv(OUT/'prediction_ranges.csv',index=False)
# aggregate weighted by listing count and category metrics
agg=scores.groupby(['grain','variant'],as_index=False).apply(lambda g: pd.Series({'period_count':g.period.nunique(),'validation_n':int(g.validation_n.sum()),'weighted_mae_vnd':float((g.mae_vnd*g.validation_n).sum()/g.validation_n.sum())}),include_groups=False).reset_index(drop=True)
agg.to_csv(OUT/'aggregate_mae.csv',index=False)
report={'source_fingerprint':fingerprint,'model_inputs_sha256':digest,'dependencies':deps,'folds':60,'months':9,'month_validation_n':9880,'quarters':5,'quarter_validation_n':8691,'control_prediction_folds_validated':controls,'ridge_alpha':10,'target':'log(price_month_vnd)','feature_variants':variants,'design':'original fitted archived preprocessing; appended train-only standardized z_area^2, and additionally z_area*apartment indicator for variant B','max_prediction_vnd':float(P.prediction_vnd.max()),'min_prediction_vnd':float(P.prediction_vnd.min()),'predictions_over_50m':int((P.prediction_vnd>50e6).sum()),'seconds':round(time.perf_counter()-started,2)}
(OUT/'run.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf8')
print(agg.to_string(index=False)); print(scores[['period','grain','variant','validation_n','mae_vnd']].to_string(index=False)); print(json.dumps(report))

