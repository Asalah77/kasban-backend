from fastapi import APIRouter, HTTPException, Header
from bs4 import BeautifulSoup
import httpx, os, re, json, time, base64, statistics, asyncio
from urllib.parse import urlparse, urljoin

router = APIRouter()
API = "https://arkhasfeen.com/api/v1"
GITHUB_REPO = os.getenv("KASBAN_GITHUB_REPO", "Asalah77/kasban-backend")
SNAPSHOT_PATH = "data/daily-deals.json"

# Search a wider range of product categories without flooding the source API.
SEARCH_TERMS = [
    "iPhone", "Samsung mobile", "Xiaomi mobile", "OPPO mobile",
    "Samsung TV", "LG TV", "Smart TV", "laptop", "gaming laptop",
    "HP laptop", "Lenovo laptop", "washing machine", "dishwasher",
    "refrigerator", "deep freezer", "air conditioner", "air fryer",
    "microwave", "monitor", "vacuum cleaner", "coffee machine",
    "tablet", "smart watch", "headphones"
]
MIN_STORES = 2
MIN_DISCOUNT_PERCENT = 5.0
MAX_DEALS = 30
IMAGE_LIMIT = 12


def products_from(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("products", "results", "items", "data"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []


def safe_image_url(value):
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.startswith("//"):
        value = "https:" + value
    if not value.startswith(("https://", "http://")):
        return None
    host = (urlparse(value).hostname or "").lower()
    if not host or host in ("localhost", "127.0.0.1"):
        return None
    return value


def image_from_product_data(product):
    for key in ("image", "image_url", "thumbnail", "thumbnail_url", "main_image", "photo"):
        value = product.get(key)
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, dict):
            value = value.get("url") or value.get("src")
        image = safe_image_url(value)
        if image:
            return image
    return None


def image_from_html(html, page_url):
    soup = BeautifulSoup(html, "html.parser")
    for selector, attr in (
        ('meta[property="og:image"]', "content"),
        ('meta[name="twitter:image"]', "content"),
        ('meta[property="og:image:secure_url"]', "content"),
    ):
        node = soup.select_one(selector)
        if node and node.get(attr):
            image = safe_image_url(urljoin(page_url, node.get(attr)))
            if image:
                return image
    for node in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(node.string or node.get_text() or "{}")
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        for item in stack:
            if not isinstance(item, dict):
                continue
            typ = item.get("@type")
            if typ == "Product" or (isinstance(typ, list) and "Product" in typ):
                images = item.get("image")
                if isinstance(images, str):
                    images = [images]
                if isinstance(images, list):
                    for candidate in images:
                        if isinstance(candidate, dict):
                            candidate = candidate.get("url")
                        image = safe_image_url(candidate)
                        if image:
                            return image
    return None


async def product_image(product):
    image = image_from_product_data(product)
    if image:
        return image
    links = []
    for offer in product.get("offers") or []:
        if not isinstance(offer, dict):
            continue
        link = offer.get("link") or offer.get("url") or offer.get("product_url")
        if isinstance(link, str) and link.startswith(("https://", "http://")) and link not in links:
            links.append(link)
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; KASBAN product image resolver/1.0)",
        "Accept": "text/html"
    }
    async with httpx.AsyncClient(timeout=4, headers=headers, follow_redirects=True) as client:
        for link in links[:1]:
            try:
                response = await client.get(link)
                if response.status_code == 200 and "text/html" in response.headers.get("content-type", ""):
                    image = image_from_html(response.text[:1_500_000], str(response.url))
                    if image:
                        return image
            except Exception:
                pass
    return None


def available_offers(product):
    raw = product.get("offers") or []
    if not isinstance(raw, list):
        return []
    offers, seen_stores = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            price = float(item.get("price_egp"))
        except (TypeError, ValueError):
            continue
        if price <= 0 or item.get("in_stock") is False:
            continue
        store = str(item.get("store") or "متجر").strip()
        store_id = str(item.get("store_id") or store).strip().lower()
        # Count each retailer once; keep its cheapest valid offer.
        if store_id in seen_stores:
            continue
        seen_stores.add(store_id)
        offers.append({
            "store": store,
            "store_id": item.get("store_id"),
            "price_egp": price,
            "in_stock": item.get("in_stock", True),
            "link": item.get("link") or item.get("url") or item.get("product_url"),
            "checked_at": item.get("checked_at")
        })
    return sorted(offers, key=lambda item: item["price_egp"])


def make_deal(product):
    offers = available_offers(product)
    if len(offers) < MIN_STORES:
        return None

    cheapest = offers[0]
    # Compare the cheapest price to the next-cheapest retailer. This remains
    # meaningful with two stores and avoids inventing a historical "usual" price.
    reference_price = offers[1]["price_egp"]
    if reference_price <= cheapest["price_egp"]:
        return None
    discount = (reference_price - cheapest["price_egp"]) / reference_price * 100
    if discount < MIN_DISCOUNT_PERCENT:
        return None

    name = product.get("name") or product.get("title") or product.get("product_name")
    if not name:
        return None

    return {
        "name": name,
        "model_code": product.get("model_code"),
        "image": image_from_product_data(product),
        "price_egp": cheapest["price_egp"],
        "usual_price_egp": reference_price,
        "discount_percent": round(discount, 1),
        "saving_egp": round(reference_price - cheapest["price_egp"], 2),
        "store": cheapest["store"],
        "link": cheapest.get("link"),
        "offers_count": len(offers),
        "offers": offers,
        "price_basis": "second_lowest_current_store_offer",
        "source": "Arkhas Feen API",
        "deal_note": "مقارنة بأقل سعر متاح في متجر تاني لنفس المنتج؛ مش متوسط تاريخي."
    }


