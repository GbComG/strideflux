"""Interactive owner CLI for V1.0 Stage A real acceptance via audit_acceptance_tool.

COROS 令牌复用 RunnerData 已有的 OAuth 授权与 DPAPI 存储：
- 已授权：`CorosOAuthService.get_access_token()` 在进程内取令牌（过期且有 refresh 时按既有逻辑刷新）；
- 未授权：给出一次性浏览器授权指引后退出，不在命令行索要 Token、不写证据文件；
- 令牌只存在于内存，不打印、不落盘、不进命令行参数。
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sys
from uuid import uuid4

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.adapters import coros_mcp_client, garmin_mcp_client
from app.adapters.coros_audit_evidence import AcceptanceEvidence, acceptance_evidence_root
from app.adapters.coros_query_devices_audit import DeviceApproval, audit_acceptance_tool
from app.adapters.real_acceptance_contract import acceptance_arguments, acceptance_tool
from app.services.coros_oauth import CorosOAuthError, CorosOAuthService

_GARMIN_DATE = "2026-10-06"
_COROS_WINDOW = {"startDate": "20260922", "endDate": "20260927"}
_PRESET_ARGUMENTS: dict[str, dict] = {
    "querySleepOverview": _COROS_WINDOW,
    "querySleepHrv": _COROS_WINDOW,
    "queryFitnessAssessmentOverview": {},
    "get_activities_by_date": {
        "start_date": _GARMIN_DATE,
        "end_date": _GARMIN_DATE,
        "page": 0,
        "page_size": 1,
        "activity_type": "running",
    },
    "get_sleep_data": {"date": _GARMIN_DATE},
    "get_hrv_data": {"date": _GARMIN_DATE, "return_timeseries": True},
    "get_lactate_threshold": {},
    "get_body_battery": {"start_date": _GARMIN_DATE, "end_date": _GARMIN_DATE},
    "get_recovery_time_remaining": {"date": _GARMIN_DATE},
}
_COROS_AUTH_HINT = (
    "COROS 尚未授权或授权已失效。\n"
    "请先完成一次性浏览器授权（无需手动输入任何 Token）：\n"
    "  1) 启动 Windows 桌面 RunnerData（127.0.0.1:8765）；\n"
    "  2) 在桌面浏览器的数据源页面点击「连接 COROS」，完成登录与授权；\n"
    "  3) 授权成功后回到本窗口重新运行同一条 Stage A 命令。\n"
    "授权只做一次；每次业务调用仍需要本窗口的逐工具审批短语。"
)


class CorosAuthUnavailable(RuntimeError):
    """COROS 令牌无法从既有授权中解析（缺失源/未授权/过期且无刷新）。"""

    def __init__(self, message: str, code: str = "AUTH_REQUIRED") -> None:
        super().__init__(message)
        self.code = code


def _coros_source(source_id: int | None) -> tuple[int, int]:
    """定位 Stage A 使用的 COROS 数据源，返回 ``(source_id, user_id)``（本地单用户）。"""
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.models.source import DataSource

    db = SessionLocal()
    try:
        stmt = select(DataSource).where(DataSource.source_type == "coros_mcp")
        if source_id is not None:
            stmt = stmt.where(DataSource.id == source_id)
        rows = list(db.scalars(stmt).all())
        if not rows:
            raise CorosAuthUnavailable(
                "尚未配置 COROS 数据源；请先在 RunnerData 中连接 COROS。", code="SOURCE_MISSING"
            )
        if len(rows) > 1:
            listing = ", ".join(f"id={row.id}({row.name})" for row in rows)
            raise CorosAuthUnavailable(
                f"存在多个 COROS 数据源（{listing}）；请用 --source-id 指定本次验收使用的一个。",
                code="SOURCE_AMBIGUOUS",
            )
        source = rows[0]
        return int(source.id), int(source.user_id)
    finally:
        db.close()


def resolve_coros_access_token(source_id: int | None = None) -> str:
    """从既有 OAuth 授权/DPAPI 存储获取访问令牌（仅内存，不打印）。"""
    db_id, user_id = _coros_source(source_id)
    service = CorosOAuthService()
    try:
        token = service.get_access_token(user_id, db_id)
    except CorosOAuthError as exc:
        raise CorosAuthUnavailable(str(exc), code=exc.code or "AUTH_REQUIRED") from None
    if not isinstance(token, str) or not token.strip():
        raise CorosAuthUnavailable("COROS 授权信息为空，请重新授权", code="AUTH_REQUIRED")
    return token.strip()


def build_arguments(args: argparse.Namespace) -> dict:
    """Build and validate exact Stage A arguments for the selected tool."""
    tool = args.tool
    if tool in _PRESET_ARGUMENTS:
        raw = dict(_PRESET_ARGUMENTS[tool])
    elif tool in {"get_activity", "get_activity_splits", "get_activity_fit_data"}:
        if args.activity_id is None:
            raise ValueError(f"--activity-id is required for {tool}")
        raw = {"activity_id": args.activity_id}
        if tool == "get_activity_fit_data":
            raw["include_records"] = True
    elif tool == "downloadActivityFitFiles":
        if not args.label_id or args.sport_type is None:
            raise ValueError("--label-id and --sport-type are required for downloadActivityFitFiles")
        raw = {"labelId": args.label_id, "sportType": args.sport_type, "limit": 1}
    else:
        raise ValueError(f"Unsupported tool: {tool}")
    return acceptance_arguments(tool, raw)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one owner-approved V1 acceptance tool call via audit_acceptance_tool.",
    )
    parser.add_argument("--tool", required=True, help="Target V1 acceptance tool name.")
    parser.add_argument("--activity-id", type=int, help="Garmin activity_id for detail/splits/fit.")
    parser.add_argument("--label-id", help="COROS labelId for downloadActivityFitFiles.")
    parser.add_argument("--sport-type", type=int, help="COROS sportType for downloadActivityFitFiles.")
    parser.add_argument("--source-id", type=int,
                        help="COROS 数据源 id（存在多个 COROS 源时必须指定）。")
    parser.add_argument("--purpose", help="Short audit purpose description.")
    parser.add_argument("--ttl-minutes", type=int, default=10, help="Approval expiry in minutes (1-60).")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not 1 <= args.ttl_minutes <= 60:
        print("Error: --ttl-minutes must be between 1 and 60", file=sys.stderr)
        return 2

    operation = f"v1_acceptance:{args.tool}"
    found = acceptance_tool(operation)
    if found is None:
        print(f"Error: unknown V1 acceptance tool: {args.tool}", file=sys.stderr)
        return 2
    tool, spec = found

    try:
        arguments = build_arguments(args)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    endpoint = garmin_mcp_client.DEFAULT_ENDPOINT if spec.vendor == "garmin" else coros_mcp_client.DEFAULT_MCP_URL

    # 令牌在任何证据文件产生之前解析；失败即退出，不留半成品审批记录。
    token: str | None = None
    if spec.vendor == "coros":
        try:
            token = resolve_coros_access_token(args.source_id)
        except CorosAuthUnavailable as exc:
            print(f"Error [{exc.code}]: {exc}", file=sys.stderr)
            print(_COROS_AUTH_HINT, file=sys.stderr)
            return 3

    root = acceptance_evidence_root()
    evidence_identity = AcceptanceEvidence(root).preflight()

    approval = DeviceApproval(
        approval_id=uuid4().hex,
        tool=tool,
        full_tool_sha256=spec.full_sha256,
        normalized_schema_sha256=spec.normalized_sha256,
        purpose=args.purpose or f"Stage A V1 real acceptance: {tool}",
        max_calls=1,
        expires_utc=(datetime.now(UTC) + timedelta(minutes=args.ttl_minutes)).isoformat(),
        evidence_directory=str(root),
        evidence_identity=evidence_identity,
        endpoint=endpoint,
        operation=operation,
        arguments_json=json.dumps(arguments),
    )
    report = audit_acceptance_tool(approval=approval, evidence_directory=root, access_token=token)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("state") == "review_required" else 1


if __name__ == "__main__":
    raise SystemExit(main())
