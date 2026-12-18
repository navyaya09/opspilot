import json
import logging

from app.logging_config import JsonFormatter


def test_json_formatter_emits_one_line_with_extra_fields():
    record = logging.LogRecord("orders", logging.INFO, __file__, 1, "order %s", ("created",), None)
    record.order_id = 42

    line = JsonFormatter("orders").format(record)

    assert "\n" not in line
    payload = json.loads(line)
    assert payload["level"] == "INFO"
    assert payload["service"] == "orders"
    assert payload["msg"] == "order created"
    assert payload["order_id"] == 42
    assert payload["ts"].endswith("Z")
    assert "args" not in payload and "levelno" not in payload
