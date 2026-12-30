"""KASBAN independent retailer search engine. Uses public Shopify predictive search endpoints only."""
from fastapi import APIRouter, HTTPException, Query
import asyncio, httpx, re, os, sqlite3, time, json, unicodedata
from pathlib import Path
from urllib.parse import urlparse

router = APIRouter(tags=["KASBAN independent price engine"])
TIMEOUT = float(os.getenv("KASBAN_STORE_TIMEOUT", "9"))
DB_PATH = Path(os.getenv("KASBAN_PRICE_DB", "/tmp/kasban-price-history.sqlite3" if os.getenv("VERCEL") else "data/kasban-price-history.sqlite3"))
STORES = [
    {"id":"compumarts","name":"Compumarts","domain":"https://www.compumarts.com","kind":"shopify","status":"active"},
    {"id":"kimo_store","name":"Kimo Store","domain":"https://kimostore.net","kind":"shopify","status":"active"},
    {"id":"dream2000","name":"Dream 2000","domain":"https://dream2000.com","kind":"shopify","status":"probe"},
]
AUTH_STORES = [
    {"id":"noon","name":"Noon","status":"authorization_required"},
    {"id":"jumia","name":"Jumia","status":"authorization_required"},
    {"id":"amazon_eg","name":"Amazon Egypt","status":"authorization_required"},
    {"id":"btech","name":"B.TECH","status":"authorization_required"},
    {"id":"raya","name":"Raya Shop","status":"authorization_required"},
    {"id":"2b","name":"2B","status":"authorization_required"},
    {"id":"raneen","name":"Raneen","status":"authorization_required"},
    {"id":"hyperone","name":"Hyper One","status":"authorization_required"},
]
ACCESSORY = re.compile(r"\b(case|cover|charger|cable|screen protector|tempered glass|glass|holder|earbuds|headphone|power ?bank|flash drive|mouse pad|controller|adapter|keyboard|sleeve|strap)\b|جراب|كفر|شاحن|كابل|وصلة|اسكرينة|سكرينة|حماية الشاشة|حامل|سماعة|باور ?بانك|فلاشة|ماوس|كيبورد", re.I)
STOP = {"the","and","for","with","new","original","official","egypt","mobile","phone","smartphone","inch","dual","sim","5g","4g","gb","ram","storage","color","black","white","blue","green","red","جديد","موبايل","هاتف","اصلي","الاصلي","في","مصر"}

def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[\u064b-\u065f\u0670ـ]", "", s)
    s = s.replace("أ","ا").replace("إ","ا").replace("آ","ا").replace("ى","ي")
    return re.sub(r"[^a-z0-9\u0600-\u06ff]+", " ", s).strip()

def tokens(s): return {x for x in norm(s).split() if x not in STOP and len(x)>1}
def relevance(title, query):
    a,b=tokens(title),tokens(query)
    if not b: return 0
    return len(a & b)/len(b)

def is_accessory(title): return bool(ACCESSORY.search(title))
def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as c:
        c.execute("CREATE TABLE IF NOT EXISTS price_history (id INTEGER PRIMARY KEY, product_key TEXT NOT NULL, title TEXT NOT NULL, store_id TEXT NOT NULL, price REAL NOT NULL, url TEXT, checked_at INTEGER NOT NULL, UNIQUE(product_key,store_id,checked_at))")
        c.execute("CREATE INDEX IF NOT EXISTS idx_history_key_time ON price_history(product_key,checked_at)")

def product_key(title):
    # Conservative key: normalized title retains model and capacity tokens.
    return re.sub(r"\s+", " ", norm(title))

def price_value(v):
    try:
        n=float(v)
        return n if n>0 else None
    except (TypeError,ValueError): return None

async def shopify_search(store, q, client):
    url=store["domain"].rstrip("/")+"/search/suggest.json"
    params={"q":q,"resources[ type ]":"product","resources[type]":"product","resources[limit]": "12","resources[options][unavailable_products]":"hide"}
    r=await client.get(url,params=params)
    if r.status_code != 200: return {"store":store["name"],"status":"error","http_status":r.status_code,"products":[]}
    data=r.json(); products=((data.get("resources") or {}).get("results") or {}).get("products") or []
    out=[]
    for p in products:
        title=(p.get("title") or "").strip()
        if not title: continue
        price=price_value(p.get("price"))
        if price is None:
            price=price_value(p.get("price_min"))
        if price is None: continue
        handle=p.get("url") or ("/products/"+p.get("handle", ""))
        if not str(handle).startswith("http"): handle=store["domain"].rstrip("/")+"/"+str(handle).lstrip("/")
        img=p.get("image") or p.get("featured_image")
        if isinstance(img,dict): img=img.get("url") or img.get("src")
        if img and str(img).startswith("//"): img="https:"+img
        out.append({"store_id":store["id"],"store":store["name"],"title":title,"price_egp":price,"currency":"EGP","url":handle,"image":img,"product_id":str(p.get("id") or ""),"source_type":"shopify_predictive_search","checked_at":int(time.time())})
    return {"store":store["name"],"status":"ok","http_status":200,"count":len(out),"products":out}

