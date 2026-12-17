"""Lightweight SQLite persistence layer for meal logs."""

from datetime import date, datetime, timezone
import sqlite3
from pathlib import Path

from app.config import settings
from app.models import DailySummary, MealCreate, MealResponse
from app.services.nutrition import (
    compute_glycemic_load,
    compute_net_carbs,
    evaluate_traffic_light,
)


def _get_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or settings.database_path
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str | None = None) -> None:
    """Create the meals table if it does not already exist."""
    with _get_connection(db_path) as conn:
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
                created_at TEXT NOT NULL
            )
            """
        )


def _row_to_meal(row: sqlite3.Row) -> MealResponse:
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
        eaten_date=date.fromisoformat(row["eaten_date"]),
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def create_meal(meal: MealCreate, db_path: str | None = None) -> MealResponse:
    """Persist a meal and return it with calculated glycemic metrics."""
    eaten = meal.eaten_date or date.today()
    net_carbs = compute_net_carbs(meal.carbs_g, meal.fiber_g)
    glycemic_load = compute_glycemic_load(net_carbs, meal.glycemic_index)
    light = evaluate_traffic_light(net_carbs, settings.meal_carb_limit_g)
    created_at = datetime.now(timezone.utc)

    with _get_connection(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO meals (
                name, grams, carbs_g, fiber_g, protein_g, fat_g, calories,
                glycemic_index, net_carbs_g, glycemic_load, traffic_light,
                source, eaten_date, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            ),
        )
        row = conn.execute("SELECT * FROM meals WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return _row_to_meal(row)


def list_meals(target_date: date, db_path: str | None = None) -> list[MealResponse]:
    """Return all meals logged on a given date, newest first."""
    with _get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM meals WHERE eaten_date = ? ORDER BY id DESC",
            (target_date.isoformat(),),
        ).fetchall()
    return [_row_to_meal(r) for r in rows]


def delete_meal(meal_id: int, db_path: str | None = None) -> bool:
    """Delete a meal by ID. Returns True if a row was removed."""
    with _get_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM meals WHERE id = ?", (meal_id,))
        return cursor.rowcount > 0


def get_daily_summary(target_date: date, db_path: str | None = None) -> DailySummary:
    """Aggregate totals for a date and compute the daily traffic-light status."""
    meals = list_meals(target_date, db_path=db_path)
    total_carbs = round(sum(m.carbs_g for m in meals), 1)
    total_fiber = round(sum(m.fiber_g for m in meals), 1)
    total_net_carbs = round(sum(m.net_carbs_g for m in meals), 1)
    total_gl = round(sum(m.glycemic_load for m in meals), 1)
    total_calories = round(sum(m.calories for m in meals), 1)
    remaining = round(settings.daily_carb_limit_g - total_net_carbs, 1)

    carb_light = evaluate_traffic_light(total_net_carbs, settings.daily_carb_limit_g)
    gl_light = evaluate_traffic_light(total_gl, settings.daily_glycemic_load_limit)
    severity = {"green": 0, "yellow": 1, "red": 2}
    overall = carb_light if severity[carb_light] >= severity[gl_light] else gl_light

    return DailySummary(
        target_date=target_date,
        meal_count=len(meals),
        total_carbs_g=total_carbs,
        total_fiber_g=total_fiber,
        total_net_carbs_g=total_net_carbs,
        total_glycemic_load=total_gl,
        total_calories=total_calories,
        daily_carb_limit_g=settings.daily_carb_limit_g,
        daily_glycemic_load_limit=settings.daily_glycemic_load_limit,
        remaining_carbs_g=remaining,
        traffic_light=overall,
    )
