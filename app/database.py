"""SQLite and PostgreSQL implementations of MealRepository."""

from collections.abc import Mapping
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.config import settings
from app.models import DailySummary, IngredientBreakdown, MealCreate, MealResponse
from app.repositories import MealRepository
from app.services.nutrition import (
    compute_glycemic_load,
    compute_net_carbs,
    evaluate_spike_alert,
    evaluate_traffic_light,
)


def _parse_ingredients(raw_json: Any) -> list[IngredientBreakdown]:
    if not raw_json:
        return []
    try:
        items = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
    except (TypeError, ValueError):
        return []
    if not isinstance(items, list):
        return []
    parsed: list[IngredientBreakdown] = []
    for item in items:
        if isinstance(item, dict) and item.get("name"):
            try:
                parsed.append(IngredientBreakdown.model_validate(item))
            except ValueError:
                continue
    return parsed


def _fallback_meal_alert(net_carbs_g: float, glycemic_index: float, glycemic_load: float) -> str:
    _, _, msg = evaluate_spike_alert(
        net_carbs_g=net_carbs_g,
        glycemic_index=glycemic_index,
        glycemic_load=glycemic_load,
        meal_carb_limit_g=settings.meal_carb_limit_g,
        remaining_daily_carbs_g=9999.0,
        high_gi_threshold=settings.high_gi_threshold,
    )
    return msg


def _row_to_meal(row: Mapping[str, Any]) -> MealResponse:
    eaten = row["eaten_date"]
    created = row["created_at"]
    keys = row.keys()
    alert_message = str(row["alert_message"]) if "alert_message" in keys and row["alert_message"] else ""
    advice = str(row["advice"]) if "advice" in keys and row["advice"] else ""
    ingredients_raw = row["ingredients_json"] if "ingredients_json" in keys else "[]"

    if not alert_message:
        alert_message = _fallback_meal_alert(
            row["net_carbs_g"],
            row["glycemic_index"],
            row["glycemic_load"],
        )

    return MealResponse(
        id=row["id"],
        name=row["name"],
        grams=row["grams"],
        carbs_g=row["carbs_g"],
        fiber_g=row["fiber_g"],
        protein_g=row["protein_g"],
        fat_g=row["fat_g"],
        calories=row["calories"],
        glycemic_index=row["glycemic_index"],
        net_carbs_g=row["net_carbs_g"],
        glycemic_load=row["glycemic_load"],
        traffic_light=row["traffic_light"],
        source=row["source"],
        eaten_date=eaten if isinstance(eaten, date) else date.fromisoformat(str(eaten)),
        created_at=created if isinstance(created, datetime) else datetime.fromisoformat(str(created)),
        alert_message=alert_message,
        advice=advice,
        ingredients=_parse_ingredients(ingredients_raw),
    )


def _prepare_meal_record(meal: MealCreate) -> tuple[date, float, float, str, datetime, str, str, str]:
    eaten = meal.eaten_date or date.today()
    net_carbs = compute_net_carbs(meal.carbs_g, meal.fiber_g)
    glycemic_load = compute_glycemic_load(net_carbs, meal.glycemic_index)
    light, _, computed_alert = evaluate_spike_alert(
        net_carbs_g=net_carbs,
        glycemic_index=meal.glycemic_index,
        glycemic_load=glycemic_load,
        meal_carb_limit_g=settings.meal_carb_limit_g,
        remaining_daily_carbs_g=9999.0,
        high_gi_threshold=settings.high_gi_threshold,
    )
    alert_message = meal.alert_message.strip() or computed_alert
    advice = meal.advice.strip()
    ingredients_json = json.dumps([item.model_dump() for item in meal.ingredients], ensure_ascii=False)
    created_at = datetime.now(timezone.utc)
    return eaten, net_carbs, glycemic_load, light, created_at, alert_message, advice, ingredients_json


