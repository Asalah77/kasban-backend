from __future__ import annotations

import asyncio
import re
import unicodedata
from collections import defaultdict
from typing import Any
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, Query

router = APIRouter()
TIMEOUT = httpx.Timeout(12.0, connect=5.0)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; KASBAN Price Comparison; +https://kasban.com)",
    "Accept": "application/json,text/plain,*/*",
}

SHOPIFY_STORES = [
    {"id": "compumarts", "name": "Compumarts", "base": "https://www.compumarts.com"},
    {"id": "dream2000", "name": "Dream 2000", "base": "https://dream2000.com"},
    {"id": "kimo_store", "name": "Kimo Store", "base": "https://kimostore.net"},
]

AUTH_REQUIRED_STORES = [
    {"id": "noon", "name": "Noon", "status": "authorization_required"},
    {"id": "jumia", "name": "Jumia", "status": "authorization_required"},
    {"id": "amazon_eg", "name": "Amazon Egypt", "status": "authorization_required"},
    {"id": "btech", "name": "B.TECH", "status": "authorization_required"},
    {"id": "raya", "name": "Raya Shop", "status": "authorization_required"},
    {"id": "2b", "name": "2B", "status": "authorization_required"},
    {"id": "raneen", "name": "Raneen", "status": "authorization_required"},
    {"id": "hyperone", "name": "Hyper One", "status": "authorization_required"},
]

# Conservative exclusions for phone searches: accessories must not be presented as phones.
ACCESSORY_WORDS = {
    "case", "cover", "charger", "cable", "adapter", "screen", "protector",
    "glass", "holder", "stand", "powerbank", "power", "bank", "earphone",
    "headphone", "earbuds", "flash", "drive", "mouse", "keyboard", "controller",
    "جراب", "كفر", "شاحن", "كابل", "وصلة", "اسكرينة", "سكرينة", "حماية",
    "حامل", "سماعة", "باور", "بنك", "فلاشة",
}
NON_PHONE_WORDS = {"macbook", "ipad", "watch", "laptop", "tablet", "ماكبوك", "ايباد", "ساعة"}

def _price(value: Any):
    try:
        p = float(value)
        return p if p > 0 else None
    except (TypeError, ValueError):
        return None

def _normal(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "").lower()
    value = re.sub(r"[\u064b-\u065f\u0670]", "", value)
    value = value.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    value = re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", value)
    return " ".join(value.split())

def _tokens(value: str) -> set[str]:
    return set(_normal(value).split())

def _is_accessory(title: str, query: str) -> bool:
    q = _tokens(query)
    t = _tokens(title)
    # Apply phone accessory filtering only when the user is searching for a phone.
    phone_query = bool(q & {"iphone", "mobile", "phone", "موبايل", "هاتف", "ايفون"})
    if not phone_query:
        return False
    return bool(t & (ACCESSORY_WORDS | NON_PHONE_WORDS))

def _shopify_products(payload: dict, store: dict) -> list[dict]:
    resources = payload.get("resources", {}) if isinstance(payload, dict) else {}
    results = resources.get("results", {}) if isinstance(resources, dict) else {}
    products = results.get("products", []) if isinstance(results, dict) else []
    out = []
    for p in products:
        if not isinstance(p, dict):
            continue
        price = _price(p.get("price"))
        if price is None:
            for variant in p.get("variants") or []:
                if isinstance(variant, dict) and _price(variant.get("price")):
                    price = _price(variant.get("price"))
                    break
        if price is None:
            continue
        url = p.get("url") or ""
        image = p.get("image")
        if isinstance(image, dict):
            image = image.get("url") or image.get("src")
        out.append({
            "store_id": store["id"], "store": store["name"],
            "title": p.get("title") or p.get("name"),
            "price_egp": price, "currency": "EGP",
            "url": urljoin(store["base"], url),
            "image": urljoin(store["base"], image) if image else None,
            "product_id": str(p.get("id") or ""),
            "source_type": "shopify_predictive_search",
        })
    return out

async def search_shopify_store(client: httpx.AsyncClient, store: dict, query: str) -> dict:
    endpoint = store["base"].rstrip("/") + "/search/suggest.json"
    params = {
        "q": query, "resources[type]": "product",
        "resources[limit]": "10",
        "resources[options][unavailable_products]": "hide",
    }
    try:
        response = await client.get(endpoint, params=params)
        if response.status_code in (403, 429):
            return {"store": store["name"], "status": "blocked_or_rate_limited",
                    "http_status": response.status_code, "count": 0, "products": []}
        response.raise_for_status()
        payload = response.json()
        products = _shopify_products(payload, store)
        return {"store": store["name"], "status": "ok" if products else "no_matches",
                "http_status": response.status_code, "count": len(products), "products": products}
    except httpx.HTTPStatusError as exc:
        return {"store": store["name"], "status": "http_error",
                "http_status": exc.response.status_code,
                "error": "upstream_http_error", "count": 0, "products": []}
    except httpx.TimeoutException:
        return {"store": store["name"], "status": "timeout",
                "error": "upstream_timeout", "count": 0, "products": []}
    except Exception as exc:
        return {"store": store["name"], "status": "error",
                "error": type(exc).__name__, "count": 0, "products": []}

def _match_key(title: str) -> str:
    # Exact normalized title only: conservative matching avoids comparing
    # different storage sizes/models as if they were the same product.
    return _normal(title)

@router.get("/api/independent/search")
async def independent_search(q: str = Query(..., min_length=2, max_length=100)):
    async with httpx.AsyncClient(timeout=TIMEOUT, headers=HEADERS,
                                 follow_redirects=True) as client:
        store_results = await asyncio.gather(
            *(search_shopify_store(client, store, q) for store in SHOPIFY_STORES)
        )

    all_products = [p for result in store_results for p in result["products"]]
    excluded_accessories = []
    relevant = []
    for p in all_products:
        if _is_accessory(p.get("title") or "", q):
            excluded_accessories.append(p)
        else:
            relevant.append(p)

    groups = defaultdict(list)
    for p in relevant:
        key = _match_key(p.get("title") or "")
        if key:
            groups[key].append(p)

    matched = []
    for key, offers in groups.items():
        distinct = {offer["store_id"] for offer in offers}
        if len(distinct) >= 2:
            offers.sort(key=lambda x: x["price_egp"])
            matched.append({
                "match_key": key,
                "title": offers[0]["title"],
                "offers_count": len(offers),
                "best_price_egp": offers[0]["price_egp"],
                "best_store": offers[0]["store"],
                "offers": offers,
            })
    matched.sort(key=lambda x: x["best_price_egp"])
    relevant.sort(key=lambda x: x["price_egp"])

    return {
        "brand": "KASBAN",
        "source": "KASBAN independent connectors",
        "query": q,
        "count": len(relevant),
        "stores_checked": [
            {k: v for k, v in result.items() if k != "products"}
            for result in store_results
        ],
        "products": relevant,
        "excluded_accessories_count": len(excluded_accessories),
        "matched_products_count": len(matched),
        "matched_products": matched,
        "authorization_required": AUTH_REQUIRED_STORES,
        "notice": "المقارنة بتظهر فقط عند تطابق اسم المنتج حرفيًا بين متجرين؛ عدم ظهور مقارنة لا يعني عدم وجود المنتج.",
    }

@router.get("/api/independent/stores")
async def independent_stores():
    return {"active_direct_connectors": SHOPIFY_STORES,
            "authorization_required": AUTH_REQUIRED_STORES}
