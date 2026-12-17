"""Application configuration loaded from environment variables."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the prediabetes diet tracker API."""

    app_name: str = "diet-tracker-api"
    app_version: str = "0.2.0"
    database_path: str = "/tmp/diet_tracker.db"
    daily_carb_limit_g: float = 130.0
    daily_glycemic_load_limit: float = 80.0
    meal_carb_limit_g: float = 45.0
    high_gi_threshold: float = 70.0
    openfoodfacts_user_agent: str = "DietTrackerApp/0.2 (personal-devops-lab)"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