async def search_stores(q):
    headers={"Accept":"application/json","User-Agent":"KASBAN-price-engine/1.0 (+https://kasban.com)"}
    async with httpx.AsyncClient(timeout=TIMEOUT,headers=headers,follow_redirects=True) as client:
        tasks=[shopify_search(s,q,client) for s in STORES if s["kind"]=="shopify"]
        results=await asyncio.gather(*tasks,return_exceptions=True)
    checked=[]; all_products=[]
    for store,result in zip([s for s in STORES if s["kind"]=="shopify"],results):
        if isinstance(result,Exception):
            checked.append({"store":store["name"],"status":"error","error":type(result).__name__,"products":[]})
        else:
            checked.append(result); all_products.extend(result.get("products",[]))
    return checked,all_products

def save_history(items):
    init_db(); now=int(time.time())
    with sqlite3.connect(DB_PATH) as c:
        for p in items:
            c.execute("INSERT OR IGNORE INTO price_history(product_key,title,store_id,price,url,checked_at) VALUES(?,?,?,?,?,?)",(product_key(p["title"]),p["title"],p["store_id"],p["price_egp"],p["url"],p.get("checked_at") or now))

def group_exact(items):
    groups={}
    for p in items:
        k=product_key(p["title"])
        groups.setdefault(k,[]).append(p)
    out=[]
    for k,offers in groups.items():
        # Same exact normalized title only; no fuzzy false comparisons.
        by_store={}
        for o in offers:
            if o["store_id"] not in by_store or o["price_egp"]<by_store[o["store_id"]]["price_egp"]: by_store[o["store_id"]]=o
        sorted_offers=sorted(by_store.values(),key=lambda x:x["price_egp"])
        best=sorted_offers[0]
        out.append({"product_key":k,"name":best["title"],"image":best.get("image"),"offers":sorted_offers,"best_offer":best,"stores_count":len(sorted_offers),"comparison_status":"multi_store" if len(sorted_offers)>1 else "single_store"})
    return sorted(out,key=lambda x:(-x["stores_count"],x["best_offer"]["price_egp"]))

@router.get("/api/independent/stores")
def independent_stores():
    return {"brand":"KASBAN","active":[{"id":s["id"],"name":s["name"],"status":s["status"]} for s in STORES],"authorization_required":AUTH_STORES,"note":"المتاجر التي تتطلب تصريحًا أو Feed رسميًا غير مفعّلة."}

@router.get("/api/independent/search")
async def independent_search(q: str=Query(...,min_length=2,max_length=120),include_accessories: bool=False):
    q=q.strip(); checked,raw=await search_stores(q)
    if not include_accessories and len(tokens(q))<=2:
        raw=[p for p in raw if not is_accessory(p["title"])]
    # Query relevance filter reduces broad Shopify suggestions. Keep exact model tokens.
    threshold=0.5 if len(tokens(q))>1 else 1.0
    matched=[p for p in raw if relevance(p["title"],q)>=threshold]
    save_history(matched)
    groups=group_exact(matched)
    return {"brand":"KASBAN","source":"independent retailer connectors","query":q,"count":len(matched),"matched_products_count":len(groups),"stores_checked":checked,"products":matched,"comparisons":groups,"authorization_required":AUTH_STORES,"checked_at":int(time.time()),"notice":"النتائج من المتاجر المتصلة مباشرة فقط. المقارنة متعددة المتاجر تظهر عند تطابق اسم المنتج بالكامل؛ لا نخمّن تطابق الموديلات."}

@router.get("/api/independent/history")
def independent_history(product: str=Query(...,min_length=2),days:int=Query(30,ge=1,le=365)):
    init_db(); key=product_key(product); since=int(time.time())-days*86400
    with sqlite3.connect(DB_PATH) as c:
        rows=c.execute("SELECT title,store_id,price,url,checked_at FROM price_history WHERE product_key=? AND checked_at>=? ORDER BY checked_at",(key,since)).fetchall()
    vals=[r[2] for r in rows]
    return {"brand":"KASBAN","product":product,"days":days,"observations":len(rows),"lowest_price_egp":min(vals) if vals else None,"highest_price_egp":max(vals) if vals else None,"average_price_egp":round(sum(vals)/len(vals),2) if vals else None,"history":[{"title":r[0],"store_id":r[1],"price_egp":r[2],"url":r[3],"checked_at":r[4]} for r in rows],"note":"سجل الأسعار يبدأ من تاريخ تشغيل المحرك، ولا يمثل تاريخًا سابقًا غير مرصود."}

@router.get("/api/independent/health")
def independent_health(): return {"ok":True,"engine":"KASBAN Independent Price Engine","version":"1.0.0","active_connectors":len(STORES)}
