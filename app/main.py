"""FastAPI entrypoint for the multi-user prediabetes & diet tracker microservice."""

from contextlib import asynccontextmanager
from datetime import date
import logging
from pathlib import Path
import re

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
import httpx

from app.auth import (
    SESSION_COOKIE_NAME,
    build_user_session_cookie,
    get_client_ip,
    get_session_user,
    hash_pin,
    is_auth_required,
    is_https_request,
    login_rate_limiter,
    verify_invite_code,
    verify_pin_hash,
)
from app.config import settings
from app.database import get_meal_repository
from app.models import (
    BarcodeProduct,
    DailySummary,
    GoalSuggestRequest,
    GoalSuggestResponse,
    MealAnalysisResponse,
    MealAnalyzeRequest,
    MealCreate,
    MealResponse,
    MealWeightUpdate,
    UserGoals,
    UserLoginRequest,
    UserProfile,
    UserRegisterRequest,
)
from app.repositories import MealRepository
from app.services.gemini_nutrition import (
    GeminiNotConfiguredError,
    NotFoodInputError,
    analyze_meal_photo,
    analyze_meal_text,
    suggest_goals_from_profile,
)
from app.services.openfoodfacts import fetch_product_by_barcode
from app.services.pdf_report import generate_diet_report_pdf

STATIC_DIR = Path(__file__).parent / "static"
BARCODE_PATTERN = re.compile(r"^\d{8,14}$")
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB upload cap (OWASP API4)
MAX_REPORT_DAYS = 90  # Maximum PDF export span (OWASP API4)
logger = logging.getLogger(__name__)


def _has_valid_image_magic_bytes(data: bytes, content_type: str) -> bool:
    """Verify binary file signature matches the declared image MIME type."""
    if content_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False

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

