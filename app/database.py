"""SQLite and PostgreSQL implementations of multi-user MealRepository."""

from collections.abc import Mapping
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.config import settings
from app.models import (
    DailySummary,
    IngredientBreakdown,
    MealCreate,
    MealResponse,
    UserGoals,
    UserProfile,
)
from app.repositories import MealRepository
from app.services.nutrition import (
    compute_glycemic_load,
    compute_net_carbs,
    evaluate_spike_alert,
    evaluate_traffic_light,
)


def default_user_goals() -> UserGoals:
    """Build default UserGoals from runtime configuration."""
    return UserGoals(
        daily_calorie_limit=settings.daily_calorie_limit,
        daily_protein_goal_g=settings.daily_protein_goal_g,
        daily_fat_limit_g=settings.daily_fat_limit_g,
        daily_fiber_goal_g=settings.daily_fiber_goal_g,
        daily_carb_limit_g=settings.daily_carb_limit_g,
        daily_glycemic_load_limit=settings.daily_glycemic_load_limit,
        meal_carb_limit_g=settings.meal_carb_limit_g,
    )


def _row_to_user(row: Mapping[str, Any]) -> UserProfile:
    keys = row.keys()
    hp = str(row["health_profile"]) if "health_profile" in keys and row["health_profile"] else "prediabetes"
    if hp not in {"prediabetes", "diabetes", "weight_loss", "general"}:
        hp = "prediabetes"
    return UserProfile(
        id=row["id"],
        username=row["username"],
        goals=UserGoals(
            health_profile=hp,
            daily_calorie_limit=row["daily_calorie_limit"],
            daily_protein_goal_g=row["daily_protein_goal_g"],
            daily_fat_limit_g=row["daily_fat_limit_g"],
            daily_fiber_goal_g=row["daily_fiber_goal_g"],
            daily_carb_limit_g=row["daily_carb_limit_g"],
            daily_glycemic_load_limit=row["daily_glycemic_load_limit"],
            meal_carb_limit_g=row["meal_carb_limit_g"],
        ),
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


def _fallback_meal_alert(
    net_carbs_g: float,
    glycemic_index: float,
    glycemic_load: float,
    meal_carb_limit_g: float,
) -> str:
    _, _, msg = evaluate_spike_alert(
        net_carbs_g=net_carbs_g,
        glycemic_index=glycemic_index,
        glycemic_load=glycemic_load,
        meal_carb_limit_g=meal_carb_limit_g,
        remaining_daily_carbs_g=9999.0,
        high_gi_threshold=settings.high_gi_threshold,
    )
    return msg


def _row_to_meal(row: Mapping[str, Any], meal_carb_limit_g: float) -> MealResponse:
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
            meal_carb_limit_g,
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


def _prepare_meal_record(
    meal: MealCreate,
    meal_carb_limit_g: float,
) -> tuple[date, float, float, str, datetime, str, str, str]:
    eaten = meal.eaten_date or date.today()
    net_carbs = compute_net_carbs(meal.carbs_g, meal.fiber_g)
    glycemic_load = compute_glycemic_load(net_carbs, meal.glycemic_index)
    light, _, computed_alert = evaluate_spike_alert(
        net_carbs_g=net_carbs,
        glycemic_index=meal.glycemic_index,
        glycemic_load=glycemic_load,
        meal_carb_limit_g=meal_carb_limit_g,
        remaining_daily_carbs_g=9999.0,
        high_gi_threshold=settings.high_gi_threshold,
    )
    alert_message = meal.alert_message.strip() or computed_alert
    advice = meal.advice.strip()
    ingredients_json = json.dumps([item.model_dump() for item in meal.ingredients], ensure_ascii=False)
    created_at = datetime.now(timezone.utc)
    return eaten, net_carbs, glycemic_load, light, created_at, alert_message, advice, ingredients_json


def _recalculate_meal_from_weights(
    existing: MealResponse,
    meal_carb_limit_g: float,
    grams: float | None = None,
    ingredient_grams: list[float] | None = None,
) -> tuple[float, float, float, float, float, float, float, float, float, str, str, str]:
    """Scale macros and glycemic metrics proportionally when user edits ingredient or total weights."""
    updated_ings = [i.model_copy() for i in existing.ingredients]
    old_total_grams = existing.grams

    if ingredient_grams is not None and updated_ings and len(ingredient_grams) == len(updated_ings):
        new_ings: list[IngredientBreakdown] = []
        for ing, new_g in zip(updated_ings, ingredient_grams):
            safe_g = round(max(0.0, min(5000.0, float(new_g))), 1)
            ratio = (safe_g / ing.grams) if ing.grams > 0 else 0.0
            new_ings.append(
                IngredientBreakdown(
                    name=ing.name,
                    grams=safe_g,
                    carbs_g=round(ing.carbs_g * ratio, 1),
                    fiber_g=round(ing.fiber_g * ratio, 1),
                    protein_g=round(ing.protein_g * ratio, 1),
                    fat_g=round(ing.fat_g * ratio, 1),
                    calories=round(ing.calories * ratio, 1),
                    glycemic_index=ing.glycemic_index,
                )
            )
        updated_ings = new_ings
        new_grams = max(1.0, round(sum(i.grams for i in updated_ings), 1))
        new_carbs = round(sum(i.carbs_g for i in updated_ings), 1)
        new_fiber = round(sum(i.fiber_g for i in updated_ings), 1)

        has_full_macros = any(
            (i.calories > 0 or i.protein_g > 0 or i.fat_g > 0) for i in existing.ingredients
        )
        if has_full_macros:
            new_protein = round(sum(i.protein_g for i in updated_ings), 1)
            new_fat = round(sum(i.fat_g for i in updated_ings), 1)
            new_calories = round(sum(i.calories for i in updated_ings), 1)
        else:
            # Legacy meals saved before per-ingredient calories/protein/fat: scale by weight ratio
            scale = (new_grams / old_total_grams) if old_total_grams > 0 else 1.0
            new_protein = round(existing.protein_g * scale, 1)
            new_fat = round(existing.fat_g * scale, 1)
            new_calories = round(existing.calories * scale, 1)

        total_net = sum(compute_net_carbs(i.carbs_g, i.fiber_g) for i in updated_ings)
        if total_net > 0:
            new_gi = round(
                sum(compute_net_carbs(i.carbs_g, i.fiber_g) * i.glycemic_index for i in updated_ings) / total_net,
                1,
            )
        else:
            new_gi = 0.0
    elif grams is not None:
        new_grams = round(max(1.0, min(5000.0, float(grams))), 1)
        scale = (new_grams / old_total_grams) if old_total_grams > 0 else 1.0
        new_carbs = round(existing.carbs_g * scale, 1)
        new_fiber = round(existing.fiber_g * scale, 1)
        new_protein = round(existing.protein_g * scale, 1)
        new_fat = round(existing.fat_g * scale, 1)
        new_calories = round(existing.calories * scale, 1)
        new_gi = existing.glycemic_index
        updated_ings = [
            IngredientBreakdown(
                name=i.name,
                grams=round(i.grams * scale, 1),
                carbs_g=round(i.carbs_g * scale, 1),
                fiber_g=round(i.fiber_g * scale, 1),
                protein_g=round(i.protein_g * scale, 1),
                fat_g=round(i.fat_g * scale, 1),
                calories=round(i.calories * scale, 1),
                glycemic_index=i.glycemic_index,
            )
            for i in updated_ings
        ]
    else:
        raise ValueError("Provide grams or ingredient_grams matching existing ingredients")

    net_carbs = compute_net_carbs(new_carbs, new_fiber)
    glycemic_load = compute_glycemic_load(net_carbs, new_gi)
    light, _, alert_msg = evaluate_spike_alert(
        net_carbs_g=net_carbs,
        glycemic_index=new_gi,
        glycemic_load=glycemic_load,
        meal_carb_limit_g=meal_carb_limit_g,
        remaining_daily_carbs_g=9999.0,
        high_gi_threshold=settings.high_gi_threshold,
    )
    ingredients_json = json.dumps([item.model_dump() for item in updated_ings], ensure_ascii=False)
    return (
        new_grams,
        new_carbs,
        new_fiber,
        new_protein,
        new_fat,
        new_calories,
        new_gi,
        net_carbs,
        glycemic_load,
        light,
        alert_msg,
        ingredients_json,
    )


def _build_daily_summary(
    target_date: date,
    meals: list[MealResponse],
    goals: UserGoals,
) -> DailySummary:
    total_carbs = round(sum(m.carbs_g for m in meals), 1)
    total_fiber = round(sum(m.fiber_g for m in meals), 1)
    total_net_carbs = round(sum(m.net_carbs_g for m in meals), 1)
    total_gl = round(sum(m.glycemic_load for m in meals), 1)
    total_protein = round(sum(m.protein_g for m in meals), 1)
    total_fat = round(sum(m.fat_g for m in meals), 1)
    total_calories = round(sum(m.calories for m in meals), 1)
    remaining = round(goals.daily_carb_limit_g - total_net_carbs, 1)
    remaining_kcal = round(goals.daily_calorie_limit - total_calories, 1)

    carb_light = evaluate_traffic_light(total_net_carbs, goals.daily_carb_limit_g)
    gl_light = evaluate_traffic_light(total_gl, goals.daily_glycemic_load_limit)
    severity = {"green": 0, "yellow": 1, "red": 2}
    overall = carb_light if severity[carb_light] >= severity[gl_light] else gl_light
    calorie_light = evaluate_traffic_light(total_calories, goals.daily_calorie_limit)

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
        daily_carb_limit_g=goals.daily_carb_limit_g,
        daily_glycemic_load_limit=goals.daily_glycemic_load_limit,
        daily_calorie_limit=goals.daily_calorie_limit,
        daily_protein_goal_g=goals.daily_protein_goal_g,
        daily_fat_limit_g=goals.daily_fat_limit_g,
        daily_fiber_goal_g=goals.daily_fiber_goal_g,
        remaining_carbs_g=remaining,
        remaining_calories=remaining_kcal,
        traffic_light=overall,
        calorie_traffic_light=calorie_light,
    )


