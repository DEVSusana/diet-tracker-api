"""Repository Protocol defining the persistence contract (Clean Architecture)."""

from datetime import date
from typing import Protocol

from app.models import DailySummary, MealCreate, MealResponse, UserGoals, UserProfile


class MealRepository(Protocol):
    """Abstract contract for multi-user meal and profile persistence (SQLite / PostgreSQL)."""

    def init(self) -> None:
        """Ensure underlying storage schema and migrations exist."""
        ...

    def count_users(self) -> int:
        """Return total number of registered users."""
        ...

    def create_user(self, username: str, pin_hash: str) -> UserProfile:
        """Create a new user with default goals (claims legacy meals if first user)."""
        ...

    def get_user_auth_by_username(self, username: str) -> tuple[UserProfile, str] | None:
        """Return (UserProfile, pin_hash) for username, or None if not found."""
        ...

    def get_user_by_id(self, user_id: int) -> UserProfile | None:
        """Return UserProfile by ID, or None if not found."""
        ...

    def ensure_local_user(self) -> UserProfile:
        """Return or create the default 'local' user when auth is disabled in dev/tests."""
        ...

    def update_user_goals(self, user_id: int, goals: UserGoals) -> UserProfile:
        """Update and return personalized nutrition goals for user_id."""
        ...

    def create_meal(self, user_id: int, meal: MealCreate) -> MealResponse:
        """Persist a new meal scoped to user_id and return computed glycemic metrics."""
        ...

    def list_meals(self, user_id: int, target_date: date) -> list[MealResponse]:
        """Return all meals logged by user_id on target_date, newest first."""
        ...

    def list_meals_range(
        self,
        user_id: int,
        start_date: date,
        end_date: date,
    ) -> list[MealResponse]:
        """Return all meals logged by user_id between start_date and end_date inclusive, oldest first."""
        ...

    def delete_meal(self, user_id: int, meal_id: int) -> bool:
        """Delete a meal by ID only if owned by user_id (OWASP API1 BOLA)."""
        ...

    def update_meal_weights(
        self,
        user_id: int,
        meal_id: int,
        grams: float | None = None,
        ingredient_grams: list[float] | None = None,
    ) -> MealResponse | None:
        """Recalculate and persist a meal after editing ingredient or total weights (OWASP API1)."""
        ...

    def get_daily_summary(self, user_id: int, target_date: date) -> DailySummary:
        """Aggregate daily totals for user_id against their personal goals."""
        ...
