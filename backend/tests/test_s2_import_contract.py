"""S2-A：导入 API（preview / execute / task）契约与实现对齐的回归测试。

只读契约与 Schema，不发起 HTTP 请求、不写入数据库；运行时行为由
`test_import_preview_api.py` / `test_import_execute_api.py` 覆盖。
本文件锁定一致性：openapi.yaml ↔ 路由 ↔ Pydantic 模型 ↔ schema.sql 枚举。
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = BACKEND_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_contracts as cc  # noqa: E402

IMPORT_PATH = "/data/import"
PREVIEW_PATH = "/data/import/preview"
TASK_PATH = "/data/import/{task}"


def _doc() -> dict:
    return yaml.safe_load(cc.OPENAPI_YAML.read_text(encoding="utf-8"))


def _required_fields(schema: dict) -> set[str]:
    return set(schema.get("required") or [])


def _form_schema(doc: dict, path: str) -> dict:
    return doc["paths"][path]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]


# ---------------------------------------------------------------------------
# A1 / A2：执行导入的成功响应与失效的 501
# ---------------------------------------------------------------------------


def test_import_execute_is_202_without_stale_501():
    doc = _doc()
    op = doc["paths"][IMPORT_PATH]["post"]
    responses = op["responses"]

    assert "202" in responses, "POST /data/import 实际返回 202"
    assert "501" not in responses, "执行导入已实现，契约不得再声明 501"
    assert "501" not in op["summary"], "摘要不得再写“当前实现返回 501”"
    ref = responses["202"]["content"]["application/json"]["schema"]["$ref"]
    assert ref == "#/components/schemas/ImportResult"


def test_import_execute_declares_real_error_responses():
    responses = _doc()["paths"][IMPORT_PATH]["post"]["responses"]
    assert responses["401"]["$ref"] == "#/components/responses/Unauthorized"
    assert responses["409"]["$ref"] == "#/components/responses/ImportConflict"
    assert responses["413"]["$ref"] == "#/components/responses/PayloadTooLarge"
    assert responses["422"]["$ref"] == "#/components/responses/ImportUnprocessable"
    assert responses["500"]["$ref"] == "#/components/responses/InternalError"


def test_import_request_body_requires_file():
    doc = _doc()
    for path in (IMPORT_PATH, PREVIEW_PATH):
        body = doc["paths"][path]["post"]["requestBody"]
        assert body["required"] is True
        media = _form_schema(doc, path)
        assert media["required"] == ["file"], f"{path}: file 必须声明为必填"
        assert media["properties"]["file"]["format"] == "binary"

    dry_run = _form_schema(doc, IMPORT_PATH)["properties"]["dry_run"]
    assert dry_run["default"] is False


def test_preview_and_task_responses_match_runtime_projection():
    doc = _doc()
    preview = doc["paths"][PREVIEW_PATH]["post"]["responses"]
    assert preview["200"]["content"]["application/json"]["schema"]["$ref"] == (
        "#/components/schemas/ImportPreview"
    )
    assert preview["422"]["$ref"] == "#/components/responses/ImportUnprocessable"

    task = doc["paths"][TASK_PATH]["get"]["responses"]
    assert "501" not in task, "任务查询已实现，契约不得声明 501"
    assert task["200"]["content"]["application/json"]["schema"]["$ref"] == (
        "#/components/schemas/ImportTask"
    )
    assert task["401"]["$ref"] == "#/components/responses/Unauthorized"
    assert task["404"]["$ref"] == "#/components/responses/NotFound"


def test_other_501_endpoints_keep_not_implemented_response():
    doc = _doc()
    assert "#/components/responses/NotImplemented" in str(doc), "共享的 501 组件不应被删除"
    # /data/export 已实现为 200 文件流：契约不得再对它声明 501（与实现一致）。
    export = doc["paths"]["/data/export"]["get"]["responses"]
    assert "200" in export and "501" not in export
    assert "501" in doc["paths"]["/data/quality"]["get"]["responses"]


# ---------------------------------------------------------------------------
# A2：422 的两种 detail 形状
# ---------------------------------------------------------------------------


def test_import_422_documents_both_detail_shapes_without_touching_global_error():
    doc = _doc()
    response = doc["components"]["responses"]["ImportUnprocessable"]
    assert response["content"]["application/json"]["schema"]["$ref"] == (
        "#/components/schemas/ImportValidationError"
    )

    schema = doc["components"]["schemas"]["ImportValidationError"]
    kinds = []
    for branch in schema["properties"]["detail"]["oneOf"]:
        if branch.get("type") == "array":
            assert branch["items"]["$ref"] == "#/components/schemas/ValidationIssue"
            kinds.append("array")
        elif branch.get("type") == "object":
            kinds.append("object")
    assert kinds == ["array", "object"], "detail 必须同时表达数组（参数校验）与对象（领域校验）"

    issue = doc["components"]["schemas"]["ValidationIssue"]
    assert _required_fields(issue) == {"loc", "msg", "type"}

    # 全局 Error 结构保持原样：不得为容纳数组而改写 detail
    error = doc["components"]["schemas"]["Error"]
    assert set(error["properties"]) == {"code", "message", "detail", "request_id"}
    assert error["properties"]["detail"]["type"] == "object"
    assert error["properties"]["detail"]["nullable"] is True
    assert "oneOf" not in error["properties"]["detail"]


def test_import_422_examples_stay_json_serialisable():
    examples = _doc()["components"]["responses"]["ImportUnprocessable"]["content"]["application/json"][
        "examples"
    ]
    assert set(examples) == {"array_detail", "object_detail"}
    array_value = examples["array_detail"]["value"]
    assert isinstance(array_value["detail"], list)
    assert set(array_value["detail"][0]) == {"loc", "msg", "type"}
    assert isinstance(examples["object_detail"]["value"]["detail"], dict)


# ---------------------------------------------------------------------------
# A1 / A3 / A4：Schema 必填项、默认值与边界
# ---------------------------------------------------------------------------


def test_schema_required_fields_match_pydantic_models():
    from app.schemas.imports import ImportIssue, ImportPreviewOut, ImportResultOut, ImportTaskOut

    schemas = _doc()["components"]["schemas"]

    def _pydantic_required(model: type) -> set[str]:
        return {name for name, field in model.model_fields.items() if field.is_required()}

    assert _required_fields(schemas["ImportPreview"]) == _pydantic_required(ImportPreviewOut)
    assert _required_fields(schemas["ImportResult"]) == _pydantic_required(ImportResultOut)
    assert _required_fields(schemas["ImportTask"]) == _pydantic_required(ImportTaskOut)
    assert _required_fields(schemas["ImportPreview"]["properties"]["issues"]["items"]) == (
        _pydantic_required(ImportIssue)
    )
    assert _required_fields(schemas["ImportResult"]["properties"]["errors"]["items"]) == {"row", "message"}

    # errors 在 Pydantic 侧有 default_factory=list，契约以 default: [] 表达
    assert "errors" not in _required_fields(schemas["ImportResult"])
    assert schemas["ImportResult"]["properties"]["errors"]["default"] == []


def test_issue_rows_and_error_cap_documented():
    from app.services.import_execution import MAX_ERROR_ITEMS

    schemas = _doc()["components"]["schemas"]
    assert schemas["ImportPreview"]["properties"]["issues"]["items"]["properties"]["row"]["minimum"] == 0
    assert schemas["ImportResult"]["properties"]["errors"]["items"]["properties"]["row"]["minimum"] == 0
    assert schemas["ImportResult"]["properties"]["errors"]["maxItems"] == MAX_ERROR_ITEMS
    assert schemas["ImportPreview"]["properties"]["issues"]["items"]["properties"]["level"]["enum"] == [
        "error",
        "warning",
        "info",
    ]


def test_dry_run_and_warning_boundary_documented():
    doc = _doc()
    result = doc["components"]["schemas"]["ImportResult"]["properties"]
    assert result["status"]["enum"] == ["succeeded", "partial", "failed", "dry_run"]
    assert "0" in result["sync_job_id"]["description"]
    assert "候选行数" in result["created"]["description"]

    description = doc["paths"][IMPORT_PATH]["post"]["description"]
    assert "零持久写入" in description
    assert "warning / info" in description
    assert "ImportedFile.error_summary" in description

    preview = doc["components"]["schemas"]["ImportPreview"]
    assert "零持久写入" in preview["description"]


def test_task_projection_documents_merged_source_and_trigger_scope():
    doc = _doc()
    task = doc["components"]["schemas"]["ImportTask"]
    assert "merged_count" in task["properties"]["merged"]["description"]
    get_description = doc["paths"][TASK_PATH]["get"]["description"]
    assert "trigger_type" in get_description, "任务查询当前不过滤 trigger_type，契约必须写明"


def test_import_task_enum_matches_schema_sql():
    tables = cc.parse_schema_sql(cc.SCHEMA_SQL)
    task = _doc()["components"]["schemas"]["ImportTask"]["properties"]

    def _values(column: str) -> list[str]:
        values = cc._enum_values(tables["sync_jobs"].columns[column]["raw_type"])
        assert values is not None, f"schema.sql sync_jobs.{column} 应为 ENUM"
        return values

    assert task["trigger_type"]["enum"] == _values("trigger_type")
    assert task["status"]["enum"] == _values("status")


# ---------------------------------------------------------------------------
# A7：契约检查器与路由一致性
# ---------------------------------------------------------------------------


def test_contract_checker_and_enums_pass():
    errors, _, _ = cc.check_openapi(cc.OPENAPI_YAML)
    assert errors == [], errors
    assert cc.check_enums(cc.parse_schema_sql(cc.SCHEMA_SQL), cc.OPENAPI_YAML) == []


def test_fastapi_generated_schema_agrees_with_contract():
    """路由 + Pydantic 实际生成的 OpenAPI 与手写契约在导入三操作上一致。"""
    from app.core.config import get_settings
    from app.main import create_app

    prefix = get_settings().API_V1_PREFIX
    generated = create_app().openapi()
    schemas = generated["components"]["schemas"]

    def _inline(ref: str) -> dict:
        return schemas[ref.rsplit("/", 1)[1]]

    execute = generated["paths"][f"{prefix}/data/import"]["post"]["responses"]
    assert "202" in execute and "501" not in execute
    generated_result = _inline(execute["202"]["content"]["application/json"]["schema"]["$ref"])
    assert set(generated_result["properties"]) == set(
        _doc()["components"]["schemas"]["ImportResult"]["properties"]
    )

    # 生成契约中的 X-User-Id 请求头必须与手写组件一致（optional header）
    execute_op = generated["paths"][f"{prefix}/data/import"]["post"]
    headers = [p for p in execute_op.get("parameters", []) if p.get("in") == "header"]
    assert [(p["name"], p.get("required")) for p in headers] == [("X-User-Id", False)]
    assert execute_op["requestBody"]["required"] is True

    task = generated["paths"][f"{prefix}/data/import/{{task}}"]["get"]["responses"]
    assert "501" not in task
    generated_task = _inline(task["200"]["content"]["application/json"]["schema"]["$ref"])
    assert set(generated_task["properties"]) == set(
        _doc()["components"]["schemas"]["ImportTask"]["properties"]
    )

    # FastAPI 自动生成的 422 detail 是数组（loc/msg/type），与契约的第一种形状一致
    detail = schemas["HTTPValidationError"]["properties"]["detail"]
    assert detail["type"] == "array"
    item = _inline(detail["items"]["$ref"])
    assert {"loc", "msg", "type"} <= set(item["properties"])


def test_import_routes_are_declared_and_implemented():
    _, _, contract_ops = cc.check_openapi(cc.OPENAPI_YAML)
    actual = cc.collect_app_routes()
    errors, _warnings = cc.compare_routes(contract_ops, actual)
    assert errors == [], errors

    for path in ("/data/import", "/data/import/preview", "/data/import/{}"):
        assert path in actual, f"路由未实现: {path}"
        assert path in contract_ops, f"契约未声明: {path}"


def test_missing_file_returns_array_detail_at_runtime(client, seeded_user):
    """A2 运行时证据：FastAPI 参数校验的 detail 是数组（不是对象）。"""
    from app.core.config import get_settings

    prefix = get_settings().API_V1_PREFIX
    for path in ("/data/import/preview", "/data/import"):
        response = client.post(f"{prefix}{path}", data={})
        assert response.status_code == 422, response.text
        body = response.json()
        assert body["code"] == "VALIDATION_ERROR"
        assert isinstance(body["detail"], list), f"{path}: detail 应为数组"
        assert any("file" in issue.get("loc", []) for issue in body["detail"])
        assert set(body["detail"][0]) == {"loc", "msg", "type"}

