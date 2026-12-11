"""FastAPI serving contract for the evaluated champion and bundled frontend."""

import logging
import os
from collections import Counter
from contextlib import asynccontextmanager
from datetime import date
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from typing import Literal

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from hanoi_rentals.analysis.audit import normalize
from hanoi_rentals.features.bedrooms import (
    LAYOUT_POLICY,
    layout_error,
    maximum_bedrooms,
)
from hanoi_rentals.features.dates import ZONE, today_hanoi, valuation_date_limits
from hanoi_rentals.features.property_inputs import bathroom_value
from hanoi_rentals.operations.registry import read_json, serving_directory

LOGGER = logging.getLogger(__name__)
CATEGORY_LABELS = {"can_ho_chung_cu": "Apartment", "nha_tro": "Room"}


class PredictionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    category: Literal["can_ho_chung_cu", "nha_tro"]
    district: str = Field(min_length=2, max_length=80)
    area_m2: float = Field(gt=5, le=500)
    bedrooms: int | None = Field(default=None, ge=0, le=6, strict=True)
    furnishing: Literal["Unknown", "Furnished", "Unfurnished"] = "Unknown"
    valuation_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    ward_key: str = Field(default="Unknown", min_length=1, max_length=240)
    project_id: str = Field(default="Unknown", min_length=1, max_length=240)
    bathrooms: int | None = Field(default=None, ge=0, le=10, strict=True)

    @field_validator("valuation_date")
    @classmethod
    def valid_calendar_date(cls, value):
        if value is not None:
            date.fromisoformat(value)
        return value

    def estimator_inputs(self):
        return {
            "category": self.category,
            "district_analysis": self.district,
            "area_analysis_m2": self.area_m2,
            "bedrooms_analysis": self.bedrooms,
            "furniture_analysis": self.furnishing,
            "ward_key": self.ward_key,
            "project_id": self.project_id,
            "bathroom_count": bathroom_value(self.bathrooms),
        }

    @field_validator("bedrooms")
    @classmethod
    def room_count(cls, value, info: ValidationInfo):
        if value is not None and "category" in info.data and "area_m2" in info.data:
            message = layout_error(info.data["category"], info.data["area_m2"], value)
            if message:
                maximum = maximum_bedrooms(info.data["category"], info.data["area_m2"])
                raise ValueError(
                    f"For {info.data['area_m2']:g} m², this app supports up to {maximum} separate bedrooms. "
                    "Choose 0 for a studio, or leave blank if unsure."
                )
        return value

    @field_validator("bathrooms")
    @classmethod
    def bathroom_count(cls, value, info: ValidationInfo):
        if value is not None and info.data.get("category") == "nha_tro" and value > 5:
            raise ValueError("Rooms support at most 5 bathrooms / WC.")
        return value


