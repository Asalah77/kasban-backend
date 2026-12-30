from fastapi import APIRouter, HTTPException, Header
from bs4 import BeautifulSoup
import httpx, os, re, json, time, base64, statistics, asyncio
from urllib.parse import urlparse

router = APIRouter()
API = 'https://arkhasfeen.com/api/v1'
GITHUB_REPO = os.getenv('KASBAN_GITHUB_REPO', 'Asalah77/kasban-backend')
SNAPSHOT_PATH = 'data/daily-deals.json'
SEARCH_TERMS = [
    'iPhone', 'Samsung mobile', 'Samsung TV', 'laptop',
    'washing machine', 'refrigerator', 'air fryer', 'monitor'
]

def products_from(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ('products', 'results', 'items', 'data'):
            if isinstance(payload.get(key), list):
                return payload[key]
    return []

def safe_image_url(value):
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if value.startswith('//'):
        value = 'https:' + value
    if not value.startswith(('https://', 'http://')):
        return None
    host = (urlparse(value).hostname or '').lower()
    if not host or host in ('localhost', '127.0.0.1'):
        return None
    return value

def image_from_product_data(product):
    for key in ('image', 'image_url', 'thumbnail', 'thumbnail_url', 'main_image', 'photo'):
        value = product.get(key)
        if isinstance(value, list) and value:
            value = value[0]
        if isinstance(value, dict):
            value = value.get('url') or value.get('src')
        image = safe_image_url(value)
        if image:
            return image
    return None

def image_from_html(html, page_url):
    soup = BeautifulSoup(html, 'html.parser')
    for selector, attr in (
        ('meta[property="og:image"]', 'content'),
        ('meta[name="twitter:image"]', 'content'),
        ('meta[property="og:image:secure_url"]', 'content'),
    ):
        node = soup.select_one(selector)
        if node and node.get(attr):
            from urllib.parse import urljoin
            image = safe_image_url(urljoin(page_url, node.get(attr)))
            if image:
                return image

    # Product JSON-LD is a useful fallback when social metadata is absent.
    for node in soup.find_all('script', type='application/ld+json'):
        try:
            data = json.loads(node.string or node.get_text() or '{}')
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        for item in stack:
            if not isinstance(item, dict):
                continue
            typ = item.get('@type')
            if typ == 'Product' or (isinstance(typ, list) and 'Product' in typ):
                images = item.get('image')
                if isinstance(images, str):
                    images = [images]
                if isinstance(images, list):
                    for candidate in images:
                        if isinstance(candidate, dict):
                            candidate = candidate.get('url')
                        image = safe_image_url(candidate)
                        if image:
                            return image
    return None

async def product_image(product):
    image = image_from_product_data(product)
    if image:
        return image
    offers = product.get('offers') or []
    links = []
    for offer in offers:
        if isinstance(offer, dict):
            link = offer.get('link') or offer.get('url') or offer.get('product_url')
            if isinstance(link, str) and link.startswith(('https://', 'http://')):
                host = urlparse(link).hostname or ''
                if host and host not in ('localhost', '127.0.0.1') and link not in links:
                    links.append(link)
    # Try the first two store product pages, not arbitrary search-engine images.
    headers = {'User-Agent': 'Mozilla/5.0 (compatible; KASBAN product image resolver/1.0)', 'Accept': 'text/html'}
    async with httpx.AsyncClient(timeout=4, headers=headers, follow_redirects=True) as client:
        for link in links[:1]:
            try:
                response = await client.get(link)
                if response.status_code == 200 and 'text/html' in response.headers.get('content-type', ''):
                    image = image_from_html(response.text[:1_500_000], str(response.url))
                    if image:
                        return image
            except Exception:
                continue
    return None

def available_offers(product):
    raw = product.get('offers') or []
    if not isinstance(raw, list):
        return []
    offers, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            price = float(item.get('price_egp'))
        except (TypeError, ValueError):
            continue
        if price <= 0 or item.get('in_stock') is False:
            continue
        store = item.get('store') or 'متجر'
        key = (str(item.get('store_id') or store).lower(), price)
        if key in seen:
            continue
        seen.add(key)
        offers.append({
            'store': store,
            'store_id': item.get('store_id'),
            'price_egp': price,
            'in_stock': item.get('in_stock', True),
            'link': item.get('link') or item.get('url'),
            'checked_at': item.get('checked_at')
        })
    return sorted(offers, key=lambda item: item['price_egp'])

def make_deal(product):
    offers = available_offers(product)
    if len(offers) < 3:
        return None
    median = statistics.median([offer['price_egp'] for offer in offers])
    cheapest = offers[0]
    discount = (median - cheapest['price_egp']) / median * 100 if median else 0
    if discount < 8:
        return None
    name = product.get('name') or product.get('title') or product.get('product_name')
    if not name:
        return None
    return {
        'name': name,
        'model_code': product.get('model_code'),
        'image': image_from_product_data(product),
        'price_egp': cheapest['price_egp'],
        'usual_price_egp': round(median, 2),
        'discount_percent': round(discount, 1),
        'saving_egp': round(median - cheapest['price_egp'], 2),
        'store': cheapest['store'],
        'link': cheapest.get('link'),
        'offers_count': len(offers),
        'offers': offers,
        'price_basis': 'median_of_current_available_store_offers',
        'source': 'Arkhas Feen API'
    }

async def build_snapshot():
    headers = {'Accept': 'application/json', 'User-Agent': 'KASBAN-daily-deals/1.0'}
    async with httpx.AsyncClient(timeout=18, headers=headers, follow_redirects=True) as client:
        async def one_search(term):
            try:
                response = await client.get(API + '/search', params={'q': term, 'limit': 10})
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
            key = str(product.get('model_code') or product.get('name') or product.get('title') or '').strip().lower()
            if key:
                unique[key] = product
    deals = []
    for product in unique.values():
        deal = make_deal(product)
        if deal:
            deal['image'] = await product_image(product)
            deals.append(deal)
    deals.sort(key=lambda item: (-item['discount_percent'], item['price_egp']))
    # Resolve images only for the strongest 12 deals, concurrently, to fit serverless limits.
    top_deals = deals[:12]
    product_by_key = {
        str(p.get('model_code') or p.get('name') or p.get('title') or '').strip().lower(): p
        for p in unique.values()
    }
    image_tasks = []
    for deal in top_deals:
        key = str(deal.get('model_code') or deal.get('name') or '').strip().lower()
        product = product_by_key.get(key)
        image_tasks.append(product_image(product) if product else asyncio.sleep(0, result=None))
    images = await asyncio.gather(*image_tasks, return_exceptions=True)
    for deal, image in zip(top_deals, images):
        if isinstance(image, str):
            deal['image'] = image
    now = int(time.time())
    return {
        'brand': 'KASBAN',
        'source': 'Arkhas Feen API',
        'updated_at': now,
        'updated_at_iso': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now)),
        'count': min(len(deals), 30),
        'method': 'أقل سعر مقارنة بوسيط الأسعار الحالية لثلاثة متاجر أو أكتر.',
        'history_note': 'دي مقارنة بين الأسعار المتاحة دلوقتي، مش متوسط تاريخي لـ30 يوم.',
        'deals': deals[:30]
    }

