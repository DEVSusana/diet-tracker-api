"""Application configuration loaded from environment variables."""

from pathlib import Path
import tempfile

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_sqlite_path() -> str:
    return str(Path(tempfile.gettempdir()) / "diet_tracker.db")


class Settings(BaseSettings):
    """Runtime settings for the prediabetes diet tracker API."""

    app_name: str = "diet-tracker-api"
    app_version: str = "0.11.0"
    database_path: str = Field(default_factory=_default_sqlite_path)
    database_url: str = ""
    daily_carb_limit_g: float = 115.0
    daily_glycemic_load_limit: float = 75.0
    daily_calorie_limit: float = 1750.0
    daily_protein_goal_g: float = 110.0
    daily_fat_limit_g: float = 65.0
    daily_fiber_goal_g: float = 30.0
    meal_carb_limit_g: float = 40.0
    high_gi_threshold: float = 70.0
    openfoodfacts_user_agent: str = "DietTrackerApp/0.7 (personal-devops-lab)"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_fallback_models: str = "gemini-2.5-flash,gemini-2.5-flash-lite,gemini-2.0-flash"
    app_access_pin: str = ""
    invite_code: str = ""
    session_secret: str = ""
    session_cookie_max_age_days: int = 30

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
