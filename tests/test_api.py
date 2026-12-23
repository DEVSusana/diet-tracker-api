"""Unit, API, and OWASP security tests for multi-user diet-tracker-api."""

import asyncio
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx
import pytest

from app.auth import (
    LOGIN_MAX_ATTEMPTS,
    SESSION_COOKIE_NAME,
    build_user_session_cookie,
    login_rate_limiter,
    parse_user_session_cookie,
)
from app.config import settings
from app.database import PostgresMealRepository, SQLiteMealRepository, get_meal_repository
from app.main import app
from app.models import BarcodeProduct, GoalSuggestResponse, UserGoals
from app.services.gemini_nutrition import _build_analysis_response, _call_gemini


@pytest.fixture(autouse=True)
def isolated_repository(tmp_path):
    """Inject an isolated SQLiteMealRepository per test via FastAPI DI override."""
    repo = SQLiteMealRepository(db_path=str(tmp_path / "test_diet.db"))
    repo.init()
    settings.gemini_api_key = ""
    settings.app_access_pin = ""
    settings.invite_code = ""
    settings.session_secret = ""
    settings.database_url = ""
    login_rate_limiter.clear_all()
    client.cookies.clear()
    app.dependency_overrides[get_meal_repository] = lambda: repo
    yield
    settings.app_access_pin = ""
    settings.invite_code = ""
    settings.session_secret = ""
    settings.database_url = ""
    login_rate_limiter.clear_all()
    client.cookies.clear()
    app.dependency_overrides.clear()


client = TestClient(app)


def test_health_endpoint_and_security_headers():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "script-src 'self'" in response.headers["content-security-policy"]


def test_pwa_shell_assets_served_cleanly():
    html = client.get("/")
    assert html.status_code == 200
    assert "Diet Tracker" in html.text
    assert "/static/app.js" in html.text
    assert "<script>" not in html.text

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert sw.headers["service-worker-allowed"] == "/"


def test_log_meal_and_daily_summary_traffic_light():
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
    assert summary["total_calories"] == 310.0
    assert summary["total_protein_g"] == 28.0
    assert summary["total_fat_g"] == 14.0
    assert summary["total_fiber_g"] == 4.0
    assert summary["remaining_calories"] == settings.daily_calorie_limit - 310.0
    assert summary["traffic_light"] == "green"
    assert summary["calorie_traffic_light"] == "green"


