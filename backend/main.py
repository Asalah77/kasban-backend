from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from pathlib import Path
import httpx
import sqlite3
import os
import json
import time

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path("/tmp/kasban.sqlite3") if os.getenv("VERCEL") else ROOT / "data" / "kasban.sqlite3"
DB = Path(os.getenv("KASBAN_DB", str(DEFAULT_DB)))
API = "https://arkhasfeen.com/api/v1"

app = FastAPI(title="KASBAN Price Engine", version="0.3.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("KASBAN_ALLOWED_ORIGINS", "*").split(","),
    allow_methods=["GET", "POST"],
    allow_headers=["*"]
)


class Watch(BaseModel):
    query: str = Field(min_length=2, max_length=200)


def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    c.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            query TEXT,
            payload TEXT NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(name, query)
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS searches (
            id INTEGER PRIMARY KEY,
            query TEXT NOT NULL UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_run INTEGER
        )
    """)
    return c


def extract(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("products", "results", "items", "data"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


async def source_search(q):
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.get(
                API + "/search",
                params={"q": q, "limit": 10},
                headers={"Accept": "application/json"}
            )

        if response.status_code == 429:
            raise HTTPException(429, "مصدر الأسعار حدّد عدد الطلبات مؤقتاً.")

        if response.status_code != 200:
            raise HTTPException(502, f"مصدر البيانات رجع HTTP {response.status_code}")

        return response.json()

    except httpx.TimeoutException:
        raise HTTPException(504, "انتهت مهلة الاتصال بمصدر الأسعار.")
    except httpx.RequestError:
        raise HTTPException(502, "تعذر الاتصال بمصدر الأسعار.")


def get_offers(product):
    offers = product.get("offers") or []

    if not isinstance(offers, list):
        offers = []

    if not offers:
        cheapest = product.get("cheapest_in_stock")
        if isinstance(cheapest, dict):
            offers = [cheapest]

    result = []
    seen = set()

    for offer in offers:
        if not isinstance(offer, dict):
            continue

        if offer.get("in_stock") is not True:
            continue

        try:
            price = float(offer.get("price_egp"))
        except (TypeError, ValueError):
            continue

        if price <= 0:
            continue

        key = (offer.get("store_id"), price)
        if key in seen:
            continue
        seen.add(key)

        result.append({
            "store": offer.get("store"),
            "store_id": offer.get("store_id"),
            "price_egp": price,
            "in_stock": True,
            "link": offer.get("link"),
            "checked_at": offer.get("checked_at")
        })

    return sorted(result, key=lambda x: x["price_egp"])


def compare_product(product):
    offers = get_offers(product)
    best = offers[0] if offers else None
    highest = offers[-1] if offers else None

    return {
        "name": product.get("name") or product.get("title"),
        "model_code": product.get("model_code"),
        "available": bool(offers),
        "offers_count": len(offers),
        "best_offer": best,
        "highest_offer": highest,
        "saving_egp": round(highest
