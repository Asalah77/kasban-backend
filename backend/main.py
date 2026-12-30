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

DEFAULT_DB = (
    Path('/tmp/kasban.sqlite3')
    if os.getenv('VERCEL')
    else ROOT / 'data' / 'kasban.sqlite3'
)

DB = Path(os.getenv('KASBAN_DB', str(DEFAULT_DB)))
API = 'https://arkhasfeen.com/api/v1'

app = FastAPI(title='KASBAN Price Engine', version='0.2.0')

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv('KASBAN_ALLOWED_ORIGINS', '*').split(','),
    allow_methods=['GET', 'POST'],
    allow_headers=['*']
)


class Watch(BaseModel):
    query: str = Field(min_length=2, max_length=200)


def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    c.execute('''
        CREATE TABLE IF NOT EXISTS products(
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            query TEXT,
            payload TEXT NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(name, query)
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS searches(
            id INTEGER PRIMARY KEY,
            query TEXT NOT NULL UNIQUE,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_run INTEGER
        )
    ''')

    return c


def extract(payload):
    if isinstance(payload, list):
        return payload

    if isinstance(payload, dict):
        for key in ('products', 'results', 'items', 'data'):
            if isinstance(payload.get(key), list):
                return payload[key]

    return []


async def source_search(q):
    headers = {
        'Accept': 'application/json',
        'User-Agent': 'KASBAN-price-comparison/0.2'
    }

    async with httpx.AsyncClient(
        timeout=25,
        headers=headers
    ) as client:
        response = await client.get(
            API + '/search',
            params={'q': q, 'limit': 10}
        )

    if response.status_code == 429:
        raise HTTPException(
            429,
            'مصدر الأسعار حدّد عدد الطلبات مؤقتاً.'
        )

    if response.status_code != 200:
        raise HTTPException(
            502,
            f'مصدر البيانات رجع HTTP {response.status_code}'
        )

    return response.json()


def get_offers(product):
    offers = product.get('offers') or []

    if not isinstance(offers, list):
        offers = []

    # Fallback to the provider's cheapest available offer
    if not offers:
        cheapest = product.get('cheapest_in_stock')
        if isinstance(cheapest, dict):
            offers = [cheapest]

    available = []

    for offer in offers:
        if not isinstance(offer, dict):
            continue

        if offer.get('in_stock') is not True:
            continue

        try:
            price = float(offer.get('price_egp'))
        except (TypeError, ValueError):
            continue

        if price <= 0:
            continue

        available.append({
            'store': offer.get('store'),
            'store_id': offer.get('store_id'),
            'price_egp': price,
            'in_stock': True,
            'link': offer.get('link'),
            'checked_at': offer.get('checked_at')
        })

    # Remove duplicate offers from the same store at the same price
    unique = {}

    for offer in available:
        key = (
            offer.get('store_id'),
            offer['price_egp']
        )

        unique[key] = offer

    return sorted(
        unique.values(),
        key=lambda item: item['price_egp']
    )


def compare_product(product):
    offers = get_offers(product)

    if not offers:
        return {
            'name': product.get('name') or product.get('title'),
            'model_code': product.get('model_code'),
            'available': False,
            'offers_count': 0,
            'offers': [],
            'best_offer': None,
            'saving_egp': 0
        }

    cheapest = offers[0]
    highest = offers[-1]

    return {
        'name': product.get('name') or product.get('title'),
        'model_code': product.get('model_code'),
        'available': True,
        'offers_count': len(offers),
        'best_offer': cheapest,
        'highest_offer': highest,
        'saving_egp': round(
            highest['price_egp'] - cheapest['price_egp'], 2
        ),
        'offers': offers,
        'price_check': product.get('price_check')
    }


@app.on_event('startup')
def startup():
    connection = db()
    connection.close()


@app.get('/api/health')
def health():
    return {
        'ok': True,
        'brand': 'KASBAN',
        'version': '0.2.0',
        'database': DB.name
    }


@app.get('/api/search')
async def search(q: str):
    q = q.strip()

    if len(q) < 2:
        raise HTTPException(
            422,
            'اكتب اسم المنتج أو الموديل.'
        )

    data = await source_search(q)
    rows = extract(data)
    now = int(time.time())

    connection = db()

    try:
        for row in rows:
            name = (
                row.get('name')
                or row.get('title')
                or row.get('product_name')
                or row.get('model')
            )

            if name:
                connection.execute(
                    '''
                    INSERT INTO products(
                        name, query, payload, updated_at
                    )
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(name, query)
                    DO UPDATE SET
                        payload = excluded.payload,
                        updated_at = excluded.updated_at
                    ''',
                    (
                        name,
                        q,
                        json.dumps(row, ensure_ascii=False),
                        now
                    )
                )

        connection.commit()

    finally:
        connection.close()

    return {
        'brand': 'KASBAN',
        'query': q,
        'count': len(rows),
        'products': rows,
        'updated_at': now
    }


@app.get('/api/compare')
async def compare(q: str):
    q = q.strip()

    if len(q) < 2:
        raise HTTPException(
            422,
            'اكتب اسم المنتج أو الموديل.'
        )

    data = await source_search(q)
    rows = extract(data)

    comparisons = [
        compare_product(product)
        for product in rows
    ]

    comparisons.sort(
        key=lambda item: (
            not item['available'],
            item['best_offer']['price_egp']
            if item['best_offer'] else float('inf')
        )
    )

    return {
        'brand': 'KASBAN',
        'query': q,
        'count
