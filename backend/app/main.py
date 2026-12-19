import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.routes import demo, erp, invoices, metrics, reconcile, review

app = FastAPI(title="AP Last-Mile Pipeline API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    # Comma-separated, e.g. CORS_ORIGINS=https://my-app.vercel.app. Open by default for local use.
    allow_origins=[o.strip().rstrip("/") for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(invoices.router, prefix="/invoices", tags=["invoices"])
app.include_router(review.router, prefix="/review", tags=["review"])
app.include_router(erp.router, prefix="/erp", tags=["erp"])
app.include_router(reconcile.router, prefix="/reconcile", tags=["reconcile"])
app.include_router(metrics.router, prefix="/metrics", tags=["metrics"])
app.include_router(demo.router, prefix="/demo", tags=["demo"])


@app.get("/health")
def health():
    return {"status": "ok"}