class SQLiteMealRepository:
    """Lightweight SQLite persistence implementing the multi-user MealRepository contract."""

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
        """Create or migrate users and meals tables in SQLite."""
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    pin_hash TEXT NOT NULL,
                    health_profile TEXT NOT NULL DEFAULT 'prediabetes',
                    daily_calorie_limit REAL NOT NULL,
                    daily_protein_goal_g REAL NOT NULL,
                    daily_fat_limit_g REAL NOT NULL,
                    daily_fiber_goal_g REAL NOT NULL,
                    daily_carb_limit_g REAL NOT NULL,
                    daily_glycemic_load_limit REAL NOT NULL,
                    meal_carb_limit_g REAL NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS meals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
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
            existing_users = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "health_profile" not in existing_users:
                conn.execute("ALTER TABLE users ADD COLUMN health_profile TEXT NOT NULL DEFAULT 'prediabetes'")
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(meals)").fetchall()}
            if "user_id" not in existing:
                conn.execute("ALTER TABLE meals ADD COLUMN user_id INTEGER")
            if "alert_message" not in existing:
                conn.execute("ALTER TABLE meals ADD COLUMN alert_message TEXT NOT NULL DEFAULT ''")
            if "advice" not in existing:
                conn.execute("ALTER TABLE meals ADD COLUMN advice TEXT NOT NULL DEFAULT ''")
            if "ingredients_json" not in existing:
                conn.execute("ALTER TABLE meals ADD COLUMN ingredients_json TEXT NOT NULL DEFAULT '[]'")

    def count_users(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
            return int(row["cnt"]) if row else 0

    def create_user(self, username: str, pin_hash: str) -> UserProfile:
        clean_name = username.strip().lower()
        goals = default_user_goals()
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            is_first = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"] == 0
            cursor = conn.execute(
                """
                INSERT INTO users (
                    username, pin_hash, daily_calorie_limit, daily_protein_goal_g,
                    daily_fat_limit_g, daily_fiber_goal_g, daily_carb_limit_g,
                    daily_glycemic_load_limit, meal_carb_limit_g, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_name,
                    pin_hash,
                    goals.daily_calorie_limit,
                    goals.daily_protein_goal_g,
                    goals.daily_fat_limit_g,
                    goals.daily_fiber_goal_g,
                    goals.daily_carb_limit_g,
                    goals.daily_glycemic_load_limit,
                    goals.meal_carb_limit_g,
                    created_at,
                ),
            )
            user_id = cursor.lastrowid
            if is_first:
                conn.execute("UPDATE meals SET user_id = ? WHERE user_id IS NULL", (user_id,))
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row)

    def get_user_auth_by_username(self, username: str) -> tuple[UserProfile, str] | None:
        clean_name = username.strip().lower()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (clean_name,)).fetchone()
        if row is None:
            return None
        return _row_to_user(row), str(row["pin_hash"])

    def get_user_by_id(self, user_id: int) -> UserProfile | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row) if row is not None else None

    def ensure_local_user(self) -> UserProfile:
        existing = self.get_user_auth_by_username("local")
        if existing is not None:
            return existing[0]
        return self.create_user("local", "disabled")

    def update_user_goals(self, user_id: int, goals: UserGoals) -> UserProfile:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE users SET
                    health_profile = ?,
                    daily_calorie_limit = ?,
                    daily_protein_goal_g = ?,
                    daily_fat_limit_g = ?,
                    daily_fiber_goal_g = ?,
                    daily_carb_limit_g = ?,
                    daily_glycemic_load_limit = ?,
                    meal_carb_limit_g = ?
                WHERE id = ?
                """,
                (
                    goals.health_profile,
                    goals.daily_calorie_limit,
                    goals.daily_protein_goal_g,
                    goals.daily_fat_limit_g,
                    goals.daily_fiber_goal_g,
                    goals.daily_carb_limit_g,
                    goals.daily_glycemic_load_limit,
                    goals.meal_carb_limit_g,
                    user_id,
                ),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise ValueError("User not found")
        return _row_to_user(row)

    def _user_goals(self, user_id: int) -> UserGoals:
        user = self.get_user_by_id(user_id)
        return user.goals if user else default_user_goals()

    def create_meal(self, user_id: int, meal: MealCreate) -> MealResponse:
        goals = self._user_goals(user_id)
        eaten, net_carbs, glycemic_load, light, created_at, alert_message, advice, ingredients_json = (
            _prepare_meal_record(meal, goals.meal_carb_limit_g)
        )
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO meals (
                    user_id, name, grams, carbs_g, fiber_g, protein_g, fat_g, calories,
                    glycemic_index, net_carbs_g, glycemic_load, traffic_light,
                    source, eaten_date, created_at, alert_message, advice, ingredients_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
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
        return _row_to_meal(row, goals.meal_carb_limit_g)

    def list_meals(self, user_id: int, target_date: date) -> list[MealResponse]:
        goals = self._user_goals(user_id)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM meals WHERE user_id = ? AND eaten_date = ? ORDER BY id DESC",
                (user_id, target_date.isoformat()),
            ).fetchall()
        return [_row_to_meal(r, goals.meal_carb_limit_g) for r in rows]

    def list_meals_range(
        self,
        user_id: int,
        start_date: date,
        end_date: date,
    ) -> list[MealResponse]:
        goals = self._user_goals(user_id)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM meals
                WHERE user_id = ? AND eaten_date >= ? AND eaten_date <= ?
                ORDER BY eaten_date ASC, id ASC
                """,
                (user_id, start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
        return [_row_to_meal(r, goals.meal_carb_limit_g) for r in rows]

    def delete_meal(self, user_id: int, meal_id: int) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM meals WHERE id = ? AND user_id = ?",
                (meal_id, user_id),
            )
            return cursor.rowcount > 0

    def update_meal_weights(
        self,
        user_id: int,
        meal_id: int,
        grams: float | None = None,
        ingredient_grams: list[float] | None = None,
    ) -> MealResponse | None:
        goals = self._user_goals(user_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM meals WHERE id = ? AND user_id = ?",
                (meal_id, user_id),
            ).fetchone()
            if row is None:
                return None
            existing = _row_to_meal(row, goals.meal_carb_limit_g)
            recalc = _recalculate_meal_from_weights(
                existing,
                goals.meal_carb_limit_g,
                grams=grams,
                ingredient_grams=ingredient_grams,
            )
            conn.execute(
                """
                UPDATE meals SET
                    grams = ?, carbs_g = ?, fiber_g = ?, protein_g = ?, fat_g = ?,
                    calories = ?, glycemic_index = ?, net_carbs_g = ?, glycemic_load = ?,
                    traffic_light = ?, alert_message = ?, ingredients_json = ?
                WHERE id = ? AND user_id = ?
                """,
                (*recalc, meal_id, user_id),
            )
            updated = conn.execute(
                "SELECT * FROM meals WHERE id = ? AND user_id = ?",
                (meal_id, user_id),
            ).fetchone()
        return _row_to_meal(updated, goals.meal_carb_limit_g) if updated is not None else None

    def get_daily_summary(self, user_id: int, target_date: date) -> DailySummary:
        goals = self._user_goals(user_id)
        return _build_daily_summary(target_date, self.list_meals(user_id, target_date), goals)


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
        """Create or migrate users and meals tables in PostgreSQL."""
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id SERIAL PRIMARY KEY,
                        username TEXT NOT NULL UNIQUE,
                        pin_hash TEXT NOT NULL,
                        health_profile TEXT NOT NULL DEFAULT 'prediabetes',
                        daily_calorie_limit DOUBLE PRECISION NOT NULL,
                        daily_protein_goal_g DOUBLE PRECISION NOT NULL,
                        daily_fat_limit_g DOUBLE PRECISION NOT NULL,
                        daily_fiber_goal_g DOUBLE PRECISION NOT NULL,
                        daily_carb_limit_g DOUBLE PRECISION NOT NULL,
                        daily_glycemic_load_limit DOUBLE PRECISION NOT NULL,
                        meal_carb_limit_g DOUBLE PRECISION NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS meals (
                        id SERIAL PRIMARY KEY,
                        user_id INTEGER,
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
                cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS health_profile TEXT NOT NULL DEFAULT 'prediabetes'")
                cur.execute("ALTER TABLE meals ADD COLUMN IF NOT EXISTS user_id INTEGER")
                cur.execute("ALTER TABLE meals ADD COLUMN IF NOT EXISTS alert_message TEXT NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE meals ADD COLUMN IF NOT EXISTS advice TEXT NOT NULL DEFAULT ''")
                cur.execute("ALTER TABLE meals ADD COLUMN IF NOT EXISTS ingredients_json TEXT NOT NULL DEFAULT '[]'")
            conn.commit()

    def count_users(self) -> int:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS cnt FROM users")
                row = cur.fetchone()
        return int(row["cnt"]) if row else 0

    def create_user(self, username: str, pin_hash: str) -> UserProfile:
        clean_name = username.strip().lower()
        goals = default_user_goals()
        created_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS cnt FROM users")
                is_first = (cur.fetchone() or {}).get("cnt", 0) == 0
                cur.execute(
                    """
                    INSERT INTO users (
                        username, pin_hash, daily_calorie_limit, daily_protein_goal_g,
                        daily_fat_limit_g, daily_fiber_goal_g, daily_carb_limit_g,
                        daily_glycemic_load_limit, meal_carb_limit_g, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        clean_name,
                        pin_hash,
                        goals.daily_calorie_limit,
                        goals.daily_protein_goal_g,
                        goals.daily_fat_limit_g,
                        goals.daily_fiber_goal_g,
                        goals.daily_carb_limit_g,
                        goals.daily_glycemic_load_limit,
                        goals.meal_carb_limit_g,
                        created_at,
                    ),
                )
                row = cur.fetchone()
                if row is None:
                    raise RuntimeError("Failed to create user in PostgreSQL")
                if is_first:
                    cur.execute("UPDATE meals SET user_id = %s WHERE user_id IS NULL", (row["id"],))
            conn.commit()
        return _row_to_user(row)

    def get_user_auth_by_username(self, username: str) -> tuple[UserProfile, str] | None:
        clean_name = username.strip().lower()
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE username = %s", (clean_name,))
                row = cur.fetchone()
        if row is None:
            return None
        return _row_to_user(row), str(row["pin_hash"])

    def get_user_by_id(self, user_id: int) -> UserProfile | None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
        return _row_to_user(row) if row is not None else None

    def ensure_local_user(self) -> UserProfile:
        existing = self.get_user_auth_by_username("local")
        if existing is not None:
            return existing[0]
        return self.create_user("local", "disabled")

    def update_user_goals(self, user_id: int, goals: UserGoals) -> UserProfile:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE users SET
                        health_profile = %s,
                        daily_calorie_limit = %s,
                        daily_protein_goal_g = %s,
                        daily_fat_limit_g = %s,
                        daily_fiber_goal_g = %s,
                        daily_carb_limit_g = %s,
                        daily_glycemic_load_limit = %s,
                        meal_carb_limit_g = %s
                    WHERE id = %s
                    RETURNING *
                    """,
                    (
                        goals.health_profile,
                        goals.daily_calorie_limit,
                        goals.daily_protein_goal_g,
                        goals.daily_fat_limit_g,
                        goals.daily_fiber_goal_g,
                        goals.daily_carb_limit_g,
                        goals.daily_glycemic_load_limit,
                        goals.meal_carb_limit_g,
                        user_id,
                    ),
                )
                row = cur.fetchone()
            conn.commit()
        if row is None:
            raise ValueError("User not found")
        return _row_to_user(row)

    def _user_goals(self, user_id: int) -> UserGoals:
        user = self.get_user_by_id(user_id)
        return user.goals if user else default_user_goals()

    def create_meal(self, user_id: int, meal: MealCreate) -> MealResponse:
        goals = self._user_goals(user_id)
        eaten, net_carbs, glycemic_load, light, created_at, alert_message, advice, ingredients_json = (
            _prepare_meal_record(meal, goals.meal_carb_limit_g)
        )
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO meals (
                        user_id, name, grams, carbs_g, fiber_g, protein_g, fat_g, calories,
                        glycemic_index, net_carbs_g, glycemic_load, traffic_light,
                        source, eaten_date, created_at, alert_message, advice, ingredients_json
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (
                        user_id,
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
        return _row_to_meal(row, goals.meal_carb_limit_g)

    def list_meals(self, user_id: int, target_date: date) -> list[MealResponse]:
        goals = self._user_goals(user_id)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM meals WHERE user_id = %s AND eaten_date = %s ORDER BY id DESC",
                    (user_id, target_date.isoformat()),
                )
                rows = cur.fetchall()
        return [_row_to_meal(r, goals.meal_carb_limit_g) for r in rows]

    def list_meals_range(
        self,
        user_id: int,
        start_date: date,
        end_date: date,
    ) -> list[MealResponse]:
        goals = self._user_goals(user_id)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT * FROM meals
                    WHERE user_id = %s AND eaten_date >= %s AND eaten_date <= %s
                    ORDER BY eaten_date ASC, id ASC
                    """,
                    (user_id, start_date.isoformat(), end_date.isoformat()),
                )
                rows = cur.fetchall()
        return [_row_to_meal(r, goals.meal_carb_limit_g) for r in rows]

    def delete_meal(self, user_id: int, meal_id: int) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM meals WHERE id = %s AND user_id = %s",
                    (meal_id, user_id),
                )
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    def update_meal_weights(
        self,
        user_id: int,
        meal_id: int,
        grams: float | None = None,
        ingredient_grams: list[float] | None = None,
    ) -> MealResponse | None:
        goals = self._user_goals(user_id)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM meals WHERE id = %s AND user_id = %s",
                    (meal_id, user_id),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                existing = _row_to_meal(row, goals.meal_carb_limit_g)
                recalc = _recalculate_meal_from_weights(
                    existing,
                    goals.meal_carb_limit_g,
                    grams=grams,
                    ingredient_grams=ingredient_grams,
                )
                cur.execute(
                    """
                    UPDATE meals SET
                        grams = %s, carbs_g = %s, fiber_g = %s, protein_g = %s, fat_g = %s,
                        calories = %s, glycemic_index = %s, net_carbs_g = %s, glycemic_load = %s,
                        traffic_light = %s, alert_message = %s, ingredients_json = %s
                    WHERE id = %s AND user_id = %s
                    RETURNING *
                    """,
                    (*recalc, meal_id, user_id),
                )
                updated = cur.fetchone()
            conn.commit()
        return _row_to_meal(updated, goals.meal_carb_limit_g) if updated is not None else None

    def get_daily_summary(self, user_id: int, target_date: date) -> DailySummary:
        goals = self._user_goals(user_id)
        return _build_daily_summary(target_date, self.list_meals(user_id, target_date), goals)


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