class ModelService:
    def __init__(self, root):
        bundle = serving_directory(root)
        self.metadata = read_json(bundle / "metadata.json")
        if (
            sha256((bundle / "model.joblib").read_bytes()).hexdigest()
            != self.metadata["model_sha256"]
        ):
            raise ValueError("Model artifact checksum mismatch")
        # Older bundles kept district-only project choices. A pinned supplement
        # adds ward links without rewriting their archived training metadata.
        locations = read_json(bundle / "project_wards.json")
        if locations is not None:
            if (
                locations["model_version"] != self.metadata["version"]
                or locations["model_sha256"] != self.metadata["model_sha256"]
            ):
                raise ValueError("Project locations do not match the model bundle")
            for project in self.metadata.get("property_options", {}).get("projects", []):
                project.setdefault(
                    "ward_keys", locations["projects"].get(project["value"], [])
                )
        self.report_benchmark = None
        report = read_json(bundle / "report_benchmark.json")
        if report is not None:
            if (
                report["model_version"] == self.metadata["version"]
                and report["model_sha256"] == self.metadata["model_sha256"]
            ):
                self.report_benchmark = report["evaluation"]
            else:
                LOGGER.warning("Ignoring report benchmark for a different model bundle")
        for name, expected in self.metadata["input"]["versions"].items():
            if version(name) != expected:
                raise ValueError(f"Model dependency mismatch: {name}")
        self.model = joblib.load(bundle / "model.joblib")
        self.market = read_json(bundle / "market.json")
        self.support = pd.DataFrame(read_json(bundle / "support.json", []))
        self.districts = {
            normalize(name).casefold(): name
            for name in self.metadata["supported_districts"]
        }
        if (
            self.metadata.get("prediction_contract_version", 1) >= 2
            and self.metadata["layout_policy"] != LAYOUT_POLICY
        ):
            raise ValueError("Serving layout policy differs from evaluated artifact.")

    def local_evidence(self, payload):
        if self.support.empty:
            return {
                "nearby_training_n": None,
                "bedroom_training_n": None,
                "area_tolerance_m2": None,
                "category_comparison": [],
            }
        tolerance = max(5, payload.area_m2 * 0.25)
        nearby = self.support[
            self.support.district_analysis.eq(payload.district)
            & self.support.area_analysis_m2.between(
                payload.area_m2 - tolerance, payload.area_m2 + tolerance
            )
        ]
        selected = nearby[nearby.category.eq(payload.category)]
        comparisons = []
        for category, group in nearby.groupby("category"):
            comparisons.append(
                {
                    "category": category,
                    "n": len(group),
                    "median_vnd": float(group.price_month_vnd.median())
                    if len(group) >= 5
                    else None,
                    "q25_vnd": float(group.price_month_vnd.quantile(0.25))
                    if len(group) >= 5
                    else None,
                    "q75_vnd": float(group.price_month_vnd.quantile(0.75))
                    if len(group) >= 5
                    else None,
                }
            )
        bedrooms_n = (
            int(selected.bedrooms_analysis.eq(payload.bedrooms).sum())
            if payload.bedrooms is not None
            else None
        )
        return {
            "nearby_training_n": len(selected),
            "bedroom_training_n": bedrooms_n,
            "area_tolerance_m2": tolerance,
            "category_comparison": comparisons,
        }

    def predict(self, payload):
        today = today_hanoi()
        chosen = (
            date.fromisoformat(payload.valuation_date)
            if payload.valuation_date
            else today
        )
        first, last = valuation_date_limits(today)
        if not first <= chosen <= last:
            raise HTTPException(
                422,
                detail=[
                    {
                        "loc": ["body", "valuation_date"],
                        "msg": f"Choose a date from {first:%d %b %Y} to {last:%d %b %Y} (Hanoi time).",
                    }
                ],
            )
        valuation_date = chosen.isoformat()
        district = self.districts.get(normalize(payload.district).casefold())
        if district is None:
            raise HTTPException(
                422,
                detail=[
                    {
                        "loc": ["body", "district"],
                        "msg": "This district has insufficient data. Choose a district from the list.",
                    }
                ],
            )
        payload = payload.model_copy(update={"district": district})
        used = self.model.features_for_category(payload.category)
        options = self.metadata.get("property_options", {})
        for field, feature, selected, choices in [
            (
                "ward_key",
                "ward_key",
                payload.ward_key,
                [
                    r["value"]
                    for r in options.get("wards", [])
                    if r["district"] == district
                ],
            ),
            (
                "project_id",
                "project_id",
                payload.project_id,
                [
                    r["value"]
                    for r in options.get("projects", [])
                    if district in r["districts"]
                    and payload.category == "can_ho_chung_cu"
                    and payload.ward_key != "Unknown"
                    and payload.ward_key in r.get("ward_keys", [])
                ],
            ),
        ]:
            if selected != "Unknown" and (
                feature not in used or selected not in choices
            ):
                raise HTTPException(
                    422,
                    detail=[
                        {
                            "loc": ["body", field],
                            "msg": (
                                "Choose a project listed for the selected ward, or leave it unspecified."
                                if field == "project_id"
                                else "Choose a ward listed for the selected district, or leave it unspecified."
                            ),
                        }
                    ],
                )
        if payload.bathrooms is not None and "bathroom_count" not in used:
            raise HTTPException(
                422,
                detail=[
                    {
                        "loc": ["body", "bathrooms"],
                        "msg": "The current model does not use bathroom counts.",
                    }
                ],
            )
        inputs = {**payload.estimator_inputs(), "valuation_date": valuation_date}
        result = self.model.predict_details(pd.DataFrame([inputs])).iloc[0].to_dict()
        warnings = []
        if "valuation_date" not in used:
            warnings.append("This model does not use valuation dates.")
        elif valuation_date > self.model.date_range_[1]:
            # Tree models cannot extrapolate time: later dates reuse the last learned level.
            warnings.append(
                f"Price data ends on {self.model.date_range_[1]}. "
                "For later dates, the estimate uses the last learned price level; it does not forecast a new trend."
            )
        elif valuation_date < self.model.date_range_[0]:
            warnings.append(
                "The chosen date is earlier than the available price data. Accuracy for this period has not been measured."
            )
        if self.metadata.get("preview_only"):
            warnings.append(
                "This model was selected for its additional property details. Its development results do not establish accuracy on future rents."
            )
        support = self.local_evidence(payload)
        if (
            support["nearby_training_n"] is not None
            and support["nearby_training_n"] < 10
        ):
            warnings.append(
                "There is limited data for properties of this type, district and size. Treat the estimate as a guide."
            )
        if payload.bedrooms is not None and "bedrooms_analysis" not in used:
            reason = (
                "because data coverage is low"
                if "bedrooms_analysis" in self.model.features
                else "in its selected feature set"
            )
            warnings.append(
                f"The model does not use bedroom counts for this property type {reason}. The entered layout will not adjust the predicted rent."
            )
        elif (
            payload.bedrooms is not None
            and support["bedroom_training_n"] is not None
            and support["bedroom_training_n"] < 5
        ):
            warnings.append(
                "Few similar-size properties have this bedroom count. The effect of this layout is less certain."
            )
        low, high = self.model.area_range_
        if (
            "area_analysis_m2" in used
            and low is not None
            and not low <= payload.area_m2 <= high
        ):
            warnings.append(
                "The area is outside the training range. This estimate may be less reliable."
            )
        similar = next(
            (
                r
                for r in self.market["districts"]
                if r["category"] == payload.category
                and r["district"] == payload.district
            ),
            None,
        )
        if similar is None or similar["n"] < 30:
            warnings.append(
                "There is limited data for this property type in the selected district."
            )
        if payload.bedrooms is None and "bedrooms_analysis" in used:
            warnings.append(
                "The bedroom count was left blank. The estimate accounts for this missing detail."
            )
        stats = self.metadata["category_metrics"][payload.category]
        feature_names = {
            "category": "Property type",
            "district_analysis": "District",
            "area_analysis_m2": "Area",
            "bedrooms_analysis": "Bedrooms",
            "furniture_analysis": "Furnishing",
            "valuation_date": "Valuation date",
            "ward_key": "Ward / commune",
            "project_id": "Development",
            "bathroom_count": "Bathrooms / WC",
        }
        LOGGER.info(
            "prediction model=%s valuation_date=%s date_feature_used=%s",
            self.metadata["version"],
            valuation_date,
            "valuation_date" in used,
        )
        return {
            "valuation_date": valuation_date,
            "date_feature_used": "valuation_date" in used,
            "prediction_vnd_month": round(float(result["prediction_vnd_month"]) / 1000)
            * 1000,
            "model_version": self.metadata["version"],
            "warnings": warnings,
            "used_features": [feature_names.get(f, f) for f in used],
            "historical_error": {
                "evaluation_kind": self.metadata.get(
                    "evaluation_kind", "frozen_benchmark"
                ),
                "mae_vnd": stats["mae_vnd"],
                "median_ae_vnd": stats["median_ae_vnd"],
                "n": stats["n"],
                "note": "Chronological development error, not an independent future evaluation."
                if self.metadata.get("preview_only")
                else "Error on the saved benchmark, not a confidence interval for this property.",
            },
            "district_sample": similar,
            "support": support,
            "scope_note": "Estimated monthly asking rent for one apartment or room in Hanoi.",
        }


