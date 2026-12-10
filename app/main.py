from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import router as api_router
from app.config import get_settings
from app.db.session import init_db

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(target_engine=None) -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        init_db(target_engine=target_engine)
        yield

    application = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
    application.include_router(api_router)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    def serve_index():
        return FileResponse(STATIC_DIR / "index.html")

    return application


app = create_app()
