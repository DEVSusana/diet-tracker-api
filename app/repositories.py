"""Repository Protocol defining the persistence contract (Clean Architecture)."""

from datetime import date
from typing import Protocol

from app.models import DailySummary, MealCreate, MealResponse


class MealRepository(Protocol):
    """Abstract contract for meal persistence (SQLite local, Turso/Postgres cloud)."""

    def init(self) -> None:
        """Ensure underlying storage schema exists."""
        ...

    def create_meal(self, meal: MealCreate) -> MealResponse:
        """Persist a new meal and return it with computed glycemic metrics."""
        ...

    def list_meals(self, target_date: date) -> list[MealResponse]:
        """Return all meals logged on target_date, newest first."""
        ...

    def delete_meal(self, meal_id: int) -> bool:
        """Delete a meal by ID. Returns True if removed."""
        ...

    def get_daily_summary(self, target_date: date) -> DailySummary:
        """Aggregate daily totals and prediabetes traffic-light status."""
        ...