async def build_snapshot():
    headers = {"Accept": "application/json", "User-Agent": "KASBAN-daily-deals/1.1"}
    semaphore = asyncio.Semaphore(5)

    async with httpx.AsyncClient(timeout=18, headers=headers, follow_redirects=True) as client:
        async def one_search(term):
            async with semaphore:
                try:
                    response = await client.get(API + "/search", params={"q": term, "limit": 10})
                    if response.status_code != 200:
                        return []
                    return products_from(response.json())
                except Exception:
                    return []

        batches = await asyncio.gather(*(one_search(term) for term in SEARCH_TERMS))

    unique = {}
    for batch in batches:
        for product in batch:
            if not isinstance(product, dict):
                continue
            key = str(product.get("model_code") or product.get("name") or product.get("title") or "").strip().lower()
            if key:
                unique[key] = product

    deals = []
    product_by_key = {}
    for key, product in unique.items():
        deal = make_deal(product)
        if deal:
            deals.append(deal)
            product_by_key[key] = product

    deals.sort(key=lambda item: (-item["discount_percent"], item["price_egp"]))
    selected = deals[:MAX_DEALS]

    # Resolve missing images only for the strongest deals, in parallel.
    image_jobs = []
    image_deals = []
    for deal in selected[:IMAGE_LIMIT]:
        if not deal.get("image"):
            key = str(deal.get("model_code") or deal.get("name") or "").strip().lower()
            product = product_by_key.get(key)
            if product:
                image_jobs.append(product_image(product))
                image_deals.append(deal)
    if image_jobs:
        resolved = await asyncio.gather(*image_jobs, return_exceptions=True)
        for deal, image in zip(image_deals, resolved):
            if isinstance(image, str):
                deal["image"] = image

    now = int(time.time())
    return {
        "brand": "KASBAN",
        "source": "Arkhas Feen API",
        "updated_at": now,
        "updated_at_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "count": len(selected),
        "method": "أقل سعر مقارنة بالسعر المتاح في ثاني أرخص متجر لنفس المنتج.",
        "history_note": "دي مقارنة بين الأسعار المتاحة دلوقتي، مش متوسط تاريخي لـ30 يوم.",
        "filters": {
            "minimum_distinct_stores": MIN_STORES,
            "minimum_price_gap_percent": MIN_DISCOUNT_PERCENT,
            "searched_categories": len(SEARCH_TERMS)
        },
        "deals": selected
    }


async def github_get_file(client, token):
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{SNAPSHOT_PATH}"
    response = await client.get(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json"
    })
    if response.status_code == 200:
        return response.json().get("sha")
    if response.status_code == 404:
        return None
    raise HTTPException(502, f"GitHub رجّع خطأ أثناء قراءة ملف العروض: HTTP {response.status_code}")


async def save_snapshot_to_github(payload):
    token = os.getenv("KASBAN_GITHUB_TOKEN", "")
    if not token:
        raise HTTPException(503, "ناقص إعداد KASBAN_GITHUB_TOKEN في Vercel.")
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{SNAPSHOT_PATH}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"
    }
    content = base64.b64encode(
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    ).decode("ascii")
    async with httpx.AsyncClient(timeout=15, headers=headers) as client:
        sha = await github_get_file(client, token)
        body = {"message": "Update KASBAN daily deals", "content": content}
        if sha:
            body["sha"] = sha
        response = await client.put(url, json=body)
    if response.status_code not in (200, 201):
        raise HTTPException(502, f"مش عارفين نحفظ لقطة النهارده على GitHub (HTTP {response.status_code}).")
    return response.json()


@router.get("/api/deals")
async def daily_deals():
    raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/{SNAPSHOT_PATH}"
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
        response = await client.get(raw_url, params={"v": int(time.time())})
    if response.status_code == 404:
        raise HTTPException(503, "لسه أول تحديث يومي متعملش. شغّل تحديث العروض من Vercel.")
    if response.status_code != 200:
        raise HTTPException(502, f"مش قادرين نقرأ ملف العروض المحفوظ (HTTP {response.status_code}).")
    try:
        return response.json()
    except Exception:
        raise HTTPException(502, "ملف العروض المحفوظ محتاج يتبني من جديد.")


@router.get("/api/deals/refresh")
async def refresh_daily_deals(authorization: str = Header(default="")):
    secret = os.getenv("CRON_SECRET", "")
    if not secret or authorization != f"Bearer {secret}":
        raise HTTPException(401, "مش مسموح بتشغيل تحديث العروض.")
    payload = await build_snapshot()
    await save_snapshot_to_github(payload)
    return {"ok": True, "count": payload["count"], "updated_at": payload["updated_at_iso"]}
