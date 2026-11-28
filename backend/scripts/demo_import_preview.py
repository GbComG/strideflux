"""P2-T1 预览端点的可复核演示：用真实 HTTP 端点（TestClient）跑样例文件并打印摘要。

用法（在 backend/ 下）：
    .venv\\Scripts\\python.exe scripts/demo_import_preview.py

说明：
- 只调用 `POST /api/v1/data/import/preview`，**不写任何表**（预览语义）；
- 样例文件位于 `samples/phase2/`，均带 `is_simulated` 标识，属模拟数据；
- 输出为 JSON 摘要，便于直接落 `evidence/phase2/` 作为证据。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402

PREVIEW_URL = "/api/v1/data/import/preview"
SAMPLES = PROJECT_ROOT / "samples" / "phase2"


def summarize(name: str, response) -> dict:
    body = response.json()
    result: dict = {"case": name, "http_status": response.status_code}
    if response.status_code != 200:
        result["code"] = body.get("code")
        result["message"] = body.get("message")
        result["detail"] = body.get("detail")
        return result
    issues = body.get("issues", [])
    result.update(
        {
            "detected_format": body.get("detected_format"),
            "encoding": body.get("encoding"),
            "total_rows": body.get("total_rows"),
            "mapping": body.get("mapping"),
            "sample_rows": len(body.get("sample_rows", [])),
            "issue_levels": {
                level: sum(1 for item in issues if item["level"] == level)
                for level in ("error", "warning", "info")
            },
            "file_level_issues": [item["message"] for item in issues if item["row"] == 0][:6],
            "row_issues": [
                {"row": item["row"], "field": item["field"], "level": item["level"], "message": item["message"]}
                for item in issues
                if item["row"] > 0
            ][:6],
        }
    )
    return result


def post(client: TestClient, filename: str, content: bytes, mapping: dict | None, format_hint: str | None = None):
    data = {}
    if mapping is not None:
        data["mapping"] = json.dumps(mapping, ensure_ascii=False)
    if format_hint:
        data["format"] = format_hint
    return client.post(PREVIEW_URL, files={"file": (filename, content, "application/octet-stream")}, data=data)


def main() -> int:
    csv_text = (SAMPLES / "import_demo.csv").read_text(encoding="utf-8")
    cases: list[dict] = []
    with TestClient(create_app()) as client:
        cases.append(summarize("CSV + 单位=公里", post(client, "import_demo.csv", csv_text.encode("utf-8"), {"units": {"distance": "km"}})))
        cases.append(summarize("CSV + 单位未确认（应拒绝换算）", post(client, "import_demo.csv", csv_text.encode("utf-8"), None)))
        cases.append(summarize("CSV(GBK) + 单位=公里", post(client, "import_demo_gbk.csv", csv_text.encode("gbk"), {"units": {"distance": "km"}})))
        cases.append(
            summarize(
                "CSV 异常样例",
                post(client, "import_issues.csv", (SAMPLES / "import_issues.csv").read_text(encoding="utf-8").encode("utf-8"), {"units": {"distance": "km"}}),
            )
        )
        cases.append(
            summarize(
                "JSON {data:[...]}",
                post(client, "import_demo.json", (SAMPLES / "import_demo.json").read_bytes(), {"units": {"distance": "km"}}, "json"),
            )
        )
        cases.append(
            summarize(
                "缺必需列（应 422）",
                post(client, "missing.csv", "开始时间,时长\n2026-11-01 07:30:00,30:00\n".encode("utf-8"), {"units": {"distance": "km"}}),
            )
        )

    print(json.dumps({"cases": cases}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
