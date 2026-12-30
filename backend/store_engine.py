"""
KASBAN Independent Store Engine (MVP)
Direct, low-impact integrations for stores with publicly exposed Shopify
predictive-search endpoints. Other retailers are deliberately marked as
authorization-required until a permitted feed/API is supplied.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import urljoin

import httpx
from fastapi import APIRouter, Query

router = APIRouter()
TIMEOUT = httpx.Timeout(12.0, connect=5.0)
HEADERS = {
    "User-Agent": "KASBAN Price Comparison (contact: support@kasban.example)",
    "Accept": "application/json,text/plain,*/*",
}

# Shopify storefront predictive-search endpoints; verify each store permits
# this use before production activation.
SHOPIFY_STORES = [
    {"id": "compumarts", "name": "Compumarts", "base": "https://www.compumarts.com"},
    {"id": "dream2000", "name": "Dream 2000", "base": "https://dream2000.com"},
    {"id": "kimo_store", "name": "Kimo Store", "base": "https://kimostore.net"},
]

# These are NOT scraped. Enable only after a written permission, partner feed,
# or official API credential is obtained.
AUTH_REQUIRED_STORES = [
    {"id": "noon", "name": "Noon", "status": "authorization_required",
     "reason": "Terms prohibit automated scraping; request written permission/feed."},
    {"id": "jumia", "name": "Jumia", "status": "authorization_required",
     "reason": "Use an approved partner/API/feed for this comparison use case."},
    {"id": "amazon_eg", "name": "Amazon Egypt", "status": "authorization_required",
     "reason": "Requires an approved data/affiliate integration and policy review."},
    {"id": "btech", "name": "B.TECH", "status": "authorization_required",
     "reason": "Request an official product feed or written permission."},
    {"id": "raya", "name": "Raya Shop", "status": "authorization_required",
     "reason": "Request an official product feed or written permission."},
    {"id": "2b", "name": "2B", "status": "authorization_required",
     "reason": "Request an official product feed or written permission."},
    {"id": "raneen", "name": "Raneen", "status": "authorization_required",
     "reason": "Confirm permitted API/feed access before activation."},
    {"id": "hyperone", "name": "Hyper One", "status": "authorization_required",
     "reason": "Confirm permitted API/feed access before activation."},
]

def _price(value: Any):
    try:
        p = float(value)
        return p if p > 0 else None
    except (TypeError, ValueError):
        return None

def _shopify_products(payload: dict, store: dict) -> list[dict]:
    products = (
        payload.get("resources", {}).get("results", {}).get("products", [])
        if isinstance(payload, dict) else []
    )
    out = []
    for p in products:
        if not isinstance(p, dict):
            continue
        price = _price(p.get("price"))
        if price is None:
            variants = p.get("variants") or []
            price = next((_price(v.get("price")) for v in variants
                          if isinstance(v, dict) and _price(v.get("price"))), None)
        if price is None:
            continue
        url = p.get("url") or ""
        image = p.get("image")
        if isinstance(image, dict):
            image = image.get("url") or image.get("src")
        out.append({
            "store_id": store["id"],
            "store": store["name"],
            "title": p.get("title") or p.get("name"),
            "price_egp": price,
            "currency": "EGP",
            "url": urljoin(store["base"], url),
            "image": urljoin(store["base"], image) if image else None,
            "product_id": str(p.get("id") or ""),
            "source_type": "shopify_predictive_search",
            "checked_at": None,
        })
    return out

async def search_shopify_store(client: httpx.AsyncClient, store: dict, query: str) -> dict:
    endpoint = store["base"].rstrip("/") + "/search/suggest.json"
    params = {
        "q": query,
        "resources[type]": "product",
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
    except Exception as exc:
        return {"store": store["name"], "status": "error",
                "error": type(exc).__name__, "count": 0, "products": []}

@router.get("/api/independent/search")
async def independent_search(q: str = Query(..., min_length=2, max_length=100)):
    """Search currently enabled direct connectors; never falls back to a broker."""
    async with httpx.AsyncClient(timeout=TIMEOUT, headers=HEADERS,
                                 follow_redirects=True) as client:
        results = await asyncio.gather(
            *(search_shopify_store(client, store, q) for store in SHOPIFY_STORES)
        )
    listings = [p for result in results for p in result["products"]]
    listings.sort(key=lambda p: p["price_egp"])
    return {
        "brand": "KASBAN",
        "source": "KASBAN independent connectors",
        "query": q,
        "count": len(listings),
        "stores_checked": results,
        "authorization_required": AUTH_REQUIRED_STORES,
        "products": listings,
        "notice": "النتائج من المتاجر المتصلة مباشرة فقط؛ المتاجر التي تتطلب إذنًا غير مفعّلة.",
    }

@router.get("/api/independent/stores")
async def independent_stores():
    return {
        "active_direct_connectors": SHOPIFY_STORES,
        "authorization_required": AUTH_REQUIRED_STORES,
    }
