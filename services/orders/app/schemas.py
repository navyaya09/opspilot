"""Pydantic request/response models and their validation rules."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

ProductName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ProductCreate(BaseModel):
    name: ProductName
    price: Decimal = Field(gt=0, max_digits=10, decimal_places=2)
    stock: int = Field(ge=0)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    price: float  # JSON number for clients; stored exactly as NUMERIC(10, 2)
    stock: int


class OrderCreate(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(ge=1, le=100)


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    product_id: int
    quantity: int
    status: str
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def assume_utc(cls, value: datetime) -> datetime:
        # Timestamps are always written in UTC, but SQLite drops the offset on the way back.
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class ChaosConfig(BaseModel):
    """Faults applied to business endpoints. POSTing a config replaces the previous one."""

    latency_ms: int = Field(default=0, ge=0, le=30_000)
    error_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    leak_kb_per_request: int = Field(default=0, ge=0, le=10_240)
    db_down: bool = False


class ChaosStatus(ChaosConfig):
    leaked_kb: int
    active_faults: list[str]