AUTH_PUBLIC_PATHS = {
    "/api/v1/auth/status",
    "/api/v1/auth/register",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
}
PROTECTED_DOC_PATHS = {"/docs", "/redoc", "/openapi.json"}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize repository schema and migrations on startup."""
    get_meal_repository().init()
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
)


def _set_session_cookie(response: Response, request: Request, user: UserProfile) -> None:
    token = build_user_session_cookie(user.id, user.username)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.session_cookie_max_age_days * 86400,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
    )


def get_current_user(
    request: Request,
    repo: MealRepository = Depends(get_meal_repository),
) -> UserProfile:
    """Resolve the active authenticated user (or 'local' when auth is disabled in dev)."""
    if not is_auth_required():
        return repo.ensure_local_user()
    session_info = get_session_user(request)
    if session_info is None:
        raise HTTPException(status_code=401, detail="Inicia sesión para acceder.")
    user = repo.get_user_by_id(session_info[0])
    if user is None:
        raise HTTPException(status_code=401, detail="Sesión caducada. Vuelve a iniciar sesión.")
    return user


@app.middleware("http")
async def add_security_headers_and_auth(request: Request, call_next) -> Response:
    """Enforce optional multi-user auth on /api/v1/* and OpenAPI docs, and attach OWASP headers."""
    path = request.url.path
    is_protected_api = path.startswith("/api/v1/") and path not in AUTH_PUBLIC_PATHS
    is_protected_docs = path in PROTECTED_DOC_PATHS
    if is_auth_required() and (is_protected_api or is_protected_docs) and get_session_user(request) is None:
        response: Response = JSONResponse(
            status_code=401,
            content={"detail": "Inicia sesión para acceder."},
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
def auth_status(
    request: Request,
    repo: MealRepository = Depends(get_meal_repository),
) -> dict[str, object]:
    """Tell the PWA whether multi-user auth is enabled and who is signed in."""
    auth_req = is_auth_required()
    if not auth_req:
        local = repo.ensure_local_user()
        return {
            "auth_required": False,
            "authenticated": True,
            "username": local.username,
            "health_profile": local.goals.health_profile,
            "has_users": True,
        }
    session_info = get_session_user(request)
    user = repo.get_user_by_id(session_info[0]) if session_info else None
    return {
        "auth_required": True,
        "authenticated": user is not None,
        "username": user.username if user else None,
        "health_profile": user.goals.health_profile if user else None,
        "has_users": repo.count_users() > 0,
    }


@app.post("/api/v1/auth/register", response_model=UserProfile, status_code=201, tags=["auth"])
def auth_register(
    payload: UserRegisterRequest,
    request: Request,
    response: Response,
    repo: MealRepository = Depends(get_meal_repository),
) -> UserProfile:
    """Create a private user account protected by an invite code."""
    ip_key = f"ip:{get_client_ip(request)}"
    retry_after = login_rate_limiter.retry_after_seconds(ip_key)
    if retry_after > 0:
        raise HTTPException(
            status_code=429,
            detail=f"Demasiados intentos fallidos. Espera {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )

    if is_auth_required() and not verify_invite_code(payload.invite_code):
        login_rate_limiter.record_failure(ip_key)
        raise HTTPException(status_code=403, detail="Código de invitación incorrecto.")

    clean_username = payload.username.strip().lower()
    if repo.get_user_auth_by_username(clean_username) is not None:
        raise HTTPException(status_code=409, detail="Ese nombre de usuario ya existe.")

    user = repo.create_user(clean_username, hash_pin(payload.pin))
    login_rate_limiter.reset(ip_key)
    _set_session_cookie(response, request, user)
    return user


@app.post("/api/v1/auth/login", response_model=UserProfile, tags=["auth"])
def auth_login(
    payload: UserLoginRequest,
    request: Request,
    response: Response,
    repo: MealRepository = Depends(get_meal_repository),
) -> UserProfile:
    """Authenticate an existing user with username + PIN and set an HttpOnly cookie."""
    ip_key = f"ip:{get_client_ip(request)}"
    user_key = f"user:{payload.username.strip().lower()}"
    retry_after = max(
        login_rate_limiter.retry_after_seconds(ip_key),
        login_rate_limiter.retry_after_seconds(user_key),
    )
    if retry_after > 0:
        raise HTTPException(
            status_code=429,
            detail=f"Demasiados intentos fallidos. Espera {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )

    record = repo.get_user_auth_by_username(payload.username)
    if record is None or not verify_pin_hash(payload.pin, record[1]):
        login_rate_limiter.record_failure(ip_key)
        login_rate_limiter.record_failure(user_key)
        raise HTTPException(status_code=401, detail="Usuario o PIN incorrectos.")

    user = record[0]
    login_rate_limiter.reset(ip_key)
    login_rate_limiter.reset(user_key)
    _set_session_cookie(response, request, user)
    return user


@app.post("/api/v1/auth/logout", tags=["auth"])
def auth_logout(response: Response) -> dict[str, bool]:
    """Clear the session cookie."""
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"authenticated": False}


@app.get("/api/v1/profile/goals", response_model=UserProfile, tags=["profile"])
def get_profile_goals(current_user: UserProfile = Depends(get_current_user)) -> UserProfile:
    """Return the authenticated user's personalized nutrition targets."""
    return current_user


@app.put("/api/v1/profile/goals", response_model=UserProfile, tags=["profile"])
def update_profile_goals(
    goals: UserGoals,
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> UserProfile:
    """Persist personalized daily calorie, macro, and glycemic targets for the active user."""
    return repo.update_user_goals(current_user.id, goals)


@app.post("/api/v1/profile/suggest-goals", response_model=GoalSuggestResponse, tags=["profile"])
async def suggest_profile_goals(
    payload: GoalSuggestRequest,
    _current_user: UserProfile = Depends(get_current_user),
) -> GoalSuggestResponse:
    """Ask Gemini to propose personalized daily goals from a natural-language user profile."""
    try:
        return await suggest_goals_from_profile(payload.profile_description)
    except GeminiNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Gemini goal suggestion failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="No se pudieron calcular los objetivos con el servicio de IA. Inténtalo de nuevo.",
        ) from exc


@app.post("/api/v1/meals/analyze", response_model=MealAnalysisResponse, tags=["ai"])
async def analyze_meal_from_text(
    payload: MealAnalyzeRequest,
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> MealAnalysisResponse:
    """Estimate nutrition and glucose-spike alert from natural-language text via Gemini."""
    summary = repo.get_daily_summary(current_user.id, date.today())
    try:
        return await analyze_meal_text(
            description=payload.description,
            remaining_daily_carbs_g=summary.remaining_carbs_g,
            meal_carb_limit_g=current_user.goals.meal_carb_limit_g,
            health_profile=current_user.goals.health_profile,
        )
    except GeminiNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except NotFoodInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Gemini text analysis failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="No se pudo analizar la comida con el servicio de IA. Inténtalo de nuevo.",
        ) from exc


@app.post("/api/v1/meals/analyze-photo", response_model=MealAnalysisResponse, tags=["ai"])
async def analyze_meal_from_photo(
    photo: UploadFile = File(...),
    note: str = Form(default=""),
    current_user: UserProfile = Depends(get_current_user),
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
    if not _has_valid_image_magic_bytes(image_bytes, photo.content_type):
        raise HTTPException(
            status_code=400,
            detail="El contenido del archivo no corresponde a una imagen JPEG, PNG o WebP válida.",
        )

    summary = repo.get_daily_summary(current_user.id, date.today())
    try:
        return await analyze_meal_photo(
            image_bytes=image_bytes,
            mime_type=photo.content_type,
            note=note[:200],
            remaining_daily_carbs_g=summary.remaining_carbs_g,
            meal_carb_limit_g=current_user.goals.meal_carb_limit_g,
            health_profile=current_user.goals.health_profile,
        )
    except GeminiNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except NotFoodInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Gemini photo analysis failed: %s", exc)
        raise HTTPException(
            status_code=502,
            detail="No se pudo analizar la foto con el servicio de IA. Inténtalo de nuevo.",
        ) from exc


@app.post("/api/v1/meals", response_model=MealResponse, status_code=201, tags=["meals"])
def log_meal(
    meal: MealCreate,
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> MealResponse:
    """Log a meal scoped to the authenticated user."""
    return repo.create_meal(current_user.id, meal)


@app.get("/api/v1/meals", response_model=list[MealResponse], tags=["meals"])
def get_meals(
    target_date: date = Query(default_factory=date.today),
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> list[MealResponse]:
    """List meals for the authenticated user on a given date (defaults to today)."""
    return repo.list_meals(current_user.id, target_date)


@app.patch("/api/v1/meals/{meal_id}", response_model=MealResponse, tags=["meals"])
def update_meal_weights(
    meal_id: int,
    payload: MealWeightUpdate,
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> MealResponse:
    """Adjust ingredient or total weights of a logged meal owned by the current user (OWASP API1)."""
    try:
        updated = repo.update_meal_weights(
            current_user.id,
            meal_id,
            grams=payload.grams,
            ingredient_grams=payload.ingredient_grams,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Meal not found")
    return updated


@app.delete("/api/v1/meals/{meal_id}", status_code=204, tags=["meals"])
def remove_meal(
    meal_id: int,
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> None:
    """Delete a logged meal by ID only if owned by the authenticated user (OWASP API1)."""
    if not repo.delete_meal(current_user.id, meal_id):
        raise HTTPException(status_code=404, detail="Meal not found")


@app.get("/api/v1/summary", response_model=DailySummary, tags=["meals"])
def daily_summary(
    target_date: date = Query(default_factory=date.today),
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> DailySummary:
    """Return daily totals for the authenticated user against their personal goals."""
    return repo.get_daily_summary(current_user.id, target_date)


@app.get("/api/v1/reports/pdf", tags=["reports"])
def export_diet_report_pdf(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    current_user: UserProfile = Depends(get_current_user),
    repo: MealRepository = Depends(get_meal_repository),
) -> Response:
    """Export a clinical & LLM-friendly PDF report of the user's meals and nutritional breakdown."""
    today = date.today()
    resolved_end = end_date or start_date or today
    resolved_start = start_date or resolved_end

    if resolved_start > resolved_end:
        raise HTTPException(
            status_code=400,
            detail="La fecha de inicio no puede ser posterior a la fecha de fin.",
        )
    if (resolved_end - resolved_start).days > MAX_REPORT_DAYS:
        raise HTTPException(
            status_code=400,
            detail=f"El rango máximo para exportar en PDF es de {MAX_REPORT_DAYS} días.",
        )

    meals = repo.list_meals_range(current_user.id, resolved_start, resolved_end)
    pdf_bytes = generate_diet_report_pdf(
        user=current_user,
        meals=meals,
        start_date=resolved_start,
        end_date=resolved_end,
    )
    safe_user = re.sub(r"[^a-zA-Z0-9_-]", "", current_user.username) or "usuario"
    date_part = (
        resolved_start.isoformat()
        if resolved_start == resolved_end
        else f"{resolved_start.isoformat()}_a_{resolved_end.isoformat()}"
    )
    filename = f"dieta-{safe_user}-{date_part}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/v1/barcode/{barcode}", response_model=BarcodeProduct, tags=["integrations"])
async def lookup_barcode(
    barcode: str,
    _current_user: UserProfile = Depends(get_current_user),
) -> BarcodeProduct:
    """Look up a packaged food product in Open Food Facts by numeric EAN/UPC barcode."""
    if not BARCODE_PATTERN.match(barcode):
        raise HTTPException(status_code=400, detail="Barcode must be 8 to 14 digits")

    product = await fetch_product_by_barcode(barcode)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found in Open Food Facts")
    return product
