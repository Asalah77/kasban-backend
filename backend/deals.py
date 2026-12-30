from fastapi import APIRouter, HTTPException, Header
import httpx
import os
import re
import json
import time
import statistics
from pathlib import Path

router = APIRouter()
API = "https://arkhasfeen.com/api/v1"
ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data" / "daily-deals.json"

# Keep the daily search budget comfortably below the provider's documented limits.
SEARCH_TERMS = [
    "iPhone",
    "Samsung mobile",
    "Samsung TV",
    "laptop",
    "washing machine",
    "refrigerator",
    "dishwasher",
    "air fryer",
    "monitor",
    "headphones",
    "microwave",
    "vacuum cleaner",
]

def extract_products(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("products", "results", "items", "data"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []

def valid_offers(product):
    raw = product.get("offers") or []
    if not isinstance(raw, list):
        raw = []
    if not raw and isinstance(product.get("cheapest_in_stock"), dict):
        raw = [product["cheapest_in_stock"]]
    offers = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            price = float(item.get("price_egp"))
        except (TypeError, ValueError):
            continue
        if price <= 0 or item.get("in_stock") is False:
            continue
        store = item.get("store") or "متجر"
        key = (str(item.get("store_id") or store).lower(), price)
        if key in seen:
            continue
        seen.add(key)
        offers.append({
            "store": store,
            "store_id": item.get("store_id"),
            "price_egp": price,
            "in_stock": item.get("in_stock", True),
            "link": item.get("link"),
            "checked_at": item.get("checked_at")
        })
    return sorted(offers, key=lambda x: x["price_egp"])

def deal_for(product):
    offers = valid_offers(product)
    # Require at least 3 distinct store offers before calling a price a deal.
    if len(offers) < 3:
        return None
    prices = [x["price_egp"] for x in offers]
    median_price = statistics.median(prices)
    lowest = offers[0]
    if median_price <= 0:
        return None
    discount = (median_price - lowest["price_egp"]) / median_price * 100
    if discount < 8:
        return None
    name = product.get("name") or product.get("title") or product.get("product_name")
    if not name:
        return None
    return {
        "name": name,
        "model_code": product.get("model_code"),
        "image": product.get("image") or product.get("image_url"),
        "price_egp": lowest["price_egp"],
        "usual_price_egp": round(median_price, 2),
        "discount_percent": round(discount, 1),
        "saving_egp": round(median_price - lowest["price_egp"], 2),
        "store": lowest["store"],
        "link": lowest.get("link"),
        "offers_count": len(offers),
        "offers": offers,
        "price_basis": "median_of_current_available_store_offers",
        "verdict": "لقطة يا باشا" if discount >= 15 else "اشتري وإنت مطمّن",
        "source": "Arkhas Feen API",
    }

async def build_snapshot():
    headers = {
        "Accept": "application/json",
        "User-Agent": "KASBAN-price-comparison/1.0 (daily deals)"
    }
    all_products = {}
    errors = []
    async with httpx.AsyncClient(timeout=25, headers=headers, follow_redirects=True) as client:
        for term in SEARCH_TERMS:
            try:
                response = await client.get(API + "/search", params={"q": term, "limit": 10})
                if response.status_code == 429:
                    raise HTTPException(429, "مصدر الأسعار وصل للحد المسموح للطلبات. هنحاول في التحديث القادم.")
                if response.status_code != 200:
                    errors.append({"term": term, "status": response.status_code})
                    continue
                payload = response.json()
                for product in extract_products(payload):
                    key = str(product.get("model_code") or product.get("name") or product.get("title") or "").strip().lower()
                    if key:
                        all_products[key] = product
            except HTTPException:
                raise
            except Exception as exc:
                errors.append({"term": term, "error": str(exc)[:160]})

    deals = []
    for product in all_products.values():
        item = deal_for(product)
        if item:
            deals.append(item)

    deals.sort(key=lambda x: (-x["discount_percent"], x["price_egp"]))
    now = int(time.time())
    return {
        "brand": "KASBAN",
        "source": "Arkhas Feen API",
        "source_url": "https://arkhasfeen.com",
        "updated_at": now,
        "updated_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "count": min(len(deals), 30),
        "method": "أفضل سعر متاح مقارنة بوسيط الأسعار الحالية من 3 متاجر أو أكثر",
        "history_note": "هذا تقييم مقارنة بين أسعار المتاجر المتاحة الآن، وليس سجل سعر تاريخي لمدة 30 يومًا.",
        "deals": deals[:30],
        "search_terms_checked": SEARCH_TERMS,
        "partial_errors": errors[:5]
    }

def cron_authorized(secret_header):
    secret = os.getenv("KASBAN_DEALS_CRON_SECRET", "")
    return bool(secret) and secret_header == secret

@router.get("/api/deals")
async def daily_deals():
    if not SNAPSHOT.exists():
        raise HTTPException(503, "لسه مفيش لقطة يومية محفوظة. شغّل أول تحديث من GitHub Actions.")
    try:
        payload = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except Exception:
        raise HTTPException(503, "ملف العروض اليومية غير صالح؛ شغّل التحديث مرة أخرى.")
    return payload

@router.post("/api/deals/build")
async def build_deals(x_kasban_cron_secret: str = Header(default="")):
    if not cron_authorized(x_kasban_cron_secret):
        raise HTTPException(401, "غير مصرح بتحديث العروض.")
    return await build_snapshot()
