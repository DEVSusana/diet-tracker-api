"""FastAPI entrypoint for the prediabetes diet tracker microservice."""

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
import re

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
import httpx

from app.config import settings
from app.database import get_meal_repository
from app.models import (
    BarcodeProduct,
    DailySummary,
    MealAnalysisResponse,
    MealAnalyzeRequest,
    MealCreate,
    MealResponse,
)
from app.repositories import MealRepository
from app.services.gemini_nutrition import (
    GeminiNotConfiguredError,
    analyze_meal_photo,
    analyze_meal_text,
)
from app.services.openfoodfacts import fetch_product_by_barcode

STATIC_DIR = Path(__file__).parent / "static"
BARCODE_PATTERN = re.compile(r"^\d{8,14}$")
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB upload cap (OWASP API4)

PWA_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize repository schema on startup."""
    get_meal_repository().init()
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next) -> Response:
    """Attach standard HTTP security headers (OWASP hardening)."""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi.json")):
        response.headers["Content-Security-Policy"] = PWA_CSP
    return response


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def serve_pwa() -> FileResponse:
    """Serve the lightweight mobile PWA."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/sw.js", include_in_schema=False)
def serve_service_worker() -> FileResponse:
    """Serve the PWA Service Worker at root scope."""
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )


@app.get("/health", tags=["ops"])
def health_check() -> dict[str, str]:
    """Liveness and readiness probe endpoint for Kubernetes."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
    }


@app.post("/api/v1/meals/analyze", response_model=MealAnalysisResponse, tags=["ai"])
async def analyze_meal_from_text(
    payload: MealAnalyzeRequest,
    repo: MealRepository = Depends(get_meal_repository),
) -> MealAnalysisResponse:
    """Estimate nutrition and glucose-spike alert from natural-language text via Gemini."""
    summary = repo.get_daily_summary(date.today())
    try:
        return await analyze_meal_text(
            description=payload.description,
            remaining_daily_carbs_g=summary.remaining_carbs_g,
        )
    except GeminiNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Error al analizar con Gemini: {exc}") from exc


@app.post("/api/v1/meals/analyze-photo", response_model=MealAnalysisResponse, tags=["ai"])
async def analyze_meal_from_photo(
    photo: UploadFile = File(...),
    note: str = Form(default=""),
    repo: MealRepository = Depends(get_meal_repository),
) -> MealAnalysisResponse:
    """Estimate nutrition and glucose-spike alert from a food photo via Gemini Vision."""
    if photo.content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400,
            detail="Formato no permitido. Usa una imagen JPEG, PNG o WebP.",
        )

    image_bytes = await photo.read(MAX_IMAGE_BYTES + 1)
    if not image_bytes:
        raise HTTPException(status_code=400, detail="La imagen está vacía.")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="La imagen supera el límite de 5 MB.")

    summary = repo.get_daily_summary(date.today())
    try:
        return await analyze_meal_photo(
            image_bytes=image_bytes,
            mime_type=photo.content_type,
            note=note[:200],
            remaining_daily_carbs_g=summary.remaining_carbs_g,
        )
    except GeminiNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"Error al analizar la foto: {exc}") from exc


@app.post("/api/v1/meals", response_model=MealResponse, status_code=201, tags=["meals"])
def log_meal(
    meal: MealCreate,
    repo: MealRepository = Depends(get_meal_repository),
) -> MealResponse:
    """Log a meal and return its calculated net carbs, glycemic load, and traffic light."""
    return repo.create_meal(meal)


@app.get("/api/v1/meals", response_model=list[MealResponse], tags=["meals"])
def get_meals(
    target_date: date = Query(default_factory=date.today),
    repo: MealRepository = Depends(get_meal_repository),
) -> list[MealResponse]:
    """List meals for a given date (defaults to today)."""
    return repo.list_meals(target_date)


@app.delete("/api/v1/meals/{meal_id}", status_code=204, tags=["meals"])
def remove_meal(
    meal_id: int,
    repo: MealRepository = Depends(get_meal_repository),
) -> None:
    """Delete a logged meal by ID."""
    if not repo.delete_meal(meal_id):
        raise HTTPException(status_code=404, detail="Meal not found")


@app.get("/api/v1/summary", response_model=DailySummary, tags=["meals"])
def daily_summary(
    target_date: date = Query(default_factory=date.today),
    repo: MealRepository = Depends(get_meal_repository),
) -> DailySummary:
    """Return daily totals and prediabetes traffic-light alert status."""
    return repo.get_daily_summary(target_date)


@app.get("/api/v1/barcode/{barcode}", response_model=BarcodeProduct, tags=["integrations"])
async def lookup_barcode(barcode: str) -> BarcodeProduct:
    """Look up a packaged food product in Open Food Facts by numeric EAN/UPC barcode."""
    if not BARCODE_PATTERN.match(barcode):
        raise HTTPException(status_code=400, detail="Barcode must be 8 to 14 digits")

    product = await fetch_product_by_barcode(barcode)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found in Open Food Facts")
    return product
