from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse

from app import db, orchestrator, rfp_orchestrator
from app.config import DEFAULT_RADIUS_M, get_settings
from app.models import (
    FetchDistributorsResponse,
    RunConfig,
    SendRFPsRequest,
    SendRFPsResponse,
)
from app.services import imap_poller, recommendation
from app.services.geocoding import GeocodingError


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        db.init_rfp_tables()
    except Exception as e:  # noqa: BLE001 — logged, route handler will surface DB errors
        logger.warning("RFP table init failed: %s", e)

    imap_poller.start_background_task()
    try:
        yield
    finally:
        await imap_poller.stop_background_task()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "app": settings.app_name, "env": settings.env}

    @app.get("/fetch-distributors", response_model=FetchDistributorsResponse)
    async def fetch_distributors(
        address: str = Query(..., description="Full street address of the restaurant"),
        top_n: int = Query(3, ge=1, le=20),
        radius_produce_m: int = Query(DEFAULT_RADIUS_M["produce"], ge=1),
        radius_meat_m: int = Query(DEFAULT_RADIUS_M["meat"], ge=1),
        radius_seafood_m: int = Query(DEFAULT_RADIUS_M["seafood"], ge=1),
        radius_dairy_m: int = Query(DEFAULT_RADIUS_M["dairy"], ge=1),
        radius_dry_goods_m: int = Query(DEFAULT_RADIUS_M["dry_goods"], ge=1),
        radius_beverages_m: int = Query(DEFAULT_RADIUS_M["beverages"], ge=1),
        radius_specialty_m: int = Query(DEFAULT_RADIUS_M["specialty"], ge=1),
    ) -> FetchDistributorsResponse:
        cfg = RunConfig(
            address=address,
            top_n=top_n,
            radii_m={
                "produce": radius_produce_m,
                "meat": radius_meat_m,
                "seafood": radius_seafood_m,
                "dairy": radius_dairy_m,
                "dry_goods": radius_dry_goods_m,
                "beverages": radius_beverages_m,
                "specialty": radius_specialty_m,
            },
        )
        return await orchestrator.run(cfg)

    @app.post("/send-rfps", response_model=SendRFPsResponse)
    async def send_rfps(req: SendRFPsRequest = SendRFPsRequest()) -> SendRFPsResponse:
        return await rfp_orchestrator.run(req)

    @app.post("/poll-now")
    async def poll_now() -> dict:
        """Run one IMAP poll cycle on demand. Same code path as the background
        loop — useful for the demo flow where waiting 60s is annoying."""
        return await imap_poller.run_one_cycle()

    @app.get("/recommendations")
    async def recommendations(
        include_partial: bool = Query(False),
        price: float | None = Query(None, ge=0),
        lead_time: float | None = Query(None, ge=0),
        moq: float | None = Query(None, ge=0),
        payment: float | None = Query(None, ge=0),
        coverage: float | None = Query(None, ge=0),
    ) -> dict:
        weights = {
            k: v
            for k, v in {
                "price": price,
                "lead_time": lead_time,
                "moq": moq,
                "payment": payment,
                "coverage": coverage,
            }.items()
            if v is not None
        }
        return await asyncio.to_thread(
            recommendation.compute_recommendations,
            weights=weights or None,
            include_partial=include_partial,
        )

    @app.exception_handler(GeocodingError)
    async def _geocoding_handler(request: Request, exc: GeocodingError):
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"detail": f"Invalid address: {exc}"},
        )

    @app.exception_handler(orchestrator.EmptyMenuError)
    async def _empty_menu_handler(request: Request, exc: orchestrator.EmptyMenuError):
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"detail": str(exc)},
        )

    @app.exception_handler(orchestrator.AllProvidersFailedError)
    async def _providers_handler(request: Request, exc: orchestrator.AllProvidersFailedError):
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": str(exc)},
        )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=True,
    )
