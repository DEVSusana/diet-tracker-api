"""Pydantic domain models for meals, daily summaries, and barcode lookups."""

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

TrafficLight = Literal["green", "yellow", "red"]


class MealCreate(BaseModel):
    """Payload to log a meal."""

    name: str = Field(..., min_length=1, max_length=120)
    grams: float = Field(..., gt=0, le=5000)
    carbs_g: float = Field(..., ge=0, le=500)
    fiber_g: float = Field(default=0.0, ge=0, le=200)
    protein_g: float = Field(default=0.0, ge=0, le=500)
    fat_g: float = Field(default=0.0, ge=0, le=500)
    calories: float = Field(default=0.0, ge=0, le=5000)
    glycemic_index: float = Field(default=50.0, ge=0, le=100)
    source: Literal["manual", "barcode", "ai_photo", "ai_text"] = "manual"
    eaten_date: Optional[date] = None


class MealResponse(MealCreate):
    """Persisted meal with computed glycemic metrics and traffic light."""

    id: int
    eaten_date: date
    net_carbs_g: float
    glycemic_load: float
    traffic_light: TrafficLight
    created_at: datetime


class DailySummary(BaseModel):
    """Aggregated daily nutrition status against prediabetes thresholds."""

    target_date: date
    meal_count: int
    total_carbs_g: float
    total_fiber_g: float
    total_net_carbs_g: float
    total_glycemic_load: float
    total_calories: float
    daily_carb_limit_g: float
    daily_glycemic_load_limit: float
    remaining_carbs_g: float
    traffic_light: TrafficLight


class BarcodeProduct(BaseModel):
    """Normalized product nutrition per 100g from Open Food Facts."""

    barcode: str
    product_name: str
    carbs_per_100g: float
    fiber_per_100g: float
    sugars_per_100g: float
    protein_per_100g: float
    fat_per_100g: float
    calories_per_100g: float
