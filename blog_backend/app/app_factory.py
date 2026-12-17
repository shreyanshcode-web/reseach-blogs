from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings
from app.db.database import Base, engine, run_startup_migrations
from app.db.ml_database import dispose_ml_db, init_ml_db
import app.models.analytics
import app.models.follow
import app.models.image
import app.models.moderation_log
import app.models.post
import app.models.user
import app.models.user_profile
import app.models.weekly_top
from app.ml.content_moderator import moderator
from app.services.media_storage import ensure_media_dirs
from app.services.timeline_events import timeline_event_bus
from app.services.timeline_service import timeline_service

logger = logging.getLogger(__name__)
settings = get_settings()


def _configured_cors_origins() -> list[str]:
    origins = {
        "http://localhost:3000",
        "http://localhost:4173",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:4173",
        "http://127.0.0.1:5173",
    }
    for raw in (settings.ALLOWED_ORIGINS, settings.FRONTEND_URL):
        for item in (raw or "").split(","):
            cleaned = item.strip().rstrip("/")
            if cleaned:
                origins.add(cleaned)
    return sorted(origins)


def create_app(
    *,
    title_suffix: str,
    routers: list,
    init_ml: bool = False,
    init_timeline: bool = False,
    init_media: bool = False,
):
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await run_startup_migrations()

        if init_media:
            ensure_media_dirs()

        if init_ml:
            await init_ml_db()
            try:
                moderator.load_or_train()
            except Exception as exc:
                logger.warning("Skipping local ML model preload: %s", exc)

        if init_timeline:
            await timeline_event_bus.start()
            from app.db.database import async_session
            async with async_session() as session:
                await timeline_service.warm_global_timeline(session)
                await session.commit()

        yield

        if init_timeline:
            await timeline_event_bus.stop()

        await engine.dispose()

        if init_ml:
            await dispose_ml_db()

    app = FastAPI(
        title=f"{settings.APP_NAME} - {title_suffix}",
        version="1.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=_configured_cors_origins(),
        allow_origin_regex=r"^https://([a-zA-Z0-9-]+\.)*vercel\.app$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    for router in routers:
        app.include_router(router)

    @app.get("/", tags=["Root"])
    async def root():
        return {
            "service": title_suffix.lower().replace(" ", "-"),
            "message": f"Welcome to {settings.APP_NAME} - {title_suffix}",
            "docs": "/docs",
            "health": "/health",
        }

    @app.get("/health", tags=["Health"])
    @app.get("/api/health", tags=["Health"])
    async def health():
        return {
            "status": "ok",
            "service": "reseach-blogs-api",
            "app": settings.APP_NAME,
            "timeline_cache": "redis" if timeline_event_bus.redis is not None else "disabled",
            "timeline_events": "kafka" if timeline_event_bus.producer is not None else "direct",
        }

    return app