def create_app(root=None):
    root = Path(root or os.environ.get("RENTAL_ROOT", Path.cwd())).resolve()

    @asynccontextmanager
    async def lifespan(app):
        app.state.service = None
        app.state.load_error = None
        try:
            app.state.service = ModelService(root)
        except (FileNotFoundError, ValueError, ImportError) as exc:
            app.state.load_error = str(exc)
            LOGGER.error("Model startup failed: %s", exc)
        yield

    app = FastAPI(title="Hanoi Rent Insight API", version="1.0.0", lifespan=lifespan)
    app.state.counts = Counter()
    app.state.duration = 0.0

    @app.middleware("http")
    async def telemetry(request: Request, call_next):
        start = perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        path = getattr(route, "path", "static")
        app.state.counts[(path, response.status_code)] += 1
        app.state.duration += perf_counter() - start
        if path == "/api/predict":
            LOGGER.info(
                "prediction status=%s latency_ms=%.1f",
                response.status_code,
                (perf_counter() - start) * 1000,
            )
        return response

    def service(request):
        value = request.app.state.service
        if value is None:
            raise HTTPException(
                503,
                "The estimation service is not ready. Please try again later.",
            )
        return value

    @app.get("/api/health")
    def health(request: Request):
        value = service(request)
        return {"status": "ok", "model_version": value.metadata["version"]}

    @app.get("/api/schema")
    def schema(request: Request):
        value = service(request)
        today = today_hanoi()
        first, last = valuation_date_limits(today)
        return {
            "categories": [
                {"value": k, "label": v} for k, v in CATEGORY_LABELS.items()
            ],
            "districts": value.metadata["supported_districts"],
            "required": ["category", "district", "area_m2"],
            "optional": ["bedrooms", "furnishing", "valuation_date"]
            + [
                field
                for field, feature in [
                    ("ward_key", "ward_key"),
                    ("project_id", "project_id"),
                    ("bathrooms", "bathroom_count"),
                ]
                if feature in value.model.features
            ],
            "property_options": value.metadata.get("property_options", {}),
            "layout_policy": LAYOUT_POLICY,
            "bedrooms_help": "Count enclosed sleeping rooms. Enter 0 for a studio with no separate bedroom, or leave blank if unsure.",
            "area_unit": "m²",
            "currency": "VND/month",
            "valuation_date": {
                "source": "client_or_server",
                "timezone": ZONE.key,
                "today": today.isoformat(),
                "min": first.isoformat(),
                "max": last.isoformat(),
                "supported_categories": [
                    category
                    for category in CATEGORY_LABELS
                    if "valuation_date" in value.model.features_for_category(category)
                ],
            },
            "furnishing": [
                {"value": "Unknown", "label": "Not specified"},
                {"value": "Furnished", "label": "Furnished"},
                {"value": "Unfurnished", "label": "Unfurnished"},
            ],
        }

    @app.post("/api/predict")
    def predict(payload: PredictionRequest, request: Request):
        return service(request).predict(payload)

    @app.get("/api/model")
    def model_info(request: Request):
        value = service(request)
        meta = value.metadata
        response = {
            k: meta[k]
            for k in [
                "version",
                "evaluated_at",
                "selected_model",
                "feature_schema",
                "benchmark",
                "category_metrics",
                "development_n",
                "internal_test_n",
                "dataset",
            ]
        }
        response["category_feature_schema"] = meta.get(
            "category_feature_schema",
            {c: value.model.features_for_category(c) for c in CATEGORY_LABELS},
        )
        response["behavior"] = meta.get("behavior")
        response["preview_only"] = meta.get("preview_only", False)
        response["date_range"] = meta.get("date_range")
        response["evaluation_kind"] = meta.get("evaluation_kind", "frozen_benchmark")
        if value.report_benchmark is not None:
            response["report_benchmark"] = value.report_benchmark
        return response

    @app.get("/api/market")
    def market_info(request: Request):
        return service(request).market

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics_endpoint():
        lines = ["# TYPE rental_http_requests_total counter"]
        lines += [
            f'rental_http_requests_total{{route="{route}",status="{status}"}} {count}'
            for (route, status), count in sorted(app.state.counts.items())
        ]
        lines += [
            "# TYPE rental_http_duration_seconds_total counter",
            f"rental_http_duration_seconds_total {app.state.duration}",
        ]
        return "\n".join(lines) + "\n"

    frontend = Path(os.environ.get("FRONTEND_DIST", root / "frontend/dist"))
    if frontend.exists():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app
