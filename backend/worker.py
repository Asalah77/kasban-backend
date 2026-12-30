"""Refresh saved search terms. Run periodically (e.g. every 6 hours).
Respect provider quotas: API docs state 60 requests/min and 1,000/day without a key.
"""
import asyncio, os, sqlite3, sys, time
from pathlib import Path
import httpx
ROOT=Path(__file__).resolve().parents[1]; DB=Path(os.getenv('KASBAN_DB',ROOT/'data'/'kasban.sqlite3'))
API='https://arkhasfeen.com/api/v1'
async def main():
    if not DB.exists(): print('No database yet; add searches through KASBAN first.'); return
    c=sqlite3.connect(DB); terms=[r[0] for r in c.execute('SELECT query FROM searches WHERE enabled=1').fetchall()]
    async with httpx.AsyncClient(timeout=25,headers={'Accept':'application/json','User-Agent':'KASBAN-price-comparison/0.1'}) as client:
        for q in terms:
            try:
                r=await client.get(API+'/search',params={'q':q,'limit':10})
                if r.status_code==429: print('Rate limited; stopping.'); break
                r.raise_for_status(); data=r.json(); rows=data if isinstance(data,list) else next((data.get(k,[]) for k in ('products','results','items','data') if isinstance(data.get(k),list)),[])
                now=int(time.time())
                for p in rows:
                    name=p.get('name') or p.get('title') or p.get('product_name') or p.get('model')
                    if name: c.execute('INSERT INTO products(name,query,payload,updated_at) VALUES(?,?,?,?) ON CONFLICT(name,query) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at',(name,q,__import__('json').dumps(p,ensure_ascii=False),now))
                c.execute('UPDATE searches SET last_run=? WHERE query=?',(now,q)); c.commit(); print(f'{q}: {len(rows)} results')
            except Exception as e: print(f'{q}: {e}')
            await asyncio.sleep(2)
    c.close()
if __name__=='__main__': asyncio.run(main())
