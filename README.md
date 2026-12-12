# Hanoi Rent Insight

Hanoi Rent Insight estimates monthly asking rent for apartments and rooms in Hanoi. FastAPI runs the saved prediction model, and React provides the estimator and monthly market comparison.

Live app: [hanoi-rent-insight.vercel.app](https://hanoi-rent-insight.vercel.app).

## Run the app

Use Python 3.12, Node.js 22.12 or later, and npm. Run commands from the repository root.

```bash
./scripts/run_local.sh
```

The script installs the locked dependencies, builds the frontend and starts the backend. The repository includes the selected model bundle, so the app can start without retraining. If the model registry is missing, the script runs training first.

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). To use a different port, run `PORT=8080 ./scripts/run_local.sh`.

### Manual setup

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.lock
.venv/bin/python -m pip install --no-deps -e .
cd frontend
npm ci
npm run build
cd ..
.venv/bin/python -m hanoi_rentals.cli serve
```

### Docker

```bash
docker compose up --build
```

The container serves the app on [http://127.0.0.1:8000](http://127.0.0.1:8000), bound to the local machine. It includes the frontend and selected model bundle. Stop it with `docker compose down`.

### Vercel

Deploy from the repository root. Vercel uses Python 3.12, builds the React frontend and loads the FastAPI application exported by `app.py`. The estimator and market API share the frontend's domain.

```bash
npx vercel login
npx vercel link --project hanoi-rent-insight
npx vercel deploy --prod
```

The upload includes model `efa98763b584d088` and its serving files. Collection data and experiment outputs stay local. The app starts from the saved bundle. Check `/api/health` after deployment to confirm the loaded model version.

Git-triggered deployments are disabled in `vercel.json`; publish updates manually with the CLI.

## What the app does

**Rent estimator** accepts property type, district, usable area, bedrooms, furnishing and an estimate date. Ward/commune and bathrooms are available under More property details. Apartments also have an optional Project / development field. Leave uncertain details unspecified; use zero bedrooms only for an explicit studio.

Choose a district, then a ward, then a project. The project list includes only recorded matches for the selected district and ward. Changing the district or ward clears the previous project. If a ward has no project choices, an estimate is still available with the project unspecified. Switching to Room hides the project field and clears its value.

The estimate date defaults to today in Hanoi. The allowed window starts on the first day of the current month and ends on the last day of the second following month. An accepted future date does not establish forecast accuracy. Dates beyond the model's observed data use its last learned price level.

**Market overview** compares apartments and rooms across 13 posting months, November 2025 through November 2026. Selecting a month in the dropdown or chart updates the district table. The table shows median rent and the middle 50% of asking prices. Groups need at least ten observations to appear.

Market summaries use audited prices grouped by advertisement posting date. A price may have been captured later than its posting date, so the chart is a descriptive sample comparison, not a historical rent index. The bundled `market.json` supplies these summaries without requiring local raw data.

Both views support Light, Dark and System appearance. The estimator retains submitted inputs and marks a result stale when those inputs are edited.

## The selected model

This checkout serves model `efa98763b584d088`, a histogram gradient boosting estimator fitted on the 9,880 property-group and month representatives used in the report. It predicts log rent and constrains predictions to be nondecreasing with area and bedrooms while other inputs stay fixed. Its nine input fields cover property type, district, area, bedrooms, furnishing, valuation date, ward or commune, project and bathrooms. Room requests use `Unknown` for project. Time is represented as elapsed days.

`artifacts/registry.json` keeps two selections:

| Field | Purpose |
| --- | --- |
| `serving_model` | The model explicitly selected for the app. |
| `champion` | The model approved by the standard benchmark procedure. |

The serving resolver prefers `serving_model`. Removing that field restores champion serving after a restart. Standard training can update the champion without replacing the explicit app selection.

The enriched bundle lives under `artifacts/models/`, so local and Docker startup use the same files. The service checks the model checksum, dependency versions and layout policy before loading it. Restart the backend after changing the selected bundle or its saved market export.

The bundle stores project ward associations in `property_options`. These associations come from project and ward values recorded together in apartment training rows. The previous bundle uses the checksum-verified `project_wards.json` supplement.

The published bundle includes aggregate district comparisons. A local `support.json` adds area- and bedroom-specific evidence when available. The observation-level support files and training IDs stay local.

The estimator's **Model evaluation** details and `GET /api/model` show the course report's HGB result, **1.586 million VND/month MAE** on 9,880 observations across 35 within-month folds. Each fold fits its own model on the same nine input attributes. The bundled checkpoint's retrospective chronological evaluation records **2.045 million VND/month MAE** on 9,742 scored observations.

Reproduce the report benchmark with the team's prepared observation CSV.

~~~powershell
python -m hanoi_rentals.modeling.hgb9 .work/path-to/training_model_inputs.csv.gz
~~~

Add `--predictions .work/hgb9-monthly-predictions.csv` to save the held-out predictions.

The bundled model was selected to match the report's training population. In the [November cutoff comparison](report/results/benchmark/november-training-policy.md), retaining all earlier observations gave lower MAE. The reported 1.586 million VND/month is the out-of-fold MAE across 35 same-month folds. The 1.439 million VND/month training MAE describes the final fit on all 9,880 observations. Estimates describe advertised monthly rent, which can differ from agreed rent and additional fees.

## API

| Method and path | Returns |
| --- | --- |
| `GET /api/health` | Service status and loaded model version. |
| `GET /api/schema` | Supported fields, wards, projects with their `ward_keys`, and date limits. |
| `POST /api/predict` | Monthly rent estimate and its input/model context. |
| `GET /api/model` | Feature schema, model version and saved evaluation metrics. |
| `GET /api/market` | Overall and monthly market summaries. |
| `GET /metrics` | Process request counts and durations. |

The backend validates requests independently of the browser. A specified project requires an Apartment request and a matching ward in the selected district. Room requests must leave the project unspecified. Invalid inputs return 422 with field-specific errors; an unavailable model returns 503. The frontend cancels superseded requests and ignores obsolete responses so an older estimate cannot overwrite a newer one.

For example, the bundled data associates Hoàng Thành Tower with Lê Đại Hành in Hai Bà Trưng. A request pairing that project with Bạch Mai is rejected. Both optional location fields can be left as `Unknown` when the user is unsure.

## Frontend development

Start the backend in one terminal:

```bash
.venv/bin/python -m hanoi_rentals.cli serve
```

Start Vite in another terminal after installing the frontend dependencies:

```bash
cd frontend
npm run dev
```

Open the address printed by Vite. Its proxy forwards `/api` and `/metrics` to port 8000. A backend started on another port needs a matching proxy configuration.

## Collect data

The collection window is 1 November 2025 through 30 November 2026, covering 13 calendar months. Crawl arguments filter posting dates. A fresh response records the day its price was observed; fetching an old advertisement today does not recover its historical price.

A fresh crawl downloads from the network. Omit `--max-pages` to traverse all accessible pages:

```bash
.venv/bin/python -m hanoi_rentals.cli crawl --since 2025-11-01 --until 2026-11-30
.venv/bin/python -m hanoi_rentals.cli backfill-archives --since 2025-11-01 --until 2026-11-30
```

Nhatot and Phongtro123 are the default live sources. Alonhadat has an adapter, but robot verification or access failures are reported as incomplete collection. Reaching the end of an accessible feed does not prove complete historical coverage.

### Resume a crawl

Use the interrupted run's ID and the same date, source, category and starting-page options. Retain that run's raw responses and receipts:

```bash
.venv/bin/python -m hanoi_rentals.cli crawl --since 2025-11-01 --until 2026-11-30 --resume RUN_ID
```

Resume verifies response hashes and request identities before replaying cached bytes. It retains the original observation date. Use `--sources nhatot` or `--categories nha_tro` to narrow collection.

### Phongtro123

To fetch Hanoi apartments and rooms from this source:

```bash
.venv/bin/python -m hanoi_rentals.cli crawl --sources phongtro123 --since 2025-11-01 --until 2026-11-30
```

For a bounded room crawl, this example requests seven pages starting at page 52:

```bash
.venv/bin/python -m hanoi_rentals.cli crawl --sources phongtro123 --categories nha_tro --since 2025-11-01 --until 2025-11-30 --start-page 52 --max-pages 7
```

Page positions can shift as advertisements change. Resume with the same starting page and filters.

## Train and evaluate

`eda` audits the snapshot and generates analysis outputs. `train` runs audit, EDA, fitting and evaluation, then applies the promotion policy. These commands use existing data; a new crawl is a separate operation unless invoked through `refresh`.

The dated experiments need retained observations or verified archive evidence within the collection window. Live retrieval after the deadline cannot create an earlier price observation. This sequence shows a bounded crawl and an isolated date-feature run:

```bash
.venv/bin/python -m hanoi_rentals.cli replay-observations
.venv/bin/python -m hanoi_rentals.cli crawl --since 2025-11-01 --until 2026-11-30 --max-pages 3
.venv/bin/python -m hanoi_rentals.cli train-temporal
.venv/bin/python -m hanoi_rentals.cli --root .work/temporal-preview serve --port 8001
```

Open [http://127.0.0.1:8001](http://127.0.0.1:8001) when training reports `preview_ready`. A new experiment writes its own preview registry and leaves the default app's `serving_model` unchanged.

Use `.venv/bin/python -m hanoi_rentals.cli train-temporal --enriched` to compare recovered area, bedroom and furnishing values plus ward, development and bathrooms. Recovery uses each observation's matching archived text. Missing fields remain unknown, ward keys stay source-specific, and extraction provenance is excluded from the predictor. When ward names coincide in a district, the form uses the most observed source-specific key. The command exports the requested enriched trial even if its score is worse.

Temporal folds train on earlier observations and remove property groups found in later validation data. Variants share the same evaluation cases. `temporal-coverage` reports the monthly inventory; `evaluate-temporal` summarizes November results in `reports/temporal/november_evaluation.json`. The older `evaluate-temporal-holdout` command is an alias for the same retrospective assessment.

The standard promotion procedure uses `config/promotion.json`. Candidates must satisfy data and error budgets and show sufficient improvement over the benchmark champion, including a positive 95% paired-bootstrap lower bound when required. Passing that procedure updates `champion`; it does not replace a pinned `serving_model`.

## Check changes

Run the backend tests with `.venv/bin/python -m unittest discover -s tests -v`. Build the frontend with `npm run build` from `frontend/`. Tests cover request validation, serving selection, crawler boundaries, feature parity and monthly aggregation, including invalid dates and empty periods.

## Code layout

| Path | Responsibility |
| --- | --- |
| `src/hanoi_rentals/cli.py` | Command-line entry point. |
| `src/hanoi_rentals/ingestion/` | Source requests, parsing, pagination and captured observations. |
| `src/hanoi_rentals/analysis/` | Price/scope audit, EDA and analysis outputs. |
| `src/hanoi_rentals/features/` | Property extraction, date representation and shared input rules. |
| `src/hanoi_rentals/modeling/` | Estimators, comparisons, chronological validation and diagnostics. |
| `src/hanoi_rentals/operations/` | Pipeline stages, registry, market summaries and saved state. |
| `src/hanoi_rentals/serving/` | FastAPI loading, validation and prediction routes. |
| `frontend/src/` | React views, form state, themes and styles. |
| `artifacts/` | Model registry and saved bundles. |
| `config/` | Evaluation policy and feature references. |
| `data/` | Collection, audit and training inputs. |
| `reports/` | Generated experiment outputs and figures. |
| `scripts/` | Startup and operational utilities. |

`src/hanoi_rentals/paths.py` defines shared repository paths. Raw archives, intermediate outputs and most experiment results stay local; the app's selected bundle is included in version control.
