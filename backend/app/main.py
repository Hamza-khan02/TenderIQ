"""FastAPI application. Run with:  uvicorn app.main:app --reload --port 8000"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.routes import public, router
from .config import get_config
from .db import get_engine
from .engine import ENGINE_ROOT, seed_download_cache

log = logging.getLogger("dgmarket_ai")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    cfg = get_config()
    get_engine()
    copied = seed_download_cache()
    log.warning("DGMarket AI started: AI mode=%s (%s); engine=%s; %d cached attachments copied",
                cfg.ai_mode, cfg.ai_mode_reason, ENGINE_ROOT, copied)
    yield


def create_app() -> FastAPI:
    cfg = get_config()
    app = FastAPI(title="DGMarket AI", version="0.1.0", lifespan=lifespan,
                  description="Chat + extraction API around the tender_extractor engine and the Claude API.")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(public)
    app.include_router(router)
    return app


app = create_app()
