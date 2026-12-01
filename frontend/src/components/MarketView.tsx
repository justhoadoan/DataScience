import { useState } from "react";
import { ChevronDown, CalendarDays } from "lucide-react";
import type { Category, Market } from "../types";
import { money, monthName } from "../format";

export default function MarketView({
  market,
  loadError,
}: {
  market: Market | null;
  loadError: string;
}) {
  const [category, setCategory] = useState<Category>("can_ho_chung_cu");
  const [month, setMonth] = useState("");
  const months = market?.monthly || [];
  const period = months.find((row) => row.month === month);
  const districts = (month ? period?.districts || [] : market?.districts || [])
    .filter((row) => row.category === category && row.n >= 10)
    .sort((a, b) => b.median_vnd - a.median_vnd);
  const series = months.map((row) => {
    const summary = row.categories.find((item) => item.category === category);
    return {
      month: row.month,
      price: summary && summary.n >= 10 ? summary.median_vnd : null,
    };
  });
  const maximum = Math.max(1, ...series.map((row) => row.price || 0));
  const propertyName = category === "can_ho_chung_cu" ? "apartments" : "rooms";
  const periodName = month ? monthName(month) : "All months";
  const hasSeries = series.some((row) => row.price !== null);

  return (
    <section className="inner-page market-page">
      <h1>Market overview</h1>
      <p className="page-lead">
        Compare asking rents across Hanoi, month by month.
      </p>
      <div className="market-filters">
        <div className="segmented" role="group" aria-label="Property type">
          {(["can_ho_chung_cu", "nha_tro"] as const).map((value) => (
            <button
              key={value}
              type="button"
              className={category === value ? "selected" : ""}
              aria-pressed={category === value}
              onClick={() => setCategory(value)}
            >
              {value === "can_ho_chung_cu" ? "Apartments" : "Rooms"}
            </button>
          ))}
        </div>
        <div className="month-filter">
          <label htmlFor="market-month">
            <CalendarDays size={15} /> Period
          </label>
          <div className="select-wrap">
            <select
              id="market-month"
              value={month}
              onChange={(event) => setMonth(event.target.value)}
              disabled={!market}
            >
              <option value="">All months</option>
              {months.map((row) => (
                <option key={row.month} value={row.month}>
                  {monthName(row.month)}
                </option>
              ))}
            </select>
            <ChevronDown size={15} />
          </div>
        </div>
      </div>
      <section className="monthly-section" aria-labelledby="monthly-heading">
        <div className="table-heading">
          <div>
            <h2 id="monthly-heading">Monthly median rent</h2>
            <p className="chart-help">
              Select a month to compare its districts.
            </p>
          </div>
          <span>million VND / month</span>
        </div>
        {hasSeries ? (
          <div
            className="month-chart-scroll"
            tabIndex={0}
            role="region"
            aria-label={`Monthly median asking rents for ${propertyName}`}
          >
            <div
              className="month-chart"
              style={{
                gridTemplateColumns: `repeat(${series.length}, minmax(48px, 1fr))`,
              }}
            >
              {series.map((row) => (
                <button
                  type="button"
                  className={`month-bar${month === row.month ? " selected" : ""}${row.price === null ? " no-data" : ""}`}
                  key={row.month}
                  aria-pressed={month === row.month}
                  aria-label={`${monthName(row.month)}: ${row.price === null ? "not enough data" : `${money(row.price)} million VND per month`}`}
                  onClick={() => setMonth(month === row.month ? "" : row.month)}
                >
                  <span className="bar-price">
                    {row.price === null ? "No data" : money(row.price)}
                  </span>
                  <span className="bar-track" aria-hidden="true">
                    {row.price !== null && (
                      <span
                        className="bar-fill"
                        style={{ height: `${(row.price / maximum) * 100}%` }}
                      />
                    )}
                  </span>
                  <span className="bar-month">
                    {monthName(row.month, true).split(" ")[0]}
                    <small>{row.month.slice(0, 4)}</small>
                  </span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <p className="table-empty" role="status">
            {loadError
              ? "Market data could not be loaded. Try again above."
              : !market
                ? "Loading monthly rents…"
                : "There is not enough data to compare monthly rents for this property type."}
          </p>
        )}
        <p className="chart-note">
          Months follow the date an advertisement was posted. These captured
          asking prices are not a historical rent index.
        </p>
      </section>
      <section className="market-table" aria-labelledby="district-heading">
        <div className="table-heading">
          <h2 id="district-heading">Asking rents by district</h2>
          <span className="period-caption" aria-live="polite">
            {periodName} · {propertyName}
          </span>
        </div>
        <table className="rent-table">
          <caption className="sr-only">{`Monthly asking rents for ${propertyName}, ${periodName.toLowerCase()}, in million VND`}</caption>
          <thead>
            <tr>
              <th scope="col">District</th>
              <th scope="col">Median rent</th>
              <th scope="col">
                Typical range<span className="column-help">Middle 50%</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {districts.map((row) => (
              <tr key={row.district}>
                <th scope="row">{row.district}</th>
                <td>{money(row.median_vnd)}</td>
                <td>
                  {money(row.q25_vnd)} to {money(row.q75_vnd)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!districts.length && (
          <div className="market-empty" role="status">
            <h3>
              {loadError
                ? "Market data is unavailable"
                : !market
                  ? "Loading district rents…"
                  : "Not enough data for this selection"}
            </h3>
            <p>
              {loadError
                ? "Try again using the button above."
                : !market
                  ? "The district comparison will appear here."
                  : "Choose another month or property type, or compare all months."}
            </p>
            {market && !loadError && month && (
              <button
                className="text-link"
                type="button"
                onClick={() => setMonth("")}
              >
                Show all months
              </button>
            )}
          </div>
        )}
        <p className="table-note">
          Prices are in million VND per month. Only districts with at least 10
          observations are shown. Size, furnishing and condition also affect
          rent.
        </p>
      </section>
      <p className="market-footnote">
        The median is the middle price in this sample. It is a guide to
        advertised rents, not an agreed price for every home in a district.
      </p>
    </section>
  );
}
