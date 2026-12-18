from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

SUPPORTED_EVENT_TYPES = (
    "sale",
    "sale_return",
    "expense",
    "purchase",
    "inventory_adjustment",
    "customer_debt",
    "debt_payment",
)

Language = str
EventType = Literal[
    "sale",
    "sale_return",
    "expense",
    "purchase",
    "inventory_adjustment",
    "customer_debt",
    "debt_payment",
]


class EventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_id: str = Field(min_length=1)
    language: str = Field(min_length=1)
    event_type: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)


class EventPayload(BaseModel):
    id: str
    event_type: str
    data: dict[str, Any]


class EventSuccessResponse(BaseModel):
    success: Literal[True] = True
    event: EventPayload
    message: str


class EventRecord(BaseModel):
    id: str
    event_type: str
    language: str
    data: dict[str, Any]
    created_at: str
    updated_at: str | None = None


class EventListResponse(BaseModel):
    success: Literal[True] = True
    items: list[EventRecord]
    total: int
    limit: int
    offset: int


class EventRecordResponse(BaseModel):
    success: Literal[True] = True
    event: EventRecord


class EventUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data: dict[str, Any]
    business_id: str | None = None


class EventUpdateResponse(BaseModel):
    success: Literal[True] = True
    event: EventRecord
    message: str


class EventDeleteResponse(BaseModel):
    success: Literal[True] = True
    event_id: str
    deleted_at: str
    message: str


class BulkDeleteEventsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool = False
    types: list[str] | None = None


class BulkDeleteEventsResponse(BaseModel):
    success: bool = True
    deleted_count: int
    types: list[str] | None = None
    deleted_at: str | None = None
    message: str


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_id: str = Field(min_length=1)
    language: str = Field(min_length=1)
    query: str = Field(min_length=1)


class QuerySuccessResponse(BaseModel):
    success: Literal[True] = True
    query_type: str
    result: dict[str, Any]
    message: str


class SalesTodayMetric(BaseModel):
    amount: int | float = 0
    currency: str = "ETB"
    count: int = 0


class ExpensesTodayMetric(BaseModel):
    amount: int | float = 0
    currency: str = "ETB"
    count: int = 0


class CustomerDebtBreakdown(BaseModel):
    customer: str
    amount: int | float
    currency: str = "ETB"


class CustomerDebtMetric(BaseModel):
    total: int | float = 0
    currency: str = "ETB"
    customers: list[CustomerDebtBreakdown] = Field(default_factory=list)


class LowStockItem(BaseModel):
    item: str
    quantity: int | float
    unit: str = "units"


class InventoryMetric(BaseModel):
    total_items: int = 0
    low_stock_count: int = 0
    items: list[LowStockItem] = Field(default_factory=list)
    all_items: list[LowStockItem] = Field(default_factory=list)


class RecentActivityItem(BaseModel):
    id: str
    type: str
    description: str
    amount: int | float | None = None
    currency: str | None = None
    timestamp: str


class DashboardResponse(BaseModel):
    sales_today: SalesTodayMetric
    expenses_today: ExpensesTodayMetric
    customer_debt: CustomerDebtMetric
    inventory: InventoryMetric
    recent_activity: list[RecentActivityItem] = Field(default_factory=list)
    currency_breakdown: dict[str, dict[str, int | float]] | None = None

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler):
        data = handler(self)
        if isinstance(data, dict) and data.get("currency_breakdown") is None:
            data.pop("currency_breakdown", None)
        return data
