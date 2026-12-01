"""训练资产文件层：JSON 权威 → Markdown 可读 → 索引（单一真相源）。

依据负责人规范（`STRIDEFLUX_TRAINING_AGENT_WORKFLOW_SUMMARY.md` §七）：
- 目录：``<root>/plans/<plan_id>/v{n}.json|v{n}.md|INDEX.json``、``logs/YYYY-MM.md``、
  ``reviews/{weekly,monthly,cycle}/``、``body/metrics.json``、``.trash/``；
- 每次修订生成**新版本**并保留旧版全文，字段含
  ``version / modified_at / reason / diff_summary / confirmed_by_user / effective_from``；
- SQLite 只存索引与关系，不存训练内容副本。

安全（同上规范）：
- 路径白名单 + 穿越防护（不允许绝对路径、``..``、盘符、UNC）；
- 类型白名单（只接受 ``plan/log/review/body`` 四类，扩展名固定 ``.json/.md``）；
- 原子写入（临时文件 + ``os.replace``）+ 写后读回校验；
- 删除先进 ``.trash/``，且必须显式 ``confirm=True``。

本模块**不做**业务判断（周结构、质量课上限等由 Agent 与业务规则负责），只保证资产可靠落盘。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ASSET_DIRS = ("plans", "logs", "reviews", "body", ".trash")
REVIEW_KINDS = ("weekly", "monthly", "cycle")
PLAN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class AssetError(ValueError):
    """资产路径或内容不合法（由调用方转成 4xx，不静默兜底）。"""


@dataclass(frozen=True, slots=True)
class PlanVersion:
    plan_id: str
    version: int
    path_json: Path
    path_md: Path
    payload: dict[str, Any]


class TrainingAssets:
    """训练资产库（单用户本地目录）。"""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        for name in ASSET_DIRS:
            (self.root / name).mkdir(parents=True, exist_ok=True)
        for kind in REVIEW_KINDS:
            (self.root / "reviews" / kind).mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- 路径
    def _safe(self, relative: str) -> Path:
        if not relative or Path(relative).is_absolute():
            raise AssetError("资产路径必须是相对路径")
        candidate = (self.root / relative).resolve()
        if candidate == self.root or self.root not in candidate.parents:
            raise AssetError("资产路径越界")
        if any(part in {"..", "."} for part in Path(relative).parts):
            raise AssetError("资产路径不得包含 . 或 ..")
        return candidate

    def _write_atomic(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
        # 写后读回校验：不一致说明写入不可信，直接失败而不是宣称成功。
        if path.read_text(encoding="utf-8") != text:
            raise AssetError(f"写入校验失败：{path.name}")

    # ---------------------------------------------------------------- 计划
    def plan_dir(self, plan_id: str) -> Path:
        if not PLAN_ID_RE.match(plan_id or ""):
            raise AssetError("plan_id 只允许字母数字、下划线与连字符（≤64）")
        return self._safe(f"plans/{plan_id}")

    def _plan_index(self, plan_id: str) -> dict[str, Any]:
        path = self.plan_dir(plan_id) / "INDEX.json"
        if not path.exists():
            return {"plan_id": plan_id, "latest": 0, "versions": []}
        return json.loads(path.read_text(encoding="utf-8"))

    def list_plans(self) -> list[dict[str, Any]]:
        plans_root = self.root / "plans"
        out: list[dict[str, Any]] = []
        for directory in sorted(plans_root.iterdir()):
            if directory.is_dir():
                index = self._plan_index(directory.name)
                out.append({"plan_id": directory.name, "latest": index.get("latest", 0),
                            "versions": len(index.get("versions") or [])})
        return out

    def save_plan_version(
        self,
        plan_id: str,
        payload: dict[str, Any],
        *,
        reason: str,
        diff_summary: str = "",
        confirmed_by_user: bool = False,
        effective_from: str | None = None,
    ) -> PlanVersion:
        """写入新版本（永不覆盖旧版全文）。草稿默认 ``confirmed_by_user=False``。"""
        if not isinstance(payload, dict) or not payload:
            raise AssetError("计划内容必须是对象且非空")
        directory = self.plan_dir(plan_id)
        index = self._plan_index(plan_id)
        version = int(index.get("latest", 0)) + 1
        stamp = datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")
        record = {
            **payload,
            "plan_id": plan_id,
            "version": version,
            "modified_at": stamp,
            "reason": reason,
            "diff_summary": diff_summary,
            "confirmed_by_user": bool(confirmed_by_user),
            "effective_from": effective_from,
        }
        json_path = directory / f"v{version}.json"
        md_path = directory / f"v{version}.md"
        self._write_atomic(json_path, json.dumps(record, ensure_ascii=False, indent=2))
        self._write_atomic(md_path, render_plan_markdown(record))

        index["latest"] = version
        index["versions"] = [
            *(index.get("versions") or []),
            {"version": version, "modified_at": stamp, "reason": reason,
             "confirmed_by_user": record["confirmed_by_user"]},
        ]
        self._write_atomic(directory / "INDEX.json", json.dumps(index, ensure_ascii=False, indent=2))
        return PlanVersion(plan_id, version, json_path, md_path, record)

    def read_plan(self, plan_id: str, version: int | None = None) -> dict[str, Any]:
        index = self._plan_index(plan_id)
        target = int(version or index.get("latest") or 0)
        if target <= 0:
            raise AssetError(f"计划 {plan_id} 尚无任何版本")
        path = self.plan_dir(plan_id) / f"v{target}.json"
        if not path.exists():
            raise AssetError(f"计划 {plan_id} 不存在版本 v{target}")
        return json.loads(path.read_text(encoding="utf-8"))

    def confirm_plan(self, plan_id: str, version: int, *, effective_from: str,
                     reason: str = "用户确认生效") -> PlanVersion:
        """用户确认：把指定版本复制为新版本并标记 ``confirmed_by_user=True``。

        不原地改旧版（历史必须可追溯）；确认是**唯一**能产生 ``confirmed_by_user=True``
        的入口，工具层没有这条路径。
        """
        if not effective_from:
            raise AssetError("确认生效必须给出 effective_from")
        source = self.read_plan(plan_id, version)
        payload = {key: value for key, value in source.items()
                   if key not in {"plan_id", "version", "modified_at", "reason",
                                  "diff_summary", "confirmed_by_user", "effective_from"}}
        return self.save_plan_version(
            plan_id, payload, reason=reason,
            diff_summary=f"确认 v{version} 生效", confirmed_by_user=True,
            effective_from=effective_from,
        )

    # ---------------------------------------------------------------- 日志
    def append_log(self, text: str, *, day: date | None = None) -> Path:
        """追加到 ``logs/YYYY-MM.md``（低风险，自动允许）。"""
        if not text.strip():
            raise AssetError("日志内容不能为空")
        stamp = (day or datetime.now(UTC).date()).isoformat()
        path = self._safe(f"logs/{stamp[:7]}.md")
        existing = path.read_text(encoding="utf-8") if path.exists() else f"# {stamp[:7]} 训练日志\n\n"
        block = f"\n## {stamp}\n\n{text.strip()}\n"
        self._write_atomic(path, existing + block)
        return path

    def read_log(self, month: str) -> str:
        if not re.match(r"^\d{4}-\d{2}$", month or ""):
            raise AssetError("月份格式必须是 YYYY-MM")
        path = self._safe(f"logs/{month}.md")
        if not path.exists():
            raise AssetError(f"没有 {month} 的训练日志")
        return path.read_text(encoding="utf-8")

    # ---------------------------------------------------------------- 复盘
    def save_review(self, kind: str, review_id: str, markdown: str, payload: dict[str, Any] | None = None) -> Path:
        if kind not in REVIEW_KINDS:
            raise AssetError(f"复盘类型必须是 {REVIEW_KINDS} 之一")
        if not PLAN_ID_RE.match(review_id or ""):
            raise AssetError("review_id 只允许字母数字、下划线与连字符")
        md_path = self._safe(f"reviews/{kind}/{review_id}.md")
        self._write_atomic(md_path, markdown)
        if payload is not None:
            json_path = self._safe(f"reviews/{kind}/{review_id}.json")
            self._write_atomic(json_path, json.dumps(payload, ensure_ascii=False, indent=2))
        return md_path

    def list_reviews(self, kind: str) -> list[str]:
        if kind not in REVIEW_KINDS:
            raise AssetError(f"复盘类型必须是 {REVIEW_KINDS} 之一")
        return sorted(item.stem for item in (self.root / "reviews" / kind).glob("*.md"))

    def read_review(self, kind: str, review_id: str) -> dict[str, Any]:
        if kind not in REVIEW_KINDS:
            raise AssetError(f"复盘类型必须是 {REVIEW_KINDS} 之一")
        if not PLAN_ID_RE.match(review_id or ""):
            raise AssetError("review_id 不合法")
        md = self._safe(f"reviews/{kind}/{review_id}.md")
        if not md.exists():
            raise AssetError(f"复盘不存在：{kind}/{review_id}")
        payload: dict[str, Any] | None = None
        meta = md.with_suffix(".json")
        if meta.exists():
            payload = json.loads(meta.read_text(encoding="utf-8"))
        return {"kind": kind, "review_id": review_id,
                "markdown": md.read_text(encoding="utf-8"), "payload": payload}

    # ---------------------------------------------------------------- 身体指标
    def save_body_metrics(self, metrics: dict[str, Any]) -> Path:
        if not isinstance(metrics, dict) or not metrics:
            raise AssetError("身体指标不能为空")
        path = self._safe("body/metrics.json")
        existing: dict[str, Any] = {}
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
        merged = {**existing, **metrics, "updated_at": datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")}
        self._write_atomic(path, json.dumps(merged, ensure_ascii=False, indent=2))
        return path

    # ---------------------------------------------------------------- 删除
    def delete(self, relative: str, *, confirm: bool = False) -> Path:
        """删除文件：必须显式确认，且先移入 ``.trash/``。"""
        if not confirm:
            raise AssetError("删除需要显式确认")
        path = self._safe(relative)
        if not path.exists():
            raise AssetError(f"文件不存在：{relative}")
        trash = self.root / ".trash" / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{path.name}"
        shutil.move(str(path), str(trash))
        return trash

    # ---------------------------------------------------------------- 索引
    def snapshot(self) -> dict[str, Any]:
        """给前端/Agent 的一览视图（不含正文）。"""
        return {
            "root": str(self.root),
            "plans": self.list_plans(),
            "logs": sorted(item.name for item in (self.root / "logs").glob("*.md")),
            "reviews": {
                kind: sorted(item.stem for item in (self.root / "reviews" / kind).glob("*.md"))
                for kind in REVIEW_KINDS
            },
            "body_metrics": (self.root / "body" / "metrics.json").exists(),
        }


def render_plan_markdown(record: dict[str, Any]) -> str:
    """JSON 权威 → Markdown 可读（只读渲染，不参与业务判断）。"""
    lines = [
        f"# 训练计划 {record.get('plan_id', '')} · v{record.get('version', 0)}",
        "",
        f"- 生成时间：{record.get('modified_at', '')}",
        f"- 变更原因：{record.get('reason', '')}",
        f"- 变更摘要：{record.get('diff_summary', '') or '—'}",
        f"- 用户已确认：{'是' if record.get('confirmed_by_user') else '否（草稿）'}",
        f"- 生效日期：{record.get('effective_from') or '待确认'}",
        "",
        "## 内容",
        "",
        "```json",
        json.dumps({key: value for key, value in record.items()
                    if key not in {"plan_id", "version", "modified_at", "reason",
                                   "diff_summary", "confirmed_by_user", "effective_from"}},
                   ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    return "\n".join(lines)


__all__ = ["ASSET_DIRS", "AssetError", "PlanVersion", "TrainingAssets", "render_plan_markdown"]

