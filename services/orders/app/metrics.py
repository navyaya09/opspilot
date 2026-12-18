"""Prometheus metrics, registered on the default registry (which also exports process_* metrics,
such as resident memory, useful for watching the memory-leak fault)."""

from prometheus_client import Counter, Gauge, Histogram

CHAOS_FAULTS = ("latency", "errors", "memory_leak", "db_down")
REJECTION_REASONS = ("unknown_product", "insufficient_stock")

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests handled, by method, route template and status code.",
    ["method", "path", "status"],
)
HTTP_REQUEST_DURATION = Histogram(
    "http_request_duration_seconds",
    "HTTP request latency in seconds, by method and route template.",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
ORDERS_CREATED = Counter("orders_created_total", "Orders successfully created.")
ORDERS_REJECTED = Counter("orders_rejected_total", "Orders rejected, by reason.", ["reason"])
CHAOS_FAULT_ACTIVE = Gauge(
    "chaos_fault_active", "1 while a chaos fault is enabled, else 0.", ["fault"]
)

# Pre-create label sets so these series exist (at 0) before anything happens.
for _reason in REJECTION_REASONS:
    ORDERS_REJECTED.labels(reason=_reason)
for _fault in CHAOS_FAULTS:
    CHAOS_FAULT_ACTIVE.labels(fault=_fault).set(0)
