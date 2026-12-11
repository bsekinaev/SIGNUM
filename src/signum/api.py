import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status
from pydantic import BaseModel

from signum.ingestion import install_ingestion
from signum.protocol.models import ProtocolError
from signum.providers.config import configured_providers
from signum.runtime import LocalRuntime
from signum.settings import Settings
from signum.storage.delivery import Channel
from signum.storage.worker import Provider


class LiveResponse(BaseModel):
    status: str = "ok"
    scope: str = "api_process"


class ReadyResponse(BaseModel):
    status: str = "not_ready"
    reason: str = "monitoring_not_implemented"


def create_app(
    settings: Settings | None = None,
    *,
    test_providers: Mapping[Channel, Provider] | None = None,
) -> FastAPI:
    config = settings if settings is not None else Settings()
    if test_providers is not None and (
        config.environment != "test"
        or not config.enable_local_ingest
        or config.telegram_secret_file is not None
        or config.email_secret_file is not None
    ):
        raise ValueError("injected providers require isolated test mode")
    development = config.environment != "production"
    runtime: LocalRuntime | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal runtime
        if config.enable_local_ingest:
            if config.database_path is None:
                raise RuntimeError("explicit database required")
            providers = (
                test_providers if test_providers is not None else configured_providers(config)
            )
            runtime = await LocalRuntime.start(config.database_path, providers)
            app.state.runtime = runtime
        try:
            yield
        finally:
            if runtime is not None:
                await runtime.close()
                runtime = None
                app.state.runtime = None

    app = FastAPI(
        title="SIGNUM",
        version="0.1.0.dev0",
        docs_url="/docs" if development else None,
        redoc_url=None,
        openapi_url="/openapi.json" if development else None,
        lifespan=lifespan,
        redirect_slashes=False,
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
    async def ready(response: Response) -> ReadyResponse:
        response.headers["Cache-Control"] = "no-store"
        if runtime is None:
            return ReadyResponse()
        if not await runtime.ready():
            return ReadyResponse(reason="monitoring_unavailable")
        if not runtime.delivery_ready():
            return ReadyResponse(reason="delivery_unavailable")
        response.status_code = 200
        reason = "local_ingestion_only" if runtime.delivery is None else "local_delivery_enabled"
        return ReadyResponse(status="ready", reason=reason)

    @app.get(
        "/health/coverage",
        response_model=ReadyResponse,
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    )
    async def coverage(response: Response) -> ReadyResponse:
        response.headers["Cache-Control"] = "no-store"
        if runtime is None or not await runtime.ready():
            return ReadyResponse(reason="monitoring_unavailable")
        try:
            gap = await asyncio.to_thread(runtime.store.coverage_gap)
        except ProtocolError:
            return ReadyResponse(reason="coverage_unavailable")
        if gap is not None:
            return ReadyResponse(reason=gap)
        response.status_code = 200
        return ReadyResponse(status="ok", reason="no_recorded_history_gap")

    if config.enable_local_ingest:
        install_ingestion(app, lambda: runtime)

    return app
