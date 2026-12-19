# Deploying the demo

Database on Neon, API on Render, frontend on Vercel, all on free plans. Deploy in this order, because each step needs the address from the one before.

## 1. Database (Neon)

1. Create a project and copy its connection string (`postgresql://...`).
2. Treat that string as a password. Never commit it.

## 2. Demo data (your machine)

OCR is slow on a free server, so fill the database from your own machine. It needs Tesseract installed.

```bash
cd backend
read -rs DATABASE_URL && export DATABASE_URL   # paste the string, press Enter; it is not shown or saved
export FILE_STORAGE=database
python scripts/init_db.py
python scripts/seed_demo.py
unset DATABASE_URL FILE_STORAGE
```

To restore the demo after visitors have used it, do the same with `python scripts/seed_demo.py --reset`. That deletes everything in the demo tenant first.

## 3. API (Render)

1. New > Blueprint, then pick this repository. Render reads `render.yaml`.
2. Enter `DATABASE_URL` (the Neon string). For `CORS_ORIGINS`, enter `http://localhost:3000` for now.
3. When it is live, open `https://<your-api>.onrender.com/health`. It should return `{"status":"ok"}`.

## 4. Frontend (Vercel)

1. Import the repository and set **Root Directory** to `frontend`.
2. Add the environment variable `NEXT_PUBLIC_API_URL` with your Render address. It is read at build time, so redeploy if you change it.
3. Deploy, then copy the Vercel address.

## 5. Connect the two

In Render, set `CORS_ORIGINS` to the Vercel address exactly (`https://...`, no path). Render restarts the API.

## Check it

Open the site, download a sample receipt, upload it, approve it, then download a sample statement on the Reconciliation page and upload that. The Metrics page should change.

## What to expect

- **Slow first load.** A free Render service sleeps after 15 minutes without traffic and takes about a minute to wake. Open the site shortly before showing it to someone.
- **No login.** Anyone with the link can see and change the demo data. `DEMO_MODE=true` caps the number of invoices (`DEMO_MAX_INVOICES`, default 300) and the statement size. Do not use real invoices or bank data.
- **Not production.** Real use would need authentication, rate limiting, proper migrations and a job queue.
