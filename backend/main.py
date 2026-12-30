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

# Vercel uses temporary writable storage.
# Local development uses the project's data folder.
DEFAULT_DB = (
    Path('/tmp/kasban.sqlite3')
    if os.getenv('VERCEL')
    else ROOT / 'data' / 'kasban.sqlite3'
)

DB = Path(os.getenv('KASBAN_DB', str(DEFAULT_DB)))

API = 'https://arkhasfeen.com/api/v1'

app = FastAPI(title='KASBAN Price Engine', version='0.1.0')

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
        for k in ('products', 'results', 'items', 'data'):
            if isinstance(payload.get(k), list):
                return payload[k]

    return []


async def source_search(q):
    headers = {
        'Accept': 'application/json',
        'User-Agent': 'KASBAN-price-comparison/0.1 (contact: admin@kasban.example)'
    }

    async with httpx.AsyncClient(timeout=25, headers=headers) as client:
        r = await client.get(API + '/search', params={'q': q, 'limit': 10})

    if r.status_code == 429:
        raise HTTPException(
            429,
            'مصدر الأسعار حدّد عدد الطلبات مؤقتاً. حاول لاحقاً.'
        )

    if r.status_code != 200:
        raise HTTPException(
            502,
            f'مصدر البيانات رجع HTTP {r.status_code}'
        )

    return r.json()


@app.on_event('startup')
def startup():
    c = db()
    c.close()


@app.get('/api/health')
def health():
    return {
        'ok': True,
        'brand': 'KASBAN',
        'database': DB.name
    }


@app.get('/api/search')
async def search(q: str):
    q = q.strip()

    if len(q) < 2:
        raise HTTPException(
            422,
            'اكتب اسم المنتج أو الموديل (حرفين على الأقل).'
        )

    data = await source_search(q)
    rows = extract(data)
    now = int(time.time())

    c = db()

    try:
        for row in rows:
            name = (
                row.get('name')
                or row.get('title')
                or row.get('product_name')
                or row.get('model')
            )

            if name:
                c.execute(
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

        c.commit()

    finally:
        c.close()

    return {
        'brand': 'KASBAN',
        'query': q,
        'count': len(rows),
        'products': rows,
        'updated_at': now,
        'source': 'price-data-provider'
    }


@app.post('/api/watch')
def add_watch(item: Watch):
    c = db()

    try:
        c.execute(
            '''
            INSERT INTO searches(query, enabled)
            VALUES (?, 1)
            ON CONFLICT(query)
            DO UPDATE SET enabled = 1
            ''',
            (item.query.strip(),)
        )

        c.commit()

    finally:
        c.close()

    return {
        'ok': True,
        'query': item.query.strip(),
        'message': 'تمت إضافة عبارة البحث لقائمة التحديث التلقائي.'
    }


@app.get('/api/catalog')
def catalog(q: str = ''):
    c = db()

    try:
        if q:
            rows = c.execute(
                '''
                SELECT * FROM products
                WHERE name LIKE ?
                ORDER BY updated_at DESC
                LIMIT 100
                ''',
                (f'%{q}%',)
            ).fetchall()
        else:
            rows = c.execute(
                '''
                SELECT * FROM products
                ORDER BY updated_at DESC
                LIMIT 200
                '''
            ).fetchall()

    finally:
        c.close()

    return {
        'brand': 'KASBAN',
        'count': len(rows),
        'products': [
            {
                'name': r['name'],
                'query': r['query'],
                'updated_at': r['updated_at'],
                'data': json.loads(r['payload'])
            }
            for r in rows
        ]
    }


@app.get('/api/watchlist')
def watchlist():
    c = db()

    try:
        rows = c.execute(
            '''
            SELECT query, enabled, last_run
            FROM searches
            ORDER BY query
            '''
        ).fetchall()

    finally:
        c.close()
@app.get('/api/compare')
async def compare(q: str):
    q = q.strip()

    if len(q) < 2:
        raise HTTPException(422, 'اكتب اسم المنتج أو الموديل.')

    data = await source_search(q)
    rows = extract(data)

    results = []

    for product in rows:
        offers = product.get('offers') or []

        available = [
            offer for offer in offers
            if isinstance(offer, dict)
            and offer.get('in_stock') is True
            and isinstance(offer.get('price_egp'), (int, float))
            and offer.get('price_egp') > 0
        ]

        available.sort(key=lambda x: x['price_egp'])

        results.append({
            'name': product.get('name') or product.get('title'),
            'model_code': product.get('model_code'),
            'available': bool(available),
            'offers_count': len(available),
            'best_offer': available[0] if available else None,
            'offers': available,
            'price_check': product.get('price_check')
        })

    results.sort(
        key=lambda x: (
            not x['available'],
            x['best_offer']['price_egp'] if x['best_offer'] else float('inf')
        )
    )

    return {
        'brand': 'KASBAN',
        'query': q,
        'count': len(results),
        'products': results
    }
    return {
        'queries': [dict(r) for r in rows]
    }
