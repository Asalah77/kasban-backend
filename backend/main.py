from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from bs4 import BeautifulSoup
import httpx, sqlite3, os, json, time, re
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path('/tmp/kasban.sqlite3') if os.getenv('VERCEL') else ROOT / 'data' / 'kasban.sqlite3'
DB = Path(os.getenv('KASBAN_DB', str(DEFAULT_DB)))
API = 'https://arkhasfeen.com/api/v1'
DEALS_URL = 'https://arkhasfeen.com/deals'
app = FastAPI(title='KASBAN Price Engine', version='0.2.0')
app.add_middleware(CORSMiddleware, allow_origins=os.getenv('KASBAN_ALLOWED_ORIGINS', '*').split(','), allow_methods=['GET','POST'], allow_headers=['*'])
_DEALS_CACHE = {'at': 0, 'data': None}
_DEALS_TTL = 15 * 60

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
    if isinstance(payload, list): return payload
    if isinstance(payload, dict):
        for k in ('products','results','items','data'):
            if isinstance(payload.get(k), list): return payload[k]
    return []

async def source_search(q):
    headers = {'Accept':'application/json','User-Agent':'KASBAN-price-comparison/0.2'}
    async with httpx.AsyncClient(timeout=25, headers=headers, follow_redirects=True) as client:
        r = await client.get(API+'/search', params={'q':q,'limit':10})
    if r.status_code == 429: raise HTTPException(429,'مصدر الأسعار حدّد عدد الطلبات مؤقتاً. حاول لاحقاً.')
    if r.status_code != 200: raise HTTPException(502,f'مصدر البيانات رجع HTTP {r.status_code}')
    return r.json()

def num_price(value):
    if value is None: return None
    import re
    m = re.search(r'\d+(?:\.\d+)?', str(value).replace(',','').replace('٬','').replace('٫','.'))
    try:
        n = float(m.group()) if m else None
        return n if n and n > 0 else None
    except Exception:
        return None

def parse_deals_html(html):
    soup = BeautifulSoup(html, 'html.parser')
    found, seen, candidates = [], set(), []
    for tag in soup.find_all(['article','li','div','a']):
        txt = ' '.join(tag.stripped_strings)
        if 'سعره العادي' in txt and (' ج ' in f' {txt} ' or 'جنيه' in txt):
            candidates.append((len(txt), tag, txt))
    candidates.sort(key=lambda x: x[0])
    pattern = re.compile(r'(.{3,}?)\s*[:：]?\s*([\d,]+(?:\.\d+)?)\s*(?:جنيه|ج)\s*في\s*(.+?)\s*\(\s*سعره العادي\s*([\d,]+(?:\.\d+)?)\s*(?:جنيه|ج)\s*\)')
    for _, tag, txt in candidates:
        m = pattern.search(txt)
        if not m: continue
        name = re.sub(r'\s+',' ',m.group(1)).strip(' :،-')
        current, store, normal = num_price(m.group(2)), re.sub(r'\s+',' ',m.group(3)).strip(' :،-'), num_price(m.group(4))
        if not name or not current or not normal or normal <= current: continue
        key = (name.lower(), current, store.lower())
        if key in seen: continue
        seen.add(key)
        a = tag if tag.name == 'a' and tag.get('href') else tag.find('a', href=True)
        link = urljoin(DEALS_URL, a.get('href')) if a else DEALS_URL
        img = tag.find('img')
        image_url = (img.get('src') or img.get('data-src')) if img else None
        discount = round((normal-current)/normal*100, 1)
        found.append({'name':name,'store':store,'price_egp':current,'usual_price_egp':normal,'discount_percent':discount,'saving_egp':round(normal-current,2),'link':link,'image':urljoin(DEALS_URL,image_url) if image_url else None,'source_url':DEALS_URL})
    found.sort(key=lambda x:x['discount_percent'], reverse=True)
    return found