def _build_daily_summary(target_date: date, meals: list[MealResponse]) -> DailySummary:
    total_carbs = round(sum(m.carbs_g for m in meals), 1)
    total_fiber = round(sum(m.fiber_g for m in meals), 1)
    total_net_carbs = round(sum(m.net_carbs_g for m in meals), 1)
    total_gl = round(sum(m.glycemic_load for m in meals), 1)
    total_protein = round(sum(m.protein_g for m in meals), 1)
    total_fat = round(sum(m.fat_g for m in meals), 1)
    total_calories = round(sum(m.calories for m in meals), 1)
    remaining = round(settings.daily_carb_limit_g - total_net_carbs, 1)
    remaining_kcal = round(settings.daily_calorie_limit - total_calories, 1)

    carb_light = evaluate_traffic_light(total_net_carbs, settings.daily_carb_limit_g)
    gl_light = evaluate_traffic_light(total_gl, settings.daily_glycemic_load_limit)
    severity = {"green": 0, "yellow": 1, "red": 2}
    overall = carb_light if severity[carb_light] >= severity[gl_light] else gl_light
    calorie_light = evaluate_traffic_light(total_calories, settings.daily_calorie_limit)

    return DailySummary(
        target_date=target_date,
        meal_count=len(meals),
        total_carbs_g=total_carbs,
        total_fiber_g=total_fiber,
        total_net_carbs_g=total_net_carbs,
        total_glycemic_load=total_gl,
        total_protein_g=total_protein,
        total_fat_g=total_fat,
        total_calories=total_calories,
        daily_carb_limit_g=settings.daily_carb_limit_g,
        daily_glycemic_load_limit=settings.daily_glycemic_load_limit,
        daily_calorie_limit=settings.daily_calorie_limit,
        daily_protein_goal_g=settings.daily_protein_goal_g,
        daily_fat_limit_g=settings.daily_fat_limit_g,
        daily_fiber_goal_g=settings.daily_fiber_goal_g,
        remaining_carbs_g=remaining,
        remaining_calories=remaining_kcal,
        traffic_light=overall,
        calorie_traffic_light=calorie_light,
    )


class SQLiteMealRepository:
    """Lightweight SQLite persistence implementing the MealRepository contract."""

    def __init__(self, db_path: str | None = None) -> None:
        self._db_path = db_path

    @property
    def db_path(self) -> str:
        return self._db_path or settings.database_path

    def _connect(self) -> sqlite3.Connection:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def init(self) -> None:
        """Create or migrate the meals table in SQLite."""
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    grams REAL NOT NULL,
                    carbs_g REAL NOT NULL,
                    fiber_g REAL NOT NULL,
                    protein_g REAL NOT NULL,
                    fat_g REAL NOT NULL,
                    calories REAL NOT NULL,
                    glycemic_index REAL NOT NULL,
                    net_carbs_g REAL NOT NULL,
                    glycemic_load REAL NOT NULL,
                    traffic_light TEXT NOT NULL,
                    source TEXT NOT NULL,
                    eaten_date TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    alert_message TEXT NOT NULL DEFAULT '',
                    advice TEXT NOT NULL DEFAULT '',
                    ingredients_json TEXT NOT NULL DEFAULT '[]'
                )
                """
            )
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(meals)").fetchall()}
            if "alert_message" not in existing:
                conn.execute("ALTER TABLE meals ADD COLUMN alert_message TEXT NOT NULL DEFAULT ''")
            if "advice" not in existing:
                conn.execute("ALTER TABLE meals ADD COLUMN advice TEXT NOT NULL DEFAULT ''")
            if "ingredients_json" not in existing:
                conn.execute("ALTER TABLE meals ADD COLUMN ingredients_json TEXT NOT NULL DEFAULT '[]'")

    def create_meal(self, meal: MealCreate) -> MealResponse:
        """Persist a meal and return it with calculated glycemic metrics."""
        eaten, net_carbs, glycemic_load, light, created_at, alert_message, advice, ingredients_json = (
            _prepare_meal_record(meal)
        )

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO meals (
                    name, grams, carbs_g, fiber_g, protein_g, fat_g, calories,
                    glycemic_index, net_carbs_g, glycemic_load, traffic_light,
                    source, eaten_date, created_at, alert_message, advice, ingredients_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    meal.name,
                    meal.grams,
                    meal.carbs_g,
                    meal.fiber_g,
                    meal.protein_g,
                    meal.fat_g,
                    meal.calories,
                    meal.glycemic_index,
                    net_carbs,
                    glycemic_load,
                    light,
                    meal.source,
                    eaten.isoformat(),
                    created_at.isoformat(),
                    alert_message,
                    advice,
                    ingredients_json,
                ),
            )
            row = conn.execute("SELECT * FROM meals WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return _row_to_meal(row)

    def list_meals(self, target_date: date) -> list[MealResponse]:
        """Return all meals logged on a given date, newest first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM meals WHERE eaten_date = ? ORDER BY id DESC",
                (target_date.isoformat(),),
            ).fetchall()
        return [_row_to_meal(r) for r in rows]

    def delete_meal(self, meal_id: int) -> bool:
        """Delete a meal by ID. Returns True if a row was removed."""
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM meals WHERE id = ?", (meal_id,))
            return cursor.rowcount > 0

    def get_daily_summary(self, target_date: date) -> DailySummary:
        """Aggregate totals for a date and compute the daily traffic-light status."""
        return _build_daily_summary(target_date, self.list_meals(target_date))


