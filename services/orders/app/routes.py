"""HTTP endpoints: probes, metrics, products, orders and the chaos admin API."""

import logging
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import db
from app.chaos import SIMULATED_DB_ERROR
from app.chaos import state as chaos
from app.config import settings
from app.metrics import ORDERS_CREATED, ORDERS_REJECTED
from app.models import Order, Product
from app.schemas import ChaosConfig, ChaosStatus, OrderCreate, OrderOut, ProductCreate, ProductOut

logger = logging.getLogger("orders.routes")
router = APIRouter()


# --- probes and metrics -------------------------------------------------------------------


@router.get("/health")
def health() -> dict:
    """Liveness: the process is up. Deliberately does not touch the database."""
    return {"status": "ok", "service": settings.service_name}


@router.get("/ready")
def ready() -> JSONResponse:
    """Readiness: the service can reach its database."""
    try:
        if chaos.config.db_down:
            error = SIMULATED_DB_ERROR  # simulated outage: same log line and response as a real one
        else:
            db.init_schema()  # no-op once done; finishes setup if the DB was down at startup
            with db.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            error = None
    except SQLAlchemyError as exc:
        error = str(exc).splitlines()[0]
    if error:
        logger.warning("readiness check failed", extra={"error": error})
        return JSONResponse(
            {"status": "unavailable", "database": "unreachable"},
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return JSONResponse({"status": "ready", "database": "ok"})


@router.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


# --- products -----------------------------------------------------------------------------


@router.post("/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(payload: ProductCreate, session: Session = Depends(db.get_db)) -> Product:
    product = Product(**payload.model_dump())
    session.add(product)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, f"product '{payload.name}' already exists")
    logger.info("product created", extra={"product_id": product.id, "product_name": product.name})
    return product


@router.get("/products", response_model=list[ProductOut])
def list_products(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: Session = Depends(db.get_db),
) -> list[Product]:
    query = select(Product).order_by(Product.id).limit(limit).offset(offset)
    return list(session.scalars(query))


@router.get("/products/{product_id}", response_model=ProductOut)
def get_product(product_id: int, session: Session = Depends(db.get_db)) -> Product:
    product = session.get(Product, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "product not found")
    return product


# --- orders -------------------------------------------------------------------------------


@router.post("/orders", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
def create_order(payload: OrderCreate, session: Session = Depends(db.get_db)) -> Order:
    # Lock the product row until commit so concurrent orders cannot oversell the same stock.
    # (SQLite has no row locks and ignores this; Postgres honours it.)
    product = session.scalars(
        select(Product).where(Product.id == payload.product_id).with_for_update()
    ).first()

    if product is None:
        session.rollback()
        ORDERS_REJECTED.labels(reason="unknown_product").inc()
        raise HTTPException(status.HTTP_404_NOT_FOUND, "product not found")

    if product.stock < payload.quantity:
        available = product.stock
        session.rollback()
        ORDERS_REJECTED.labels(reason="insufficient_stock").inc()
        logger.info(
            "order rejected",
            extra={
                "reason": "insufficient_stock",
                "product_id": payload.product_id,
                "requested": payload.quantity,
                "available": available,
            },
        )
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"insufficient stock: requested {payload.quantity}, available {available}",
        )

    product.stock -= payload.quantity
    order = Order(product_id=product.id, quantity=payload.quantity)
    session.add(order)
    session.commit()

    ORDERS_CREATED.inc()
    logger.info(
        "order created",
        extra={"order_id": order.id, "product_id": order.product_id, "quantity": order.quantity},
    )
    return order


@router.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int, session: Session = Depends(db.get_db)) -> Order:
    order = session.get(Order, order_id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found")
    return order


# --- chaos admin --------------------------------------------------------------------------


def require_chaos_token(x_chaos_token: str | None = Header(default=None)) -> None:
    if not settings.chaos_token:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "chaos admin is disabled: CHAOS_TOKEN is not set"
        )
    if x_chaos_token is None or not secrets.compare_digest(
        x_chaos_token.encode(), settings.chaos_token.encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or missing X-Chaos-Token")


admin = APIRouter(prefix="/admin/chaos", tags=["chaos"], dependencies=[Depends(require_chaos_token)])


@admin.get("", response_model=ChaosStatus)
def get_chaos() -> ChaosStatus:
    return chaos.status()


@admin.post("", response_model=ChaosStatus)
def set_chaos(config: ChaosConfig) -> ChaosStatus:
    chaos.update(config)
    logger.warning("chaos config updated", extra={"chaos": config.model_dump()})
    return chaos.status()


@admin.delete("", response_model=ChaosStatus)
def reset_chaos() -> ChaosStatus:
    chaos.reset()
    logger.warning("chaos reset")
    return chaos.status()


router.include_router(admin)
