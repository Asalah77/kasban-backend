from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
import httpx, sqlite3, os, json, time
from pathlib import Path
from backend.deals import router as deals_router, product_image
from backend.store_engine import router as independent_router

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path('/tmp/kasban.sqlite3') if os.getenv('VERCEL') else ROOT / 'data' / 'kasban.sqlite3'
DB = Path(os.getenv('KASBAN_DB', str(DEFAULT_DB)))
API = 'https://arkhasfeen.com/api/v1'

app = FastAPI(title='KASBAN Price Engine', version='0.3.0')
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
    c.execute("CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY, name TEXT NOT NULL, query TEXT, payload TEXT NOT NULL, updated_at INTEGER NOT NULL, UNIQUE(name,query))")
    c.execute("CREATE TABLE IF NOT EXISTS searches(id INTEGER PRIMARY KEY, query TEXT NOT NULL UNIQUE, enabled INTEGER NOT NULL DEFAULT 1, last_run INTEGER)")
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
    headers = {'Accept': 'application/json', 'User-Agent': 'KASBAN-price-comparison/0.3'}
    async with httpx.AsyncClient(timeout=20, headers=headers, follow_redirects=True) as client:
        response = await client.get(API + '/search', params={'q': q, 'limit': 10})
    if response.status_code == 429:
        raise HTTPException(429, 'مصدر الأسعار محدد عدد الطلبات مؤقتًا. جرّب كمان شوية.')
    if response.status_code != 200:
        raise HTTPException(502, f'مصدر البيانات رجّع HTTP {response.status_code}')
    return response.json()

@app.on_event('startup')
def startup():
    c = db()
    c.close()

@app.get('/api/health')
def health():
    return {'ok': True, 'brand': 'KASBAN', 'database': DB.name}

@app.get('/api/search')
async def search(q: str):
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(422, 'اكتب اسم المنتج أو الموديل الأول.')
    data = await source_search(q)
    rows = extract(data)
    now = int(time.time())
    c = db()
    for row in rows:
        name = row.get('name') or row.get('title') or row.get('product_name') or row.get('model')
        if name:
            c.execute(
                'INSERT INTO products(name,query,payload,updated_at) VALUES(?,?,?,?) '
                'ON CONFLICT(name,query) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at',
                (name, q, json.dumps(row, ensure_ascii=False), now)
            )
    c.commit()
    c.close()
    return {'brand': 'KASBAN', 'query': q, 'count': len(rows), 'products': rows, 'updated_at': now}

@app.get('/api/compare')
async def compare(q: str):
    q = q.strip()
    if len(q) < 2:
        raise HTTPException(422, 'اكتب اسم المنتج أو الموديل الأول.')
    data = await source_search(q)
    results = []
    for product in extract(data):
        offers = product.get('offers') or []
        available = [
            offer for offer in offers
            if isinstance(offer, dict)
            and offer.get('in_stock') is True
            and isinstance(offer.get('price_egp'), (int, float))
            and offer.get('price_egp') > 0
        ]
        available.sort(key=lambda item: item['price_egp'])
        results.append({
            'name': product.get('name') or product.get('title') or product.get('product_name'),
            'model_code': product.get('model_code'),
            'image': await product_image(product),
            'available': bool(available),
            'offers_count': len(available),
            'best_offer': available[0] if available else None,
            'offers': available,
            'price_check': product.get('price_check')
        })
    results.sort(key=lambda item: (
        not item['available'],
        item['best_offer']['price_egp'] if item['best_offer'] else float('inf')
    ))
    return {'brand': 'KASBAN', 'query': q, 'count': len(results), 'products': results}

@app.post('/api/watch')
def add_watch(item: Watch):
    c = db()
    c.execute(
        'INSERT INTO searches(query,enabled) VALUES(?,1) '
        'ON CONFLICT(query) DO UPDATE SET enabled=1',
        (item.query.strip(),)
    )
    c.commit()
    c.close()
    return {'ok': True, 'query': item.query.strip(), 'message': 'تمام، ضفنا المنتج لقائمة المتابعة.'}

@app.get('/api/catalog')
def catalog(q: str = ''):
    c = db()
    if q:
        rows = c.execute(
            'SELECT * FROM products WHERE name LIKE ? ORDER BY updated_at DESC LIMIT 100',
            (f'%{q}%',)
        ).fetchall()
    else:
        rows = c.execute('SELECT * FROM products ORDER BY updated_at DESC LIMIT 200').fetchall()
    c.close()
    return {
        'brand': 'KASBAN',
        'count': len(rows),
        'products': [
            {'name': row['name'], 'query': row['query'], 'updated_at': row['updated_at'], 'data': json.loads(row['payload'])}
            for row in rows
        ]
    }

@app.get('/api/watchlist')
def watchlist():
    c = db()
    rows = c.execute('SELECT query,enabled,last_run FROM searches ORDER BY query').fetchall()
    c.close()
    return {'queries': [dict(row) for row in rows]}

app.include_router(deals_router)
app.include_router(independent_router)
