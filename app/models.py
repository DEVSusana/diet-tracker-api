"""Pydantic domain models for meals, AI analysis, daily summaries, and barcode lookups."""

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

TrafficLight = Literal["green", "yellow", "red"]
SpikeRisk = Literal["low", "moderate", "high"]
HealthProfile = Literal["prediabetes", "diabetes", "weight_loss", "general"]


class IngredientBreakdown(BaseModel):
    """Estimated nutritional breakdown for a single ingredient in a dish."""

    name: str
    grams: float = Field(..., ge=0, le=5000)
    carbs_g: float = Field(..., ge=0, le=500)
    fiber_g: float = Field(default=0.0, ge=0, le=200)
    protein_g: float = Field(default=0.0, ge=0, le=500)
    fat_g: float = Field(default=0.0, ge=0, le=500)
    calories: float = Field(default=0.0, ge=0, le=5000)
    glycemic_index: float = Field(default=50.0, ge=0, le=100)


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
    alert_message: str = Field(default="", max_length=500)
    advice: str = Field(default="", max_length=500)
    ingredients: list[IngredientBreakdown] = Field(default_factory=list)


class MealResponse(MealCreate):
    """Persisted meal with computed glycemic metrics and traffic light."""

    id: int
    eaten_date: date
    net_carbs_g: float
    glycemic_load: float
    traffic_light: TrafficLight
    created_at: datetime


class MealWeightUpdate(BaseModel):
    """Update ingredient weights (or total grams) of an already logged meal."""

    grams: Optional[float] = Field(default=None, gt=0, le=5000)
    ingredient_grams: Optional[list[float]] = Field(default=None, max_length=50)


class MealAnalyzeRequest(BaseModel):
    """Natural-language meal description sent by the user."""

    description: str = Field(..., min_length=2, max_length=400)


class MealAnalysisResponse(BaseModel):
    """AI nutrition estimation combined with deterministic prediabetes spike alerts."""

    dish_name: str
    grams: float
    carbs_g: float
    fiber_g: float
    protein_g: float
    fat_g: float
    calories: float
    glycemic_index: float
    net_carbs_g: float
    glycemic_load: float
    traffic_light: TrafficLight
    spike_risk: SpikeRisk
    alert_message: str
    advice: str
    ingredients: list[IngredientBreakdown] = Field(default_factory=list)
    source: Literal["ai_text", "ai_photo"] = "ai_text"


class DailySummary(BaseModel):
    """Aggregated daily nutrition status against prediabetes and diet thresholds."""

    target_date: date
    meal_count: int
    total_carbs_g: float
    total_fiber_g: float
    total_net_carbs_g: float
    total_glycemic_load: float
    total_protein_g: float
    total_fat_g: float
    total_calories: float
    daily_carb_limit_g: float
    daily_glycemic_load_limit: float
    daily_calorie_limit: float
    daily_protein_goal_g: float
    daily_fat_limit_g: float
    daily_fiber_goal_g: float
    remaining_carbs_g: float
    remaining_calories: float
    traffic_light: TrafficLight
    calorie_traffic_light: TrafficLight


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


class UserGoals(BaseModel):
    """Personalized daily nutrition, glycemic targets, and health profile per user."""

    health_profile: HealthProfile = "prediabetes"
    daily_calorie_limit: float = Field(default=1750.0, ge=1000.0, le=5000.0)
    daily_protein_goal_g: float = Field(default=110.0, ge=30.0, le=350.0)
    daily_fat_limit_g: float = Field(default=65.0, ge=20.0, le=250.0)
    daily_fiber_goal_g: float = Field(default=30.0, ge=10.0, le=100.0)
    daily_carb_limit_g: float = Field(default=115.0, ge=20.0, le=500.0)
    daily_glycemic_load_limit: float = Field(default=75.0, ge=20.0, le=250.0)
    meal_carb_limit_g: float = Field(default=40.0, ge=10.0, le=150.0)


class UserProfile(BaseModel):
    """Public user profile returned to the authenticated owner."""

    id: int
    username: str
    goals: UserGoals


class UserRegisterRequest(BaseModel):
    """Payload to create a private user account with an invite code."""

    username: str = Field(..., min_length=2, max_length=30, pattern=r"^[a-zA-Z0-9_.-]+$")
    pin: str = Field(..., min_length=4, max_length=64)
    invite_code: str = Field(default="", max_length=64)


class UserLoginRequest(BaseModel):
    """Payload for multi-user login."""

    username: str = Field(..., min_length=2, max_length=30)
    pin: str = Field(..., min_length=1, max_length=64)


class GoalSuggestRequest(BaseModel):
    """Natural-language user profile sent to Gemini to suggest personalized goals."""

    profile_description: str = Field(..., min_length=5, max_length=600)


class GoalSuggestResponse(BaseModel):
    """Suggested personalized daily goals plus explanation from Gemini."""

    goals: UserGoals
    explanation: str
