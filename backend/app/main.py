import os
import logging
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

from app.admin.routes import router as admin_router
from app.brokers.routes import router as brokers_router
from app.intel.routes import router as intel_router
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

# force=True: the hosting runtime may set up logging first; without it our INFO lines never show.
logging.basicConfig(level=logging.INFO, format='{"t":"%(asctime)s","lvl":"%(levelname)s","msg":"%(message)s"}',
                    force=True)
log = logging.getLogger("app")
for noisy in ("httpx", "httpcore", "alembic.runtime.plugins"):
    logging.getLogger(noisy).setLevel(logging.WARNING)  # keeps request URLs and plugin chatter out of the logs
timing_log = logging.getLogger("app.timing")
_STARTED = time.monotonic()
_first_request = True


DATABASE_DOWN = "Forex AI is down for maintenance right now. Your account and data are safe. Please try again later."


def _rotate_keys() -> None:
    try:
        from app.core.crypto import rotate_saved_tokens
        from app.db.session import get_db
        gen = get_db()
        db = next(gen)
        try:
            rotate_saved_tokens(db)
        finally:
            db.close()
    except Exception:
        log.exception("moving saved broker keys to ENCRYPTION_KEY failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Preview builds share the live database, so only the live (production) build may change its tables.
    if get_settings().auto_migrate and os.environ.get("VERCEL_ENV", "production") == "production":
        try:
            from app.db.migrate import upgrade_head
            upgrade_head()
        except Exception:  # the app still starts; /api/health will show the database problem
            log.exception("automatic migration failed")
        # Move saved broker keys to ENCRYPTION_KEY when it is set (no-op otherwise, and once done). Done in the
        # background so the server answers sooner after waking.
        threading.Thread(target=_rotate_keys, name="key-move", daemon=True).start()
    # Always-on server: the job worker runs as a thread. Serverless (Vercel): jobs run from /api/cron/tick.
    if get_settings().run_worker:
        from app.jobs import worker
        from app.system import autorun
        worker.start_thread()
        autorun.start_thread()  # does nothing until the owner presses Start on the Admin page
        yield
        autorun.stop_thread()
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
        global _first_request
        cold, _first_request = _first_request, False
        t0 = time.monotonic()
        response = await call_next(request)
        ms = round((time.monotonic() - t0) * 1000)
        # One short line per request (no query string, no body) so slow pages can be found in the logs.
        timing_log.info("%s %s %s %dms%s", request.method, request.url.path, response.status_code, ms,
                        f" cold_start (instance up {round((t0 - _STARTED) * 1000)}ms)" if cold else "")
        response.headers["Server-Timing"] = f"app;dur={ms}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(OperationalError)
    async def database_down(request: Request, exc: OperationalError):
        log.warning("database unavailable on %s: %s", request.url.path, str(exc).splitlines()[0][:200])
        return JSONResponse(status_code=503, content={"detail": DATABASE_DOWN, "code": "database_unavailable"})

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
    app.include_router(admin_router)
    app.include_router(brokers_router)
    app.include_router(intel_router)
    return app


app = create_app()
