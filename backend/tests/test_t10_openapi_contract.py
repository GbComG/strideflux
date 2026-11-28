"""T10-B：实际 FastAPI OpenAPI 与 docs/contracts/openapi.yaml 的训练指标契约对齐。"""

from __future__ import annotations

from pathlib import Path

import yaml

from app.main import app

ROOT = Path(__file__).resolve().parents[2]


def test_actual_openapi_has_training_metric_routes():
    schema = app.openapi()
    load = schema["paths"]["/api/v1/training-metrics/load"]["get"]
    status = schema["paths"]["/api/v1/training-metrics/status"]["get"]

    load_params = {p["name"]: p for p in load["parameters"]}
    assert {"start_date", "end_date"} <= set(load_params)
    assert load_params["start_date"].get("required") is True
    assert load_params["end_date"].get("required") is True
    assert any(p["name"] == "date" for p in status["parameters"])
    assert "TrainingLoadOut" in schema["components"]["schemas"]
    assert "TrainingStatusOut" in schema["components"]["schemas"]
    assert "raw_ref" not in str(schema["components"]["schemas"]["TrainingLoadDayOut"])


def test_yaml_contract_declares_same_routes_and_status_enum():
    doc = yaml.safe_load((ROOT / "docs" / "contracts" / "openapi.yaml").read_text("utf-8"))
    assert "/training-metrics/load" in doc["paths"]
    assert "/training-metrics/status" in doc["paths"]
    assert doc["components"]["schemas"]["TrainingMetricStatus"]["enum"] == [
        "ok", "insufficient_data", "empty",
    ]
    assert "TrainingLoadResponse" in doc["components"]["schemas"]
