"""FastAPI entrypoint for the prediabetes diet tracker microservice."""

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
import re

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field

from app.auth import (
    SESSION_COOKIE_NAME,
    build_session_token,
    get_client_ip,
    is_https_request,
    is_pin_required,
    is_request_authenticated,
    login_rate_limiter,
    verify_pin,
)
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


AUTH_PUBLIC_PATHS = {
    "/api/v1/auth/status",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
}
PROTECTED_DOC_PATHS = {"/docs", "/redoc", "/openapi.json"}


class PinLoginRequest(BaseModel):
    """Payload for PIN unlock."""

    pin: str = Field(..., min_length=1, max_length=64)


@app.middleware("http")
async def add_security_headers_and_auth(request: Request, call_next) -> Response:
    """Enforce optional PIN auth on /api/v1/* and OpenAPI docs, and attach OWASP headers."""
    path = request.url.path
    is_protected_api = path.startswith("/api/v1/") and path not in AUTH_PUBLIC_PATHS
    is_protected_docs = path in PROTECTED_DOC_PATHS
    if (is_protected_api or is_protected_docs) and not is_request_authenticated(request):
        response: Response = JSONResponse(
            status_code=401,
            content={"detail": "PIN de acceso requerido."},
        )
    else:
        response = await call_next(request)

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if not path.startswith(("/docs", "/redoc", "/openapi.json")):
        response.headers["Content-Security-Policy"] = PWA_CSP
    return response


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def serve_pwa() -> FileResponse:
    """Serve the lightweight mobile PWA."""
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/sw.js", include_in_schema=False)
def serve_service_worker() -> FileResponse:
    """Serve the PWA Service Worker at root scope."""
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache",
        },
    )


@app.get("/health", tags=["ops"])
def health_check() -> dict[str, str]:
    """Liveness and readiness probe endpoint for Kubernetes and cloud hosts."""
    storage = (
        "postgres"
        if settings.database_url.strip().startswith(("postgres://", "postgresql://"))
        else "sqlite"
    )
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "storage": storage,
    }


@app.get("/api/v1/auth/status", tags=["auth"])
def auth_status(request: Request) -> dict[str, bool]:
    """Tell the PWA whether PIN protection is enabled and if the session is unlocked."""
    return {
        "pin_required": is_pin_required(),
        "authenticated": is_request_authenticated(request),
    }


@app.post("/api/v1/auth/login", tags=["auth"])
def auth_login(payload: PinLoginRequest, request: Request, response: Response) -> dict[str, bool]:
    """Validate personal PIN with brute-force rate limiting and set an HttpOnly cookie."""
    if not is_pin_required():
        return {"authenticated": True}

    client_ip = get_client_ip(request)
    retry_after = login_rate_limiter.retry_after_seconds(client_ip)
    if retry_after > 0:
        raise HTTPException(
            status_code=429,
            detail=f"Demasiados intentos fallidos. Espera {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )

    if not verify_pin(payload.pin):
        login_rate_limiter.record_failure(client_ip)
        raise HTTPException(status_code=401, detail="PIN incorrecto.")

    login_rate_limiter.reset(client_ip)
    token = build_session_token(settings.app_access_pin.strip())
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.session_cookie_max_age_days * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
    )
    return {"authenticated": True}


@app.post("/api/v1/auth/logout", tags=["auth"])
def auth_logout(response: Response) -> dict[str, bool]:
    """Clear the session cookie to lock the app."""
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"authenticated": False}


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