async def fetch_source_deals(force=False):
    now = int(time.time())
    if not force and _DEALS_CACHE['data'] is not None and now-_DEALS_CACHE['at'] < _DEALS_TTL:
        return _DEALS_CACHE['data']
    headers = {'User-Agent':'Mozilla/5.0 (compatible; KASBAN-Deals/1.0)','Accept':'text/html,application/xhtml+xml'}
    async with httpx.AsyncClient(timeout=25, headers=headers, follow_redirects=True) as client:
        response = await client.get(DEALS_URL)
    if response.status_code != 200:
        raise HTTPException(502, f'تعذر قراءة صفحة العروض من المصدر (HTTP {response.status_code}).')
    deals = parse_deals_html(response.text)
    if not deals:
        raise HTTPException(502, 'وصلنا لصفحة العروض، لكن شكل بياناتها اتغير ومقدرناش نقرأها بأمان. لم نعرض بيانات تخمينية.')
    payload = {'brand':'KASBAN','source':'Arkhas Feen deals page','source_url':DEALS_URL,'updated_at':now,'count':len(deals),'deals':deals}
    _DEALS_CACHE.update({'at':now,'data':payload})
    return payload

@app.on_event('startup')
def startup():
    c=db(); c.close()

@app.get('/api/health')
def health(): return {'ok':True,'brand':'KASBAN','database':DB.name}

@app.get('/api/search')
async def search(q: str):
    q=q.strip()
    if len(q)<2: raise HTTPException(422,'اكتب اسم المنتج أو الموديل (حرفين على الأقل).')
    data=await source_search(q); rows=extract(data); now=int(time.time()); c=db()
    for row in rows:
        name=row.get('name') or row.get('title') or row.get('product_name') or row.get('model')
        if name:
            c.execute('INSERT INTO products(name,query,payload,updated_at) VALUES(?,?,?,?) ON CONFLICT(name,query) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at',(name,q,json.dumps(row,ensure_ascii=False),now))
    c.commit(); c.close()
    return {'brand':'KASBAN','query':q,'count':len(rows),'products':rows,'updated_at':now}

@app.get('/api/compare')
async def compare(q: str):
    q=q.strip()
    if len(q)<2: raise HTTPException(422,'اكتب اسم المنتج أو الموديل.')
    data=await source_search(q); results=[]
    for product in extract(data):
        offers=product.get('offers') or []
        available=[o for o in offers if isinstance(o,dict) and o.get('in_stock') is True and isinstance(o.get('price_egp'),(int,float)) and o.get('price_egp')>0]
        available.sort(key=lambda x:x['price_egp'])
        results.append({'name':product.get('name') or product.get('title'),'model_code':product.get('model_code'),'available':bool(available),'offers_count':len(available),'best_offer':available[0] if available else None,'offers':available,'price_check':product.get('price_check')})
    results.sort(key=lambda x:(not x['available'],x['best_offer']['price_egp'] if x['best_offer'] else float('inf')))
    return {'brand':'KASBAN','query':q,'count':len(results),'products':results}

@app.get('/api/deals')
async def deals(refresh: bool = Query(False, description='Force a fresh read from Arkhas Feen')):
    return await fetch_source_deals(force=refresh)

@app.post('/api/watch')
def add_watch(item: Watch):
    c=db(); c.execute('INSERT INTO searches(query,enabled) VALUES(?,1) ON CONFLICT(query) DO UPDATE SET enabled=1',(item.query.strip(),)); c.commit(); c.close()
    return {'ok':True,'query':item.query.strip(),'message':'تمت إضافة عبارة البحث لقائمة التحديث التلقائي.'}

@app.get('/api/catalog')
def catalog(q: str=''):
    c=db()
    rows=c.execute('SELECT * FROM products WHERE name LIKE ? ORDER BY updated_at DESC LIMIT 100',(f'%{q}%',)).fetchall() if q else c.execute('SELECT * FROM products ORDER BY updated_at DESC LIMIT 200').fetchall()
    c.close()
    return {'brand':'KASBAN','count':len(rows),'products':[{'name':r['name'],'query':r['query'],'updated_at':r['updated_at'],'data':json.loads(r['payload'])} for r in rows]}

@app.get('/api/watchlist')
def watchlist():
    c=db(); rows=c.execute('SELECT query,enabled,last_run FROM searches ORDER BY query').fetchall(); c.close()
    return {'queries':[dict(r) for r in rows]}
    
# KASBAN daily deals API
from backend.deals import router as deals_router
app.include_router(deals_router)

