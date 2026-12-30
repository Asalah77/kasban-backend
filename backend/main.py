from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import httpx
import sqlite3
import os
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path("/tmp/kasban.sqlite3") if os.getenv("VERCEL") else ROOT / "data" / "kasban.sqlite3"

API = "https://arkhasfeen.com/api/v1"

app = FastAPI(title="KASBAN Price Engine", version="0.2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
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


def extract(data):
    if isinstance(data, list):
        return data

    if isinstance(data, dict):
        for key in ("products", "results", "items", "data"):
            if isinstance(data.get(key), list):
                return data[key]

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
            raise HTTPException(502, "تعذر جلب الأسعار من المصدر.")

        return response.json()

    except httpx.TimeoutException:
        raise HTTPException(504, "انتهت مهلة الاتصال بمصدر الأسعار.")

    except httpx.RequestError:
        raise HTTPException(502, "تعذر الاتصال بمصدر الأسعار.")


def compare_product(product):
    offers = product.get("offers") or []

    if not isinstance(offers, list):
        offers = []

    available = []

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

        available.append({
            "store": offer.get("store"),
            "store_id": offer.get("store_id"),
            "price_egp": price,
            "link": offer.get("link"),
            "in_stock": True
        })

    available.sort(key=lambda x: x["price_egp"])

    return {
        "name": product.get("name") or product.get("title"),
        "model_code": product.get("model_code"),
        "available": bool(available),
        "offers_count": len(available),
        "best_offer": available[0] if available else None,
        "offers": available
    }


@app.get("/")
def home():
    return {"brand": "KASBAN", "status": "running"}


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "brand": "KASBAN",
        "database": DB.name
    }


@app.get("/api/search")
async def search(q: str):
    q = q.strip()

    if len(q) < 2:
        raise HTTPException(422, "اكتب اسم المنتج أو الموديل.")

    rows = extract(await source_search(q))
    now = int(time.time())

    c = db()

    try:
        for row in rows:
            if not isinstance(row, dict):
                continue

            name = row.get("name") or row.get("title") or row.get("product_name")

            if name:
                c.execute("""
                    INSERT INTO products(name, query, payload, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(name, query)
                    DO UPDATE SET payload=excluded.payload,
                    updated_at=excluded.updated_at
                """, (
                    name,
                    q,
                    json.dumps(row, ensure_ascii=False),
                    now
                ))

        c.commit()
    finally:
        c.close()

    return {
        "brand": "KASBAN",
        "query": q,
        "count": len(rows),
        "products": rows,
        "updated_at": now
    }


@app.get("/api/compare")
async def compare(q: str):
    q = q.strip()

    if len(q) < 2:
        raise HTTPException(422, "اكتب اسم المنتج أو الموديل.")

    rows = extract(await source_search(q))
    products = [
        compare_product(row)
        for row in rows
        if isinstance(row, dict)
    ]

    products.sort(
        key=lambda x: (
            not x["available"],
            x["best_offer"]["price_egp"] if x["best_offer"] else float("inf")
        )
    )

    return {
        "brand": "KASBAN",
        "query": q,
        "count": len(products),
        "available_count": sum(1 for p in products if p["available"]),
        "products": products
    }


@app.post("/api/watch")
def add_watch(item: Watch):
    c = db()

    try:
        c.execute("""
            INSERT INTO searches(query, enabled)
            VALUES (?, 1)
            ON CONFLICT(query) DO UPDATE SET enabled=1
        """, (item.query.strip(),))

        c.commit()
    finally:
        c.close()

    return {
        "ok": True,
        "query": item.query.strip()
    }


@app.get("/api/catalog")
def catalog(q: str = ""):
    c = db()

    try:
        if q:
            rows = c.execute(
                "SELECT * FROM products WHERE name LIKE ? ORDER BY updated_at DESC LIMIT 100",
                (f"%{q}%",)
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM products ORDER BY updated_at DESC LIMIT 200"
            ).fetchall()
    finally:
        c.close()

    return {
        "brand": "KASBAN",
        "count": len(rows),
        "products": [
            {
                "name": r["name"],
                "query": r["query"],
                "updated_at": r["updated_at"],
                "data": json.loads(r["payload"])
            }
            for r in rows
        ]
    }


@app.get("/api/watchlist")
def watchlist():
    c = db()

    try:
        rows = c.execute(
            "SELECT query, enabled, last_run FROM searches ORDER BY query"
        ).fetchall()
    finally:
        c.close()

    return {"queries": [dict(r) for r in rows]}
