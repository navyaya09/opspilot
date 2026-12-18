"""Process-wide fault-injection state, toggled through /admin/chaos and applied by middleware."""

import random
import threading

from app.metrics import CHAOS_FAULT_ACTIVE, CHAOS_FAULTS
from app.schemas import ChaosConfig, ChaosStatus

# Safety cap so a forgotten leak cannot exhaust the host; container limits will usually bite first.
MAX_LEAK_BYTES = 512 * 1024 * 1024

# What the simulated faults write to the logs. They copy the real failures exactly, so logs and
# metrics can't tell a simulated fault from a real one (this keeps the Phase 3/5 agent benchmark
# fair). The per-request "chaos" log field is the only marker, kept for humans.
SIMULATED_DB_ERROR = (
    "(psycopg.OperationalError) connection failed: connection to server at \"postgres\", "
    "port 5432 failed: Connection refused"
)
SIMULATED_APP_ERROR = "RuntimeError: unexpected error while processing request"


class ChaosState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._config = ChaosConfig()
        self._leaked: list[bytes] = []
        self._leaked_bytes = 0

    @property
    def config(self) -> ChaosConfig:
        return self._config

    def update(self, config: ChaosConfig) -> None:
        with self._lock:
            self._config = config
            self._publish()

    def reset(self) -> None:
        """Disable every fault and free the leaked memory."""
        with self._lock:
            self._config = ChaosConfig()
            self._leaked.clear()
            self._leaked_bytes = 0
            self._publish()

    def should_fail(self) -> bool:
        rate = self._config.error_rate
        return rate > 0 and random.random() < rate

    def leak(self) -> None:
        size = self._config.leak_kb_per_request * 1024
        if size <= 0:
            return
        with self._lock:
            if self._leaked_bytes + size > MAX_LEAK_BYTES:
                return
            # b"x" * n writes every byte, so the memory is really resident (unlike calloc'd zeros).
            self._leaked.append(b"x" * size)
            self._leaked_bytes += size

    def active_faults(self) -> list[str]:
        cfg = self._config
        flags = {
            "latency": cfg.latency_ms > 0,
            "errors": cfg.error_rate > 0,
            "memory_leak": cfg.leak_kb_per_request > 0,
            "db_down": cfg.db_down,
        }
        return [fault for fault in CHAOS_FAULTS if flags[fault]]

    def status(self) -> ChaosStatus:
        return ChaosStatus(
            **self._config.model_dump(),
            leaked_kb=self._leaked_bytes // 1024,
            active_faults=self.active_faults(),
        )

    def _publish(self) -> None:
        active = set(self.active_faults())
        for fault in CHAOS_FAULTS:
            CHAOS_FAULT_ACTIVE.labels(fault=fault).set(1 if fault in active else 0)


state = ChaosState()