class PostgresMealRepository:
    """PostgreSQL persistence for cloud hosting (Neon / Supabase) via DATABASE_URL."""

    def __init__(self, database_url: str) -> None:
        normalized = database_url.strip()
        if normalized.startswith("postgres://"):
            normalized = "postgresql://" + normalized[len("postgres://") :]
        self._database_url = normalized

    def _connect(self) -> psycopg.Connection[dict[str, Any]]:
        return psycopg.connect(self._database_url, row_factory=dict_row)

    def init(self) -> None:
        """Create or migrate the meals table in PostgreSQL."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS meals (
                        id SERIAL PRIMARY KEY,
                        name TEXT NOT NULL,
                        grams DOUBLE PRECISION NOT NULL,
                        carbs_g DOUBLE PRECISION NOT NULL,
                        fiber_g DOUBLE PRECISION NOT NULL,
                        protein_g DOUBLE PRECISION NOT NULL,
                        fat_g DOUBLE PRECISION NOT NULL,
                        calories DOUBLE PRECISION NOT NULL,
                        glycemic_index DOUBLE PRECISION NOT NULL,
                        net_carbs_g DOUBLE PRECISION NOT NULL,
                        glycemic_load DOUBLE PRECISION NOT NULL,
                        traffic_light TEXT NOT NULL,
                        source TEXT NOT NULL,
                        eaten_date TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        alert_message TEXT NOT NULL DEFAULT '',
                        advice TEXT NOT NULL DEFAULT '',
                        ingredients_json TEXT NOT NULL DEFAULT '[]'
                    )
                    """
                )
                cur.execute("ALTER TABLE meals ADD COLUMN IF NOT EXISTS alert_message TEXT NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE meals ADD COLUMN IF NOT EXISTS advice TEXT NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE meals ADD COLUMN IF NOT EXISTS ingredients_json TEXT NOT NULL DEFAULT '[]'")
            conn.commit()

    def create_meal(self, meal: MealCreate) -> MealResponse:
        """Persist a meal in PostgreSQL and return it with calculated glycemic metrics."""
        eaten, net_carbs, glycemic_load, light, created_at, alert_message, advice, ingredients_json = (
            _prepare_meal_record(meal)
        )

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO meals (
                        name, grams, carbs_g, fiber_g, protein_g, fat_g, calories,
                        glycemic_index, net_carbs_g, glycemic_load, traffic_light,
                        source, eaten_date, created_at, alert_message, advice, ingredients_json
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        meal.name,
                        meal.grams,
                        meal.carbs_g,
                        meal.fiber_g,
                        meal.protein_g,
                        meal.fat_g,
                        meal.calories,
                        meal.glycemic_index,
                        net_carbs,
                        glycemic_load,
                        light,
                        meal.source,
                        eaten.isoformat(),
                        created_at.isoformat(),
                        alert_message,
                        advice,
                        ingredients_json,
                    ),
                )
                row = cur.fetchone()
            conn.commit()
        if row is None:
            raise RuntimeError("Failed to insert meal into PostgreSQL")
        return _row_to_meal(row)

    def list_meals(self, target_date: date) -> list[MealResponse]:
        """Return all meals logged on a given date, newest first."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM meals WHERE eaten_date = %s ORDER BY id DESC",
                    (target_date.isoformat(),),
                )
                rows = cur.fetchall()
        return [_row_to_meal(r) for r in rows]

    def delete_meal(self, meal_id: int) -> bool:
        """Delete a meal by ID. Returns True if a row was removed."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM meals WHERE id = %s", (meal_id,))
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    def get_daily_summary(self, target_date: date) -> DailySummary:
        """Aggregate totals for a date and compute the daily traffic-light status."""
        return _build_daily_summary(target_date, self.list_meals(target_date))


_default_sqlite_repo = SQLiteMealRepository()
_cached_postgres_url: str = ""
_cached_postgres_repo: PostgresMealRepository | None = None


def get_meal_repository() -> MealRepository:
    """FastAPI dependency provider selecting PostgreSQL (DATABASE_URL) or SQLite."""
    global _cached_postgres_url, _cached_postgres_repo
    db_url = settings.database_url.strip()
    if db_url.startswith(("postgres://", "postgresql://")):
        if _cached_postgres_repo is None or _cached_postgres_url != db_url:
            _cached_postgres_url = db_url
            _cached_postgres_repo = PostgresMealRepository(db_url)
        return _cached_postgres_repo
    return _default_sqlite_repo