async def github_get_file(client, token):
    url = f'https://api.github.com/repos/{GITHUB_REPO}/contents/{SNAPSHOT_PATH}'
    response = await client.get(url, headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json'})
    if response.status_code == 200:
        return response.json().get('sha')
    if response.status_code == 404:
        return None
    raise HTTPException(502, f'GitHub رجّع خطأ أثناء قراءة ملف العروض: HTTP {response.status_code}')

async def save_snapshot_to_github(payload):
    token = os.getenv('KASBAN_GITHUB_TOKEN', '')
    if not token:
        raise HTTPException(503, 'ناقص إعداد KASBAN_GITHUB_TOKEN في Vercel.')
    url = f'https://api.github.com/repos/{GITHUB_REPO}/contents/{SNAPSHOT_PATH}'
    headers = {
        'Authorization': f'Bearer {token}',
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28'
    }
    content = base64.b64encode(json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')).decode('ascii')
    async with httpx.AsyncClient(timeout=15, headers=headers) as client:
        sha = await github_get_file(client, token)
        body = {'message': 'Update KASBAN daily deals', 'content': content}
        if sha:
            body['sha'] = sha
        response = await client.put(url, json=body)
    if response.status_code not in (200, 201):
        raise HTTPException(502, f'مش عارفين نحفظ لقطة النهارده على GitHub (HTTP {response.status_code}).')
    return response.json()

@router.get('/api/deals')
async def daily_deals():
    raw_url = f'https://raw.githubusercontent.com/{GITHUB_REPO}/main/{SNAPSHOT_PATH}'
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
        response = await client.get(raw_url, params={'v': int(time.time())})
    if response.status_code == 404:
        raise HTTPException(503, 'لسه أول تحديث يومي متعملش. شغّل تحديث العروض من Vercel.')
    if response.status_code != 200:
        raise HTTPException(502, f'مش قادرين نقرأ ملف العروض المحفوظ (HTTP {response.status_code}).')
    try:
        return response.json()
    except Exception:
        raise HTTPException(502, 'ملف العروض المحفوظ محتاج يتبني من جديد.')

@router.get('/api/deals/refresh')
async def refresh_daily_deals(authorization: str = Header(default='')):
    secret = os.getenv('CRON_SECRET', '')
    if not secret or authorization != f'Bearer {secret}':
        raise HTTPException(401, 'مش مسموح بتشغيل تحديث العروض.')
    payload = await build_snapshot()
    await save_snapshot_to_github(payload)
    return {'ok': True, 'count': payload['count'], 'updated_at': payload['updated_at_iso']}
