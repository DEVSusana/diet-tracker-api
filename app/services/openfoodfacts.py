"""Client for Open Food Facts v2 API (free, no API key required)."""

import httpx

from app.config import settings
from app.models import BarcodeProduct

OFF_PRODUCT_URL = "https://world.openfoodfacts.org/api/v2/product/{barcode}.json"


async def fetch_product_by_barcode(barcode: str) -> BarcodeProduct | None:
    """Query Open Food Facts for a barcode and normalize nutrients per 100g."""
    headers = {"User-Agent": settings.openfoodfacts_user_agent}
    params = {"fields": "product_name,nutriments"}
    url = OFF_PRODUCT_URL.format(barcode=barcode)

    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await client.get(url, headers=headers, params=params)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        payload = response.json()

    if payload.get("status") != 1 or not payload.get("product"):
        return None

    product = payload["product"]
    nutriments = product.get("nutriments", {})

    return BarcodeProduct(
        barcode=barcode,
        product_name=product.get("product_name") or "Producto sin nombre",
        carbs_per_100g=float(nutriments.get("carbohydrates_100g") or 0.0),
        fiber_per_100g=float(nutriments.get("fiber_100g") or 0.0),
        sugars_per_100g=float(nutriments.get("sugars_100g") or 0.0),
        protein_per_100g=float(nutriments.get("proteins_100g") or 0.0),
        fat_per_100g=float(nutriments.get("fat_100g") or 0.0),
        calories_per_100g=float(nutriments.get("energy-kcal_100g") or 0.0),
    )