def test_meal_persists_alert_advice_and_ingredients_for_detail_view():
    resp = client.post(
        "/api/v1/meals",
        json={
            "name": "Desayuno con churros",
            "grams": 160,
            "carbs_g": 48.0,
            "fiber_g": 3.0,
            "protein_g": 10.0,
            "fat_g": 14.0,
            "calories": 380,
            "glycemic_index": 76,
            "source": "ai_text",
            "alert_message": "Riesgo alto de pico de azúcar por IG alto (76).",
            "advice": "Camina 15 minutos después de desayunar.",
            "ingredients": [
                {"name": "Churros", "grams": 80, "carbs_g": 36.0, "fiber_g": 1.0, "glycemic_index": 80},
            ],
        },
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["traffic_light"] == "red"
    assert "pico de azúcar" in created["alert_message"]
    assert created["advice"] == "Camina 15 minutos después de desayunar."
    assert len(created["ingredients"]) == 1

    listed = client.get("/api/v1/meals").json()
    assert listed[0]["alert_message"] == created["alert_message"]
    assert listed[0]["ingredients"][0]["name"] == "Churros"


def test_analyze_text_triggers_glucose_spike_alert_for_pan_cristal():
    gemini_mock_json = {
        "dish_name": "Bocadillo de jamón serrano con pan cristal",
        "grams": 150,
        "carbs_g": 44.0,
        "fiber_g": 2.0,
        "protein_g": 19.0,
        "fat_g": 7.5,
        "calories": 320,
        "glycemic_index": 75,
        "advice": "El pan cristal es harina refinada de absorción rápida; caminar 15 min ayuda a frenar el pico.",
        "ingredients": [
            {"name": "Pan cristal", "grams": 90, "carbs_g": 43.5, "fiber_g": 2.0, "glycemic_index": 75},
            {"name": "Jamón serrano", "grams": 60, "carbs_g": 0.5, "fiber_g": 0.0, "glycemic_index": 0},
        ],
    }
    expected = _build_analysis_response(gemini_mock_json, remaining_daily_carbs_g=115.0, source="ai_text")

    with patch("app.main.analyze_meal_text", new=AsyncMock(return_value=expected)):
        resp = client.post(
            "/api/v1/meals/analyze",
            json={"description": "me he comido un bocadillo de jamón con pan cristal"},
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["traffic_light"] == "red"
    assert body["spike_risk"] == "high"
    assert "pico de azúcar" in body["alert_message"]
    assert len(body["ingredients"]) == 2


def test_analyze_text_returns_503_when_api_key_missing():
    resp = client.post(
        "/api/v1/meals/analyze",
        json={"description": "un café con leche y tostada integral"},
    )
    assert resp.status_code == 503
    assert "GEMINI_API_KEY" in resp.json()["detail"]


def test_analyze_photo_rejects_non_image_mime_type():
    resp = client.post(
        "/api/v1/meals/analyze-photo",
        files={"photo": ("malware.txt", b"not an image", "text/plain")},
    )
    assert resp.status_code == 400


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


def test_multiuser_register_login_logout_and_docs_protection():
    settings.invite_code = "INVITE-2026"

    assert client.get("/health").status_code == 200
    assert client.get("/api/v1/summary").status_code == 401
    assert client.get("/docs").status_code == 401
    assert client.get("/openapi.json").status_code == 401

    bad_invite = client.post(
        "/api/v1/auth/register",
        json={"username": "susana", "pin": "482910", "invite_code": "WRONG"},
    )
    assert bad_invite.status_code == 403

    reg = client.post(
        "/api/v1/auth/register",
        json={"username": "susana", "pin": "482910", "invite_code": "INVITE-2026"},
    )
    assert reg.status_code == 201
    set_cookie = reg.headers.get("set-cookie", "")
    assert SESSION_COOKIE_NAME in set_cookie
    assert "HttpOnly" in set_cookie
    assert "482910" not in set_cookie

    assert client.get("/api/v1/summary").status_code == 200
    assert client.get("/docs").status_code == 200
    assert client.get("/openapi.json").status_code == 200

    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.get("/api/v1/summary").status_code == 401

    relogin = client.post("/api/v1/auth/login", json={"username": "susana", "pin": "482910"})
    assert relogin.status_code == 200
    assert relogin.json()["username"] == "susana"


def test_multiuser_bola_isolation_and_personalized_goals():
    settings.invite_code = "FAMILIA-OK"

    # Susana registers and logs a meal
    r1 = client.post(
        "/api/v1/auth/register",
        json={"username": "susana", "pin": "1111", "invite_code": "FAMILIA-OK"},
    )
    assert r1.status_code == 201
    meal_resp = client.post(
        "/api/v1/meals",
        json={"name": "Tostada integral", "grams": 80, "carbs_g": 24.0, "calories": 190},
    )
    assert meal_resp.status_code == 201
    susana_meal_id = meal_resp.json()["id"]

    # Eliezer registers separately with his own goals
    client.post("/api/v1/auth/logout")
    r2 = client.post(
        "/api/v1/auth/register",
        json={"username": "eliezer", "pin": "2222", "invite_code": "FAMILIA-OK"},
    )
    assert r2.status_code == 201

    # OWASP API1 (BOLA): Eliezer must not see or delete Susana's meals
    assert client.get("/api/v1/meals").json() == []
    assert client.delete(f"/api/v1/meals/{susana_meal_id}").status_code == 404

    # Eliezer updates his own goals & health_profile (via Gemini suggestion + PUT)
    suggested = GoalSuggestResponse(
        goals=UserGoals(
            health_profile="diabetes",
            daily_calorie_limit=2200.0,
            daily_protein_goal_g=150.0,
            daily_fat_limit_g=75.0,
            daily_fiber_goal_g=35.0,
            daily_carb_limit_g=180.0,
            daily_glycemic_load_limit=100.0,
            meal_carb_limit_g=55.0,
        ),
        explanation="Plan enfocado a control estricto de diabetes.",
    )
    with patch("app.main.suggest_goals_from_profile", new=AsyncMock(return_value=suggested)):
        sugg_resp = client.post(
            "/api/v1/profile/suggest-goals",
            json={"profile_description": "Diabetes tipo 2, 178 cm 82 kg"},
        )
    assert sugg_resp.status_code == 200
    assert sugg_resp.json()["goals"]["health_profile"] == "diabetes"
    assert sugg_resp.json()["goals"]["daily_calorie_limit"] == 2200.0

    upd = client.put("/api/v1/profile/goals", json=suggested.goals.model_dump())
    assert upd.status_code == 200
    assert upd.json()["goals"]["health_profile"] == "diabetes"
    assert client.get("/api/v1/auth/status").json()["health_profile"] == "diabetes"
    assert client.get("/api/v1/summary").json()["daily_calorie_limit"] == 2200.0

    # Susana still has her own meal and her own default 1750 kcal goal
    client.post("/api/v1/auth/logout")
    assert client.post("/api/v1/auth/login", json={"username": "susana", "pin": "1111"}).status_code == 200
    assert len(client.get("/api/v1/meals").json()) == 1
    assert client.get("/api/v1/summary").json()["daily_calorie_limit"] == 1750.0


def test_login_rate_limit_blocks_pin_brute_force():
    settings.invite_code = "SECRET-INV"
    client.post(
        "/api/v1/auth/register",
        json={"username": "susana", "pin": "482910", "invite_code": "SECRET-INV"},
    )
    client.post("/api/v1/auth/logout")
    headers = {"X-Forwarded-For": "203.0.113.42"}

    for _ in range(LOGIN_MAX_ATTEMPTS):
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": "susana", "pin": "000000"},
            headers=headers,
        )
        assert resp.status_code == 401

    blocked = client.post(
        "/api/v1/auth/login",
        json={"username": "susana", "pin": "482910"},
        headers=headers,
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_repository_factory_selects_postgres_when_database_url_set():
    settings.database_url = "postgres://demo:demo@ep-test.aws.neon.tech/neondb?sslmode=require"
    repo = get_meal_repository()
    assert isinstance(repo, PostgresMealRepository)
    assert repo._database_url.startswith("postgresql://")

    health = client.get("/health").json()
    assert health["storage"] == "postgres"

    settings.database_url = ""
    assert isinstance(get_meal_repository(), SQLiteMealRepository)


def test_gemini_fallback_recovers_from_503_on_primary_model():
    settings.gemini_api_key = "test-key"
    settings.gemini_model = "gemini-primary-test"
    settings.gemini_fallback_models = "gemini-backup-test"

    called_urls: list[str] = []

    async def fake_post(self, url, **kwargs):
        called_urls.append(url)
        req = httpx.Request("POST", url)
        if "gemini-primary-test" in url:
            return httpx.Response(503, request=req)
        return httpx.Response(
            200,
            request=req,
            json={"candidates": [{"content": {"parts": [{"text": '{"dish_name":"Test"}'}]}}]},
        )

    with patch.object(httpx.AsyncClient, "post", new=fake_post):
        result = asyncio.run(_call_gemini([{"text": "dos churros"}]))

    assert result["dish_name"] == "Test"
    assert len(called_urls) == 2
    assert "gemini-primary-test" in called_urls[0]
    assert "gemini-backup-test" in called_urls[1]


def test_analyze_text_rejects_non_food_input_without_hallucinating():
    non_food_payload = {
        "is_food": False,
        "message": "Esto no parece una comida. Caminar 10.000 pasos ayuda a la glucosa, pero no se registra como alimento.",
    }
    with patch(
        "app.services.gemini_nutrition._call_gemini",
        new=AsyncMock(return_value=non_food_payload),
    ):
        resp = client.post(
            "/api/v1/meals/analyze",
            json={"description": "he dado 10000 pasos afecta en algo?"},
        )
    assert resp.status_code == 400
    assert "no parece una comida" in resp.json()["detail"].lower()


def test_expired_session_cookie_is_rejected():
    settings.invite_code = "EXP-TEST"
    expired_token = build_user_session_cookie(1, "susana", ttl_seconds=-10)
    assert parse_user_session_cookie(expired_token) is None

    valid_token = build_user_session_cookie(1, "susana", ttl_seconds=3600)
    assert parse_user_session_cookie(valid_token) == (1, "susana")

    client.cookies.set(SESSION_COOKIE_NAME, expired_token)
    assert client.get("/api/v1/summary").status_code == 401


def test_login_rate_limit_blocks_xff_spoofing_and_distributed_ip_brute_force():
    settings.invite_code = "SECRET-INV"
    client.post(
        "/api/v1/auth/register",
        json={"username": "susana", "pin": "482910", "invite_code": "SECRET-INV"},
    )
    client.post("/api/v1/auth/logout")

    # Attacker rotates spoofed leftmost X-Forwarded-For IP on every request
    for i in range(LOGIN_MAX_ATTEMPTS):
        resp = client.post(
            "/api/v1/auth/login",
            json={"username": "susana", "pin": "000000"},
            headers={"X-Forwarded-For": f"198.51.100.{i + 1}, 203.0.113.10"},
        )
        assert resp.status_code == 401

    # Even with a brand new IP, per-username rate limit still blocks brute force
    blocked = client.post(
        "/api/v1/auth/login",
        json={"username": "susana", "pin": "482910"},
        headers={"X-Forwarded-For": "198.51.100.99"},
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_analyze_photo_rejects_spoofed_content_type_invalid_magic_bytes():
    resp = client.post(
        "/api/v1/meals/analyze-photo",
        files={"photo": ("fake.jpg", b"<html><script>alert(1)</script></html>", "image/jpeg")},
    )
    assert resp.status_code == 400
    assert "no corresponde" in resp.json()["detail"].lower()


def test_gemini_502_does_not_leak_internal_exception_details():
    with patch(
        "app.main.analyze_meal_text",
        new=AsyncMock(side_effect=httpx.ConnectError("secret-internal-host.local:8443 refused")),
    ):
        resp = client.post(
            "/api/v1/meals/analyze",
            json={"description": "ensalada mixta"},
        )
    assert resp.status_code == 502
    assert "secret-internal-host" not in resp.json()["detail"]


def _extract_pdf_text_streams(pdf_bytes: bytes) -> str:
    """Decompress FlateDecode streams in a generated PDF to inspect rendered text."""
    import re
    import zlib

    chunks: list[str] = []
    for match in re.finditer(rb"stream\n(.*?)\nendstream", pdf_bytes, flags=re.DOTALL):
        decompressed = zlib.decompress(match.group(1))
        chunks.append(decompressed.decode("cp1252", errors="ignore"))
    return "\n".join(chunks)


def test_pdf_report_export_includes_meals_ingredients_and_spanish_accents():
    client.post(
        "/api/v1/meals",
        json={
            "name": "3 tortillas de trigo 100% integrales",
            "grams": 180,
            "carbs_g": 84.0,
            "fiber_g": 12.0,
            "protein_g": 15.0,
            "fat_g": 12.0,
            "calories": 510,
            "glycemic_index": 58,
            "source": "ai_text",
            "eaten_date": "2026-12-22",
            "alert_message": "Supera el límite de hidratos por comida.",
            "advice": "Prueba con 1 tortilla integral y añade proteína y verdura.",
            "ingredients": [
                {
                    "name": "Tortilla de trigo integral (3 uds)",
                    "grams": 180,
                    "carbs_g": 84.0,
                    "fiber_g": 12.0,
                    "glycemic_index": 58,
                }
            ],
        },
    )
    client.post(
        "/api/v1/meals",
        json={
            "name": "Salmón a la plancha con brócoli",
            "grams": 280,
            "carbs_g": 9.0,
            "fiber_g": 4.0,
            "protein_g": 34.0,
            "fat_g": 16.0,
            "calories": 340,
            "glycemic_index": 25,
            "source": "ai_photo",
            "eaten_date": "2026-12-21",
        },
    )

    resp = client.get("/api/v1/reports/pdf?start_date=2026-12-21&end_date=2026-12-22")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["cache-control"] == "no-store"
    assert "dieta-local-2026-12-21_a_2026-12-22.pdf" in resp.headers["content-disposition"]
    assert resp.content.startswith(b"%PDF-1.4\n")
    assert resp.content.rstrip().endswith(b"%%EOF")

    pdf_text = _extract_pdf_text_streams(resp.content)
    assert "Informe Nutricional y de Glucemia" in pdf_text
    assert "3 tortillas de trigo 100% integrales" in pdf_text
    assert "Tortilla de trigo integral" in pdf_text
    assert "180 g" in pdf_text
    assert "Salmón a la plancha con brócoli" in pdf_text
    assert "Prueba con 1 tortilla integral" in pdf_text
    assert "Página 1 de" in pdf_text


def test_pdf_report_validates_date_range_and_isolates_users():
    bad_order = client.get("/api/v1/reports/pdf?start_date=2026-12-22&end_date=2026-12-20")
    assert bad_order.status_code == 400

    too_wide = client.get("/api/v1/reports/pdf?start_date=2026-01-01&end_date=2026-12-31")
    assert too_wide.status_code == 400

    # Multi-user isolation (OWASP API1 BOLA)
    settings.invite_code = "PDF-INVITE"
    assert client.get("/api/v1/reports/pdf").status_code == 401

    client.post(
        "/api/v1/auth/register",
        json={"username": "susana", "pin": "1111", "invite_code": "PDF-INVITE"},
    )
    client.post(
        "/api/v1/meals",
        json={
            "name": "Cena privada de Susana",
            "grams": 200,
            "carbs_g": 20.0,
            "calories": 280,
            "eaten_date": "2026-12-22",
        },
    )
    client.post("/api/v1/auth/logout")

    client.post(
        "/api/v1/auth/register",
        json={"username": "eliezer", "pin": "2222", "invite_code": "PDF-INVITE"},
    )
    client.post(
        "/api/v1/meals",
        json={
            "name": "Comida privada de Eliezer",
            "grams": 220,
            "carbs_g": 30.0,
            "calories": 350,
            "eaten_date": "2026-12-22",
        },
    )

    resp = client.get("/api/v1/reports/pdf?start_date=2026-12-22&end_date=2026-12-22")
    assert resp.status_code == 200
    assert "dieta-eliezer-2026-12-22.pdf" in resp.headers["content-disposition"]
    pdf_text = _extract_pdf_text_streams(resp.content)
    assert "Comida privada de Eliezer" in pdf_text
    assert "Cena privada de Susana" not in pdf_text


def test_gemini_reconciles_totals_from_ingredients_and_fixes_eu_fiber_convention():
    """Verify dish grams, macros, kcal, weighted GI, and fiber<=carbs are deterministically reconciled."""
    raw_gemini = {
        "is_food": True,
        "dish_name": "Bol de avena con chocolate 85%",
        "grams": 999,  # Wrong total reported by LLM
        "carbs_g": 10.0,  # Wrong total
        "fiber_g": 1.0,
        "protein_g": 2.0,
        "fat_g": 1.0,
        "calories": 999,  # Wrong calories
        "glycemic_index": 70,  # Wrong GI
        "advice": "Buen desayuno.",
        "ingredients": [
            {
                "name": "Avena integral",
                "grams": 30,
                "carbs_g": 20.0,
                "fiber_g": 3.0,
                "protein_g": 4.0,
                "fat_g": 2.0,
                "calories": 108,
                "glycemic_index": 40,
            },
            {
                "name": "Yogur natural",
                "grams": 125,
                "carbs_g": 5.0,
                "fiber_g": 0.0,
                "protein_g": 5.0,
                "fat_g": 4.0,
                "calories": 76,
                "glycemic_index": 20,
            },
            {
                "name": "Chocolate negro 85%",
                "grams": 10,
                # EU-style bug: LLM gave net carbs (1.5) < fiber (2.0)
                "carbs_g": 1.5,
                "fiber_g": 2.0,
                "protein_g": 1.0,
                "fat_g": 4.5,
                "calories": 55,
                "glycemic_index": 25,
            },
        ],
    }

    result = _build_analysis_response(raw_gemini, remaining_daily_carbs_g=100.0, source="ai_text")
    # Grams = 30 + 125 + 10 = 165
    assert result.grams == 165.0
    # Chocolate carbs fixed from 1.5 -> 3.5 (1.5 + 2.0) so fiber <= carbs
    assert result.ingredients[2].carbs_g == 3.5
    assert result.ingredients[2].fiber_g == 2.0
    # Total carbs = 20 + 5 + 3.5 = 28.5, fiber = 5.0, net = 23.5
    assert result.carbs_g == 28.5
    assert result.fiber_g == 5.0
    assert result.net_carbs_g == 23.5
    # Protein = 10.0, Fat = 10.5, Calories = 108 + 76 + 55 = 239.0
    assert result.protein_g == 10.0
    assert result.fat_g == 10.5
    assert result.calories == 239.0
    # Weighted GI: (17*40 + 5*20 + 1.5*25) / 23.5 = 34.8
    assert 34.0 <= result.glycemic_index <= 35.5


def test_patch_meal_weights_recalculates_macros_and_enforces_bola():
    created = client.post(
        "/api/v1/meals",
        json={
            "name": "Kebab casero de pollo",
            "grams": 370,
            "carbs_g": 45.0,
            "fiber_g": 8.0,
            "protein_g": 56.0,
            "fat_g": 16.0,
            "calories": 540,
            "glycemic_index": 50,
            "source": "ai_text",
            "ingredients": [
                {
                    "name": "Pollo a la plancha",
                    "grams": 250,
                    "carbs_g": 0.0,
                    "fiber_g": 0.0,
                    "protein_g": 50.0,
                    "fat_g": 10.0,
                    "calories": 300,
                    "glycemic_index": 0,
                },
                {
                    "name": "Tortillas integrales",
                    "grams": 120,
                    "carbs_g": 45.0,
                    "fiber_g": 8.0,
                    "protein_g": 6.0,
                    "fat_g": 6.0,
                    "calories": 240,
                    "glycemic_index": 50,
                },
            ],
        },
    ).json()

    # User lowers chicken from 250g -> 125g (half) and keeps tortillas at 120g
    patched = client.patch(
        f"/api/v1/meals/{created['id']}",
        json={"ingredient_grams": [125, 120]},
    )
    assert patched.status_code == 200
    meal = patched.json()
    assert meal["grams"] == 245.0
    assert meal["protein_g"] == 31.0  # 25 + 6
    assert meal["fat_g"] == 11.0      # 5 + 6
    assert meal["calories"] == 390.0  # 150 + 240
    assert meal["carbs_g"] == 45.0
    assert meal["ingredients"][0]["grams"] == 125.0
    assert meal["ingredients"][0]["calories"] == 150.0

    # BOLA check: another user cannot patch someone else's meal
    settings.invite_code = "PATCH-INV"
    client.post(
        "/api/v1/auth/register",
        json={"username": "susana", "pin": "1111", "invite_code": "PATCH-INV"},
    )
    susana_meal = client.post(
        "/api/v1/meals",
        json={"name": "Cena", "grams": 200, "carbs_g": 20.0, "calories": 300},
    ).json()
    client.post("/api/v1/auth/logout")
    client.post(
        "/api/v1/auth/register",
        json={"username": "other", "pin": "2222", "invite_code": "PATCH-INV"},
    )
    forbidden = client.patch(f"/api/v1/meals/{susana_meal['id']}", json={"grams": 100})
    assert forbidden.status_code == 404
