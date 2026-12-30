# KASBAN Backend (Render)

## Deploy
1. Create a GitHub repository named `kasban-backend`.
2. Upload the contents of this folder to the repository root (not the parent folder).
3. In Render choose New → Blueprint and connect the repository, or create a Web Service.
4. Build command: `pip install -r requirements.txt`
5. Start command: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
6. Health check: `/api/health`

After deploy, test `https://YOUR-SERVICE.onrender.com/api/health` and `/docs`.

## Important
- This backend uses SQLite in the app filesystem for this starter. On free ephemeral hosting, data may be lost on restart/redeploy. Connect persistent PostgreSQL/Supabase before relying on saved catalog data.
- The source API contract and returned fields must be verified against live responses before production use.
- `KASBAN_ALLOWED_ORIGINS` should contain the exact Netlify site origin. For a custom domain, add it as a comma-separated value.
