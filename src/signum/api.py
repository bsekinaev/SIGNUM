from fastapi import FastAPI, Response, status
from pydantic import BaseModel

from signum.settings import Settings


class LiveResponse(BaseModel):
    status: str = "ok"
    scope: str = "api_process"


class ReadyResponse(BaseModel):
    status: str = "not_ready"
    reason: str = "monitoring_not_implemented"


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings if settings is not None else Settings()
    development = config.environment != "production"
    app = FastAPI(
        title="SIGNUM",
        version="0.1.0.dev0",
        docs_url="/docs" if development else None,
        redoc_url=None,
        openapi_url="/openapi.json" if development else None,
    )

    @app.get("/health/live", response_model=LiveResponse)
    def live(response: Response) -> LiveResponse:
        response.headers["Cache-Control"] = "no-store"
        return LiveResponse()

    @app.get(
        "/health/ready",
        response_model=ReadyResponse,
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
    def ready(response: Response) -> ReadyResponse:
        response.headers["Cache-Control"] = "no-store"
        return ReadyResponse()

    return app
