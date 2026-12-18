import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.ai.routes import router as ai_router
from app.analysis.routes import router as analysis_router
from app.auth.routes import router as auth_router
from app.calendar.routes import router as calendar_router
from app.lab.custom import router as custom_router
from app.lab.routes import router as lab_router
from app.notify.routes import router as push_router
from app.system.cron import router as cron_router
from app.trading.routes import router as trading_router
from app.core.config import get_settings
from app.market_data.routes import router as market_router
from app.system.routes import router as system_router

logging.basicConfig(level=logging.INFO, format='{"t":"%(asctime)s","lvl":"%(levelname)s","msg":"%(message)s"}')
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if get_settings().auto_migrate:
        try:
            from app.db.migrate import upgrade_head
            upgrade_head()
        except Exception:  # the app still starts; /api/health will show the database problem
            log.exception("automatic migration failed")
    # Always-on server: the job worker runs as a thread. Serverless (Vercel): jobs run from /api/cron/tick.
    if get_settings().run_worker:
        from app.jobs import worker
        worker.start_thread()
        yield
        worker.stop()
    else:
        yield


def create_app() -> FastAPI:
    s = get_settings()
    is_prod = s.environment != "development"
    app = FastAPI(
        lifespan=lifespan,
        title="Forex AI Platform API",
        docs_url=None if is_prod else "/api/docs",
        openapi_url=None if is_prod else "/api/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("Unhandled error on %s", request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Something went wrong on the server."})

    app.include_router(system_router)
    app.include_router(auth_router)
    app.include_router(market_router)
    app.include_router(analysis_router)
    app.include_router(calendar_router)
    app.include_router(custom_router)
    app.include_router(lab_router)
    app.include_router(trading_router)
    app.include_router(ai_router)
    app.include_router(push_router)
    app.include_router(cron_router)
    return app


app = create_app()
