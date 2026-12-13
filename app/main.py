import os
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from app.routers import auth_stores, campaigns, commissions, links, samples, trends, insights


app = FastAPI(title="Affiliate Bridge Hub API")

raw_origins = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
if raw_origins:
    origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(auth_stores.router)
app.include_router(campaigns.router)
app.include_router(samples.router)
app.include_router(links.router)
app.include_router(commissions.router)
app.include_router(trends.router)
app.include_router(insights.router)

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "index.html"


@app.get("/", response_class=HTMLResponse)
def home():
    if not TEMPLATE_PATH.exists():
        raise HTTPException(
            status_code=404,
            detail=f"File template tidak ditemukan di: {TEMPLATE_PATH}",
        )
    return TEMPLATE_PATH.read_text(encoding="utf-8")