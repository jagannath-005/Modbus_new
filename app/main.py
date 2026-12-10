import base64
from contextlib import asynccontextmanager
from pathlib import Path
import secrets

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.config import get_settings
from app.db.session import init_db

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _is_valid_basic_auth(auth_header: str | None, expected_user: str, expected_password: str) -> bool:
    """Verify HTTP Basic credentials with constant-time comparison."""
    if not auth_header or not auth_header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
        username, password = decoded.split(":", 1)
    except Exception:
        return False
    return secrets.compare_digest(username, expected_user) and secrets.compare_digest(
        password, expected_password
    )


def create_app(target_engine=None) -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        init_db(target_engine=target_engine)
        yield

    application = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

    @application.middleware("http")
    async def optional_basic_auth_guard(request: Request, call_next):
        active_settings = get_settings()
        expected_pw = (active_settings.app_access_password or "").strip()
        if expected_pw and request.url.path != "/api/health":
            expected_user = (active_settings.app_access_username or "admin").strip()
            if not _is_valid_basic_auth(request.headers.get("authorization"), expected_user, expected_pw):
                return Response(
                    content="Authentication required.",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Modbus Registry"'},
                )
        return await call_next(request)

    application.include_router(api_router)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    def serve_index():
        return FileResponse(STATIC_DIR / "index.html")

    return application


app = create_app()
