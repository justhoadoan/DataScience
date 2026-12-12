import { ArrowRight, Info, LoaderCircle, ChevronDown } from "lucide-react";
import type { Schema, Model } from "../types";
import { useEstimate } from "../useEstimate";
import { count, money, fullDate } from "../format";
import LayoutPreview from "./LayoutPreview";

const categoryName = (value: string) =>
  value === "can_ho_chung_cu" ? "Apartment" : "Room";
const calendarDate = fullDate;
const bathroomName = (value: string | number) =>
  `${value} bathroom${Number(value) === 1 ? "" : "s"}`;
const bedroomName = (value: string) =>
  value === ""
    ? "Bedrooms not specified"
    : value === "0"
      ? "Studio · no separate bedroom"
      : `${value} separate bedroom${value === "1" ? "" : "s"}`;

export default function EstimatorWorkspace({
  schema,
  model,
}: {
  schema: Schema | null;
  model: Model | null;
}) {
  const {
    draft,
    update,
    estimate,
    submitted,
    busy,
    errors,
    submit,
    stale,
    maximum,
    invalidLayout,
    valuationDates,
  } = useEstimate(schema);
  const fields = model?.category_feature_schema[draft.category] || [];
  const reportBenchmark = model?.report_benchmark;
  const bedroomUsed = fields.includes("bedrooms_analysis");
  const sparseBedrooms =
    model?.feature_schema.includes("bedrooms_analysis") && !bedroomUsed;
  const showProject =
    draft.category === "can_ho_chung_cu" &&
    !!schema?.optional.includes("project_id");
  const projects =
    schema?.property_options?.projects?.filter(
      (project) =>
        project.districts.includes(draft.district) &&
        project.ward_keys?.includes(draft.ward_key),
    ) || [];
  const projectHelp = !draft.district
    ? "Choose a district and ward to see projects."
    : draft.ward_key === "Unknown"
      ? "Choose a ward to see projects."
      : projects.length
        ? "Projects listed in the selected ward."
        : "No projects in our data for this ward. You can still get an estimate.";
  return (
    <>
      <div className="screen-heading">
        <div>
          <h1>Rental estimate</h1>
          <p>Get a monthly rent estimate for an apartment or room in Hanoi.</p>
        </div>
      </div>
      <div className="workspace-grid">
        <form
          className="panel property-form"
          onSubmit={submit}
          noValidate
          aria-busy={busy}
        >
          <div className="panel-heading">
            <h2>Property details</h2>
            <span>* Required</span>
          </div>
          <fieldset className="category-field">
            <legend>Property type *</legend>
            <div className="category-options">
              {(
                schema?.categories || [
                  { value: "can_ho_chung_cu", label: "Apartment" },
                  { value: "nha_tro", label: "Room" },
                ]
              ).map((c) => (
                <label
                  className={
                    draft.category === c.value
                      ? "category-option selected"
                      : "category-option"
                  }
                  key={c.value}
                >
                  <input
                    type="radio"
                    name="category"
                    value={c.value}
                    checked={draft.category === c.value}
                    onChange={() =>
                      update("category", c.value as typeof draft.category)
                    }
                  />
                  <span>{c.label}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <div className="form-grid">
            <div className="field">
              <label htmlFor="district">District *</label>
              <div className="select-wrap">
                <select
                  id="district"
                  value={draft.district}
                  onChange={(e) => update("district", e.target.value)}
                  required
                  aria-invalid={!!errors.district}
                  aria-describedby={
                    errors.district ? "district-error" : undefined
                  }
                >
                  <option value="">Select a district</option>
                  {schema?.districts.map((d) => (
                    <option key={d}>{d}</option>
                  ))}
                </select>
                <ChevronDown size={15} />
              </div>
              {errors.district && (
                <p id="district-error" className="field-error">
                  {errors.district}
                </p>
              )}
            </div>
            <div className="field">
              <label htmlFor="area">Usable area *</label>
              <div className="number-wrap">
                <input
                  id="area"
                  type="number"
                  inputMode="decimal"
                  min="6"
                  max="500"
                  step="0.1"
                  value={draft.area}
                  onChange={(e) => update("area", e.target.value)}
                  required
                  aria-invalid={!!errors.area_m2}
                  aria-describedby={errors.area_m2 ? "area-error" : "area-help"}
                />
                <span>m²</span>
              </div>
              <p id="area-help" className="field-help">
                Enter the area of the unit you want to rent.
              </p>
              {errors.area_m2 && (
                <p id="area-error" className="field-error">
                  {errors.area_m2}
                </p>
              )}
            </div>
            <div className="field">
              <label htmlFor="bedrooms">
                Bedrooms <span className="optional-label">Optional</span>
              </label>
              <div className="select-wrap">
                <select
                  id="bedrooms"
                  value={draft.bedrooms}
                  onChange={(e) => update("bedrooms", e.target.value)}
                  aria-invalid={invalidLayout || !!errors.bedrooms}
                  aria-describedby="bedrooms-help bedrooms-error"
                >
                  <option value="">Not specified</option>
                  <option value="0">0 (studio)</option>
                  {Array.from({ length: maximum }, (_, i) => (
                    <option key={i + 1} value={String(i + 1)}>
                      {i + 1} separate bedroom{i === 0 ? "" : "s"}
                    </option>
                  ))}
                  {invalidLayout && (
                    <option value={draft.bedrooms} disabled>
                      {draft.bedrooms} bedrooms (exceeds area limit)
                    </option>
                  )}
                </select>
                <ChevronDown size={15} />
              </div>
              <p id="bedrooms-help" className="field-help">
                Choose 0 for a studio with no separate bedroom.
              </p>
              {(invalidLayout || errors.bedrooms) && (
                <p id="bedrooms-error" role="alert" className="field-error">
                  {errors.bedrooms ||
                    `For ${draft.area} m², this app allows up to ${maximum} separate bedrooms.`}
                </p>
              )}
            </div>
            <div className="field">
              <label htmlFor="furnishing">
                Furnishing <span className="optional-label">Optional</span>
              </label>
              <div className="select-wrap">
                <select
                  id="furnishing"
                  value={draft.furnishing}
                  onChange={(e) => update("furnishing", e.target.value)}
                >
                  {(
                    schema?.furnishing || [
                      { value: "Unknown", label: "Not specified" },
                    ]
                  ).map((f) => (
                    <option key={f.value} value={f.value}>
                      {f.label}
                    </option>
                  ))}
                </select>
                <ChevronDown size={15} />
              </div>
            </div>
            {valuationDates && (
              <div className="field">
                <label htmlFor="valuation_date">Estimate date</label>
                <input
                  id="valuation_date"
                  type="date"
                  min={valuationDates.min}
                  max={valuationDates.max}
                  value={draft.valuation_date || valuationDates.today}
                  onChange={(event) =>
                    update("valuation_date", event.target.value)
                  }
                  aria-invalid={!!errors.valuation_date}
                  aria-describedby={
                    errors.valuation_date
                      ? "valuation-date-error valuation-date-help"
                      : "valuation-date-help"
                  }
                />
                <p id="valuation-date-help" className="field-help">
                  Choose between {calendarDate(valuationDates.min)} and{" "}
                  {calendarDate(valuationDates.max)} (Hanoi time).
                </p>
                {errors.valuation_date && (
                  <p
                    id="valuation-date-error"
                    className="field-error"
                    role="alert"
                  >
                    {errors.valuation_date}
                  </p>
                )}
              </div>
            )}
            {schema?.optional.some((field) =>
              ["ward_key", "bathrooms"].includes(field) ||
              (field === "project_id" && showProject),
            ) && (
              <details className="property-details">
                <summary>
                  More property details <span>Optional</span>
                  <small>
                    {showProject
                      ? "Ward, project and bathrooms"
                      : "Ward and bathrooms"}
                  </small>
                </summary>
                <div className="form-grid">
                  {schema?.optional.includes("ward_key") && (
                    <div className="field">
                      <label htmlFor="ward_key">
                        Ward / commune{" "}
                        <span className="optional-label">Optional</span>
                      </label>
                      <div className="select-wrap">
                        <select
                          id="ward_key"
                          value={draft.ward_key}
                          onChange={(e) => update("ward_key", e.target.value)}
                          disabled={!draft.district}
                          aria-invalid={!!errors.ward_key}
                          aria-describedby={
                            errors.ward_key ? "ward-key-error" : undefined
                          }
                        >
                          <option value="Unknown">Not specified</option>
                          {schema.property_options?.wards
                            ?.filter((w) => w.district === draft.district)
                            .map((w) => (
                              <option key={w.value} value={w.value}>
                                {w.label}
                              </option>
                            ))}
                        </select>
                        <ChevronDown size={15} />
                      </div>
                      {errors.ward_key && (
                        <p
                          id="ward-key-error"
                          className="field-error"
                          role="alert"
                        >
                          {errors.ward_key}
                        </p>
                      )}
                    </div>
                  )}
                  {showProject && (
                    <div className="field">
                      <label htmlFor="project_id">
                        Project / development{" "}
                        <span className="optional-label">Optional</span>
                      </label>
                      <div className="select-wrap">
                        <select
                          id="project_id"
                          value={draft.project_id}
                          onChange={(e) => update("project_id", e.target.value)}
                          disabled={
                            !draft.district ||
                            draft.ward_key === "Unknown" ||
                            !projects.length
                          }
                          aria-invalid={!!errors.project_id}
                          aria-describedby={
                            errors.project_id
                              ? "project-help project-id-error"
                              : "project-help"
                          }
                        >
                          <option value="Unknown">
                            {draft.ward_key === "Unknown"
                              ? "Choose a ward first"
                              : "Not specified"}
                          </option>
                          {projects.map((p) => (
                            <option key={p.value} value={p.value}>
                              {p.label}
                            </option>
                          ))}
                        </select>
                        <ChevronDown size={15} />
                      </div>
                      <p id="project-help" className="field-help">
                        {projectHelp}
                      </p>
                      {errors.project_id && (
                        <p
                          id="project-id-error"
                          className="field-error"
                          role="alert"
                        >
                          {errors.project_id}
                        </p>
                      )}
                    </div>
                  )}
                  {schema?.optional.includes("bathrooms") && (
                    <div className="field">
                      <label htmlFor="bathrooms">
                        Bathrooms{" "}
                        <span className="optional-label">Optional</span>
                      </label>
                      <div className="select-wrap">
                        <select
                          id="bathrooms"
                          value={draft.bathrooms}
                          onChange={(e) => update("bathrooms", e.target.value)}
                          aria-invalid={!!errors.bathrooms}
                          aria-describedby={
                            errors.bathrooms ? "bathrooms-error" : undefined
                          }
                        >
                          <option value="">Not specified</option>
                          {schema.property_options?.bathrooms
                            ?.filter(
                              (n) =>
                                n <= (draft.category === "nha_tro" ? 5 : 10),
                            )
                            .map((n) => (
                              <option key={n} value={String(n)}>
                                {bathroomName(n)}
                              </option>
                            ))}
                        </select>
                        <ChevronDown size={15} />
                      </div>
                      {errors.bathrooms && (
                        <p
                          id="bathrooms-error"
                          className="field-error"
                          role="alert"
                        >
                          {errors.bathrooms}
                        </p>
                      )}
                    </div>
                  )}
                </div>
              </details>
            )}
          </div>
          {errors.form && (
            <p className="field-error" role="alert">
              {errors.form}
            </p>
          )}
          <button
            type="submit"
            className="primary-button"
            disabled={busy || !schema}
          >
            {busy ? (
              <>
                <LoaderCircle className="spin" size={17} />
                Estimating…
              </>
            ) : (
              <>
                {stale ? "Update estimate" : "Estimate rent"}
                <ArrowRight size={17} />
              </>
            )}
          </button>
        </form>
        <div className="result-stack">
          <section
            className="panel quote-panel"
            aria-live="polite"
            aria-atomic="true"
          >
            <div className="panel-heading">
              <h2>Estimated monthly rent</h2>
              <span>VND / month</span>
            </div>
            {stale && (
              <p className="stale-notice" role="status">
                <Info size={15} />
                Your details have changed. Update the estimate to use them.
              </p>
            )}
            {estimate && submitted ? (
              <>
                <div className="quote-context">
                  {categoryName(submitted.category)} · {submitted.district} ·{" "}
                  {submitted.area} m²
                  <br />
                  {bedroomName(submitted.bedrooms)} ·{" "}
                  {submitted.furnishing === "Unknown"
                    ? "Furnishing not specified"
                    : schema?.furnishing.find(
                        (f) => f.value === submitted.furnishing,
                      )?.label || submitted.furnishing}
                  {(submitted.ward_key !== "Unknown" ||
                    submitted.project_id !== "Unknown" ||
                    submitted.bathrooms !== "") && (
                    <>
                      <br />
                      {[
                        schema?.property_options?.wards?.find(
                          (w) => w.value === submitted.ward_key,
                        )?.label,
                        schema?.property_options?.projects?.find(
                          (p) => p.value === submitted.project_id,
                        )?.label,
                        submitted.bathrooms !== ""
                          ? bathroomName(submitted.bathrooms)
                          : undefined,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </>
                  )}
                  <br />
                  Estimate date:{" "}
                  <time dateTime={estimate.valuation_date}>
                    {calendarDate(estimate.valuation_date)}
                  </time>{" "}
                  (Hanoi time)
                </div>
                <div className="price" data-testid="quote-price">
                  {money(estimate.prediction_vnd_month)}
                  <span>million VND / month</span>
                </div>
                <p className="quote-explanation">
                  This is an estimate of the advertised rent. The agreed rent
                  and service fees may differ.
                </p>
                {estimate.warnings.length > 0 && (
                  <details className="estimate-notes">
                    <summary>Notes for this estimate</summary>
                    <ul className="warnings">
                      {estimate.warnings.map((w) => (
                        <li key={w}>{w}</li>
                      ))}
                    </ul>
                  </details>
                )}
              </>
            ) : (
              <>
                <p className="empty-title">Your estimate will appear here.</p>
                <p className="quote-explanation">
                  Choose a district, enter the area and select Estimate rent.
                  Leave optional details blank if you are unsure.
                </p>
              </>
            )}
            {reportBenchmark && (
              <details className="estimate-notes">
                <summary>Model evaluation</summary>
                <p className="quote-explanation">
                  The {reportBenchmark.input_count}-input HGB report benchmark
                  had a mean absolute error of{" "}
                  {(reportBenchmark.mae_vnd / 1e6).toFixed(3)} million VND per
                  month on {count(reportBenchmark.n)} held-out observations
                  across {reportBenchmark.folds} folds. Each fold trained and
                  scored within the same month.
                </p>
                {model?.evaluation_kind === "retrospective_same_month_cross_validation" && (
                  <p className="quote-explanation">
                    The app model was then fitted on all {count(model.development_n)} benchmark observations.
                  </p>
                )}
                {model?.evaluation_kind === "retrospective_chronological_development" && (
                  <p className="quote-explanation">
                    The saved model's evaluation across time had a mean
                    absolute error of {(model.benchmark.mae_vnd / 1e6).toFixed(3)}{" "}
                    million VND per month on {count(model.benchmark.n)} scored
                    observations.
                  </p>
                )}
              </details>
            )}
          </section>
          <section className="panel layout-panel">
            <div className="panel-heading">
              <h2>What counts as a bedroom?</h2>
            </div>
            <LayoutPreview bedrooms={draft.bedrooms} invalid={invalidLayout} />
            {!bedroomUsed && (
              <p className="section-note">
                {sparseBedrooms
                  ? "There is not enough bedroom data for this property type. The count will not affect this estimate."
                  : "Bedroom count does not affect estimates for this property type."}
              </p>
            )}
            <details>
              <summary>Area and bedroom limits</summary>
              <p>
                The app reserves at least{" "}
                {schema?.layout_policy.shared_area_m2 || 8} m² for shared space
                and {schema?.layout_policy.area_per_separate_bedroom_m2 || 10}{" "}
                m² per separate bedroom. This is an input plausibility check,
                not a building standard or verified floor plan.
              </p>
            </details>
          </section>
        </div>
      </div>
    </>
  );
}
