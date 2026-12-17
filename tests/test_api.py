"""Unit and API tests for diet-tracker-api."""

from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import pytest

from app.config import settings
from app.database import init_db
from app.main import app
from app.models import BarcodeProduct


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    """Use a fresh temporary SQLite database for every test."""
    db_file = str(tmp_path / "test_diet.db")
    settings.database_path = db_file
    init_db(db_file)
    yield


client = TestClient(app)


def test_health_endpoint():
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "diet-tracker-api"


def test_pwa_served_at_root():
    response = client.get("/")
    assert response.status_code == 200
    assert "Prediabetes" in response.text


def test_log_meal_and_daily_summary_traffic_light():
    # Low-carb meal -> green
    resp = client.post(
        "/api/v1/meals",
        json={
            "name": "Ensalada con salmón",
            "grams": 250,
            "carbs_g": 12.0,
            "fiber_g": 4.0,
            "protein_g": 28.0,
            "fat_g": 14.0,
            "calories": 310,
            "glycemic_index": 30,
        },
    )
    assert resp.status_code == 201
    meal = resp.json()
    assert meal["net_carbs_g"] == 8.0
    assert meal["glycemic_load"] == 2.4
    assert meal["traffic_light"] == "green"

    summary = client.get("/api/v1/summary").json()
    assert summary["meal_count"] == 1
    assert summary["total_net_carbs_g"] == 8.0
    assert summary["traffic_light"] == "green"


def test_high_carb_meal_triggers_red_alert():
    resp = client.post(
        "/api/v1/meals",
        json={
            "name": "Arroz blanco grande",
            "grams": 300,
            "carbs_g": 85.0,
            "fiber_g": 1.0,
            "glycemic_index": 73,
        },
    )
    assert resp.status_code == 201
    assert resp.json()["traffic_light"] == "red"


def test_barcode_validation_rejects_non_numeric():
    resp = client.get("/api/v1/barcode/abc-invalid")
    assert resp.status_code == 400


def test_barcode_lookup_returns_normalized_product():
    mock_product = BarcodeProduct(
        barcode="8410076472106",
        product_name="Lentejas cocidas",
        carbs_per_100g=13.5,
        fiber_per_100g=4.2,
        sugars_per_100g=0.8,
        protein_per_100g=6.5,
        fat_per_100g=0.5,
        calories_per_100g=92.0,
    )
    with patch("app.main.fetch_product_by_barcode", new=AsyncMock(return_value=mock_product)):
        resp = client.get("/api/v1/barcode/8410076472106")
    assert resp.status_code == 200
    assert resp.json()["product_name"] == "Lentejas cocidas"
