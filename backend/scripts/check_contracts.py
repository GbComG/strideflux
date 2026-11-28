"""契约一致性检查（D-20）。

检查四件事，任何一项失败即退出码 1：
1. `docs/contracts/schema.sql` 语法与结构解析（CREATE TABLE / 列 / 键）；
2. `docs/contracts/openapi.yaml` YAML + OpenAPI 结构（版本、paths、responses、$ref 可解析）；
3. 实际路由 ↔ openapi paths（已实现但契约未声明 = 失败；契约声明但本阶段未实现 = 警告）；
4. SQLAlchemy 模型 ↔ 数据库实表（表/列/类型/可空/主键/唯一/索引/外键），以及实表 ↔ schema.sql。

用法：
    python scripts/check_contracts.py                # 全部检查（需要可连的数据库）
    python scripts/check_contracts.py --no-db        # 跳过数据库相关检查
    python scripts/check_contracts.py --json out.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = PROJECT_ROOT / "backend"
SCHEMA_SQL = PROJECT_ROOT / "docs" / "contracts" / "schema.sql"
OPENAPI_YAML = PROJECT_ROOT / "docs" / "contracts" / "openapi.yaml"

sys.path.insert(0, str(BACKEND_DIR))


# ---------------------------------------------------------------------------
# 1. schema.sql 解析
# ---------------------------------------------------------------------------


@dataclass
class SqlTable:
    name: str
    columns: dict[str, dict[str, Any]] = field(default_factory=dict)
    primary_key: list[str] = field(default_factory=list)
    uniques: dict[str, list[str]] = field(default_factory=dict)
    indexes: dict[str, list[str]] = field(default_factory=dict)
    foreign_keys: dict[str, tuple[list[str], str, list[str]]] = field(default_factory=dict)
    comment: str = ""


_RE_CREATE = re.compile(r"CREATE\s+TABLE\s+`?(\w+)`?\s*\((.*?)\)\s*ENGINE", re.IGNORECASE | re.DOTALL)
_RE_ALTER = re.compile(r"ALTER\s+TABLE\s+`?(\w+)`?\s+(.*?);", re.IGNORECASE | re.DOTALL)
_RE_CONSTRAINT = re.compile(
    r"(?:CONSTRAINT\s+`?(\w+)`?\s+)?FOREIGN\s+KEY\s*\(([^)]*)\)\s*REFERENCES\s*`?(\w+)`?\s*\(([^)]*)\)",
    re.IGNORECASE,
)


def _split_top_level(body: str) -> list[str]:
    parts, depth, current = [], 0, []
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current).strip())
    return [p for p in parts if p]


def _parse_columns(table: SqlTable, body: str) -> None:
    for line in _split_top_level(body):
        upper = line.upper()
        if upper.startswith("PRIMARY KEY"):
            cols = re.search(r"\(([^)]*)\)", line)
            table.primary_key = _cols(cols.group(1)) if cols else []
            continue
        if upper.startswith("UNIQUE KEY") or upper.startswith("UNIQUE INDEX"):
            match = re.match(r"UNIQUE\s+(?:KEY|INDEX)\s+`?(\w+)`?\s*\(([^)]*)\)", line, re.IGNORECASE)
            if match:
                table.uniques[match.group(1)] = _cols(match.group(2))
            elif upper.startswith("UNIQUE") and "(" in line:
                cols = re.search(r"\(([^)]*)\)", line)
                table.uniques[f"uk_{table.name}_{len(table.uniques) + 1}"] = _cols(cols.group(1)) if cols else []
            continue
        if upper.startswith("KEY") or upper.startswith("INDEX"):
            match = re.match(r"(?:KEY|INDEX)\s+`?(\w+)`?\s*\(([^)]*)\)", line, re.IGNORECASE)
            if match:
                table.indexes[match.group(1)] = _cols(match.group(2))
            continue
        if upper.startswith("CONSTRAINT"):
            match = _RE_CONSTRAINT.search(line)
            if match:
                constraint_name = match.group(1) or f"fk_{table.name}"
                table.foreign_keys[constraint_name] = (
                    _cols(match.group(2)),
                    match.group(3),
                    _cols(match.group(4)),
                )
            continue
        if re.match(r"^CHECK\s*\(", upper):
            continue
        # 普通列定义
        match = re.match(
            r"`?(\w+)`?\s+([A-Za-z]+(?:\s+UNSIGNED)?(?:\s*\([^)]*\))?)(.*)",
            line,
            re.IGNORECASE | re.DOTALL,
        )
        if not match:
            continue
        name, col_type, rest = match.group(1), match.group(2), match.group(3)
        rest_upper = rest.upper()
        column = {
            "type": _norm_type(col_type),
            "nullable": "NOT NULL" not in rest_upper,
            "default": _extract_default(rest),
            "raw_type": col_type,
        }
        fk = _RE_CONSTRAINT.search(line)
        if fk:
            table.foreign_keys[fk.group(1) or f"fk_{table.name}_{name}"] = (
                [name],
                fk.group(3),
                _cols(fk.group(4)),
            )
        table.columns[name] = column


def _cols(text: str) -> list[str]:
    return [c.strip().strip("`") for c in text.split(",") if c.strip()]


def _extract_default(rest: str) -> str | None:
    match = re.search(r"DEFAULT\s+('([^']*)'|[\w.]+(?:\(\))?)", rest, re.IGNORECASE)
    if not match:
        return None
    value = match.group(1).strip().strip("'")
    return _norm_default(value)


def _norm_default(value: str | None) -> str | None:
    if value is None:
        return None
    low = value.strip().lower()
    if low in ("current_timestamp", "current_timestamp()"):
        return "current_timestamp"
    if low in ("true", "1"):
        return "1"
    if low in ("false", "0"):
        return "0"
    return low


def _norm_type(col_type: str) -> str:
    t = col_type.strip().lower()
    t = re.sub(r"\s+", " ", t)
    t = t.replace("integer", "int").replace("bool", "tinyint(1)")
    t = re.sub(r"int\s*\(\s*\d+\s*\)", "int", t)
    t = re.sub(r"bigint\s*\(\s*\d+\s*\)", "bigint", t)
    t = t.replace(" ", "")
    return t


def parse_schema_sql(path: Path) -> dict[str, SqlTable]:
    text = path.read_text(encoding="utf-8")
    tables: dict[str, SqlTable] = {}
    for match in _RE_CREATE.finditer(text):
        table = SqlTable(name=match.group(1))
        _parse_columns(table, match.group(2))
        comment = re.search(r"COMMENT='([^']*)'", text[match.end() - 20 : match.end() + 200])
        table.comment = comment.group(1) if comment else ""
        tables[table.name] = table
    for match in _RE_ALTER.finditer(text):
        table = tables.get(match.group(1))
        if table is None:
            continue
        for fk in _RE_CONSTRAINT.finditer(match.group(2)):
            table.foreign_keys[fk.group(1) or f"fk_{table.name}"] = (
                _cols(fk.group(2)),
                fk.group(3),
                _cols(fk.group(4)),
            )
    return tables


# ---------------------------------------------------------------------------
# 2. openapi 校验
# ---------------------------------------------------------------------------


def check_openapi(path: Path) -> tuple[list[str], list[str], dict[str, set[str]]]:
    errors: list[str] = []
    warnings: list[str] = []
    operations: dict[str, set[str]] = {}
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return [f"openapi.yaml YAML 解析失败: {exc}"], [], {}

    if not isinstance(doc, dict):
        return ["openapi.yaml 顶层不是对象"], [], {}
    if not str(doc.get("openapi", "")).startswith("3."):
        errors.append(f"openapi 版本应为 3.x，实际 {doc.get('openapi')}")
    for required in ("info", "paths"):
        if required not in doc:
            errors.append(f"缺少顶层字段 {required}")
    info = doc.get("info") or {}
    for required in ("title", "version"):
        if required not in info:
            errors.append(f"info 缺少 {required}")

    refs: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref" and isinstance(value, str):
                    refs.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(doc)

    for ref in refs:
        if not ref.startswith("#/"):
            warnings.append(f"外部引用未校验: {ref}")
            continue
        target: Any = doc
        for part in ref[2:].split("/"):
            if not isinstance(target, dict) or part not in target:
                errors.append(f"$ref 无法解析: {ref}")
                target = None
                break
            target = target[part]

    for route, item in (doc.get("paths") or {}).items():
        if not isinstance(item, dict):
            errors.append(f"path {route} 定义不是对象")
            continue
        methods = {m.upper() for m in item if m.lower() in ("get", "post", "put", "patch", "delete")}
        if not methods:
            errors.append(f"path {route} 没有任何 HTTP 方法")
        for method in methods:
            op = item[method.lower()]
            if "responses" not in op:
                errors.append(f"{method} {route} 缺少 responses")
            operations.setdefault(_norm_path(route), set()).add(method)
            if "summary" not in op:
                warnings.append(f"{method} {route} 缺少 summary")
    return errors, warnings, operations


def _norm_path(path: str) -> str:
    """路径模板参数名不参与比较（/activities/{id} == /activities/{x}）。"""
    return re.sub(r"\{[^}]+\}", "{}", path.rstrip("/") or "/")


# ---------------------------------------------------------------------------
# 3. 实际路由 ↔ 契约
# ---------------------------------------------------------------------------


def collect_app_routes() -> dict[str, set[str]]:
    """从应用自身生成的 OpenAPI 中取实际路由。

    FastAPI 0.163 起 include_router 是惰性的（app.routes 里只有 _IncludedRouter），
    因此以 app.openapi() 的 paths 作为"实际暴露的接口"更准确。
    """
    from app.core.config import get_settings
    from app.main import create_app

    prefix = get_settings().API_V1_PREFIX
    app = create_app()
    schema = app.openapi()
    routes: dict[str, set[str]] = {}
    for path, item in (schema.get("paths") or {}).items():
        if not path.startswith(prefix):
            continue
        normalized = _norm_path(path[len(prefix) :] or "/")
        methods = {m.upper() for m in item if m.lower() in ("get", "post", "put", "patch", "delete")}
        routes.setdefault(normalized, set()).update(methods)
    return routes


def compare_routes(contract: dict[str, set[str]], actual: dict[str, set[str]]) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    for path, methods in actual.items():
        if path not in contract:
            errors.append(f"路由未在契约中声明: {path} {sorted(methods)}")
            continue
        extra = methods - contract[path]
        if extra:
            errors.append(f"路由方法未在契约中声明: {path} {sorted(extra)}")
    for path, methods in contract.items():
        if path not in actual:
            warnings.append(f"契约已声明、本阶段未实现: {path} {sorted(methods)}")
            continue
        missing = methods - actual[path]
        if missing:
            warnings.append(f"契约声明的方法未实现: {path} {sorted(missing)}")
    return errors, warnings


# ---------------------------------------------------------------------------
# 4. 模型/实表 ↔ schema.sql
# ---------------------------------------------------------------------------


def db_snapshot(url: str) -> dict[str, dict[str, Any]]:
    """读实表结构；列类型取 information_schema.COLUMN_TYPE（保留 unsigned / enum 取值）。"""
    from sqlalchemy import create_engine, inspect, text

    engine = create_engine(url)
    inspector = inspect(engine)
    snapshot: dict[str, dict[str, Any]] = {}
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE "
                "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE()"
            )
        ).all()
        column_types: dict[str, dict[str, dict[str, Any]]] = {}
        for table_name, column_name, column_type, is_nullable in rows:
            column_types.setdefault(table_name, {})[column_name] = {
                "type": _norm_type(str(column_type)),
                "nullable": str(is_nullable).upper() == "YES",
            }
        for table in inspector.get_table_names():
            if table == "alembic_version":
                continue
            columns = column_types.get(table, {})
            pk = inspector.get_pk_constraint(table).get("constrained_columns") or []
            uniques = {
                uc["name"]: list(uc["column_names"]) for uc in inspector.get_unique_constraints(table)
            }
            indexes = {
                ix["name"]: list(ix["column_names"])
                for ix in inspector.get_indexes(table)
                if not ix.get("unique")
            }
            fks = {}
            for fk in inspector.get_foreign_keys(table):
                name = fk.get("name") or f"fk_{table}"
                fks[name] = (list(fk["constrained_columns"]), fk["referred_table"], list(fk["referred_columns"]))
            snapshot[table] = {
                "columns": columns,
                "primary_key": list(pk),
                "uniques": uniques,
                "indexes": indexes,
                "foreign_keys": fks,
            }
    engine.dispose()
    return snapshot


def model_snapshot() -> dict[str, dict[str, Any]]:
    from sqlalchemy.dialects import mysql

    from app.models import Base

    dialect = mysql.dialect()

    def ddl_type(col_type) -> str:
        try:
            return _norm_type(col_type.compile(dialect=dialect))
        except Exception:  # noqa: BLE001 - 回退到字符串形式
            return _norm_type(str(col_type))

    snapshot: dict[str, dict[str, Any]] = {}
    for table_name, table in Base.metadata.tables.items():
        columns = {col.name: {"type": ddl_type(col.type), "nullable": bool(col.nullable)} for col in table.columns}
        pk = [col.name for col in table.primary_key.columns]
        uniques = {
            c.name: [col.name for col in c.columns]
            for c in table.constraints
            if c.__class__.__name__ == "UniqueConstraint" and isinstance(c.name, str)
        }
        # 唯一索引（Index(unique=True)）与 UniqueConstraint 是同一约束的两种写法，
        # MySQL 实表 inspector 会把唯一索引放进 uniques，这里按同一口径合并。
        for ix in table.indexes:
            if ix.name and ix.unique:
                uniques.setdefault(ix.name, [col.name for col in ix.columns])
        indexes = {
            ix.name: [col.name for col in ix.columns]
            for ix in table.indexes
            if ix.name and not ix.unique
        }
        fks = {}
        for c in table.constraints:
            if c.__class__.__name__ != "ForeignKeyConstraint" or not isinstance(c.name, str):
                continue
            fks[c.name] = ([col.name for col in c.columns], list(c.elements)[0].column.table.name,
                           [el.column.name for el in c.elements])
        snapshot[table_name] = {
            "columns": columns,
            "primary_key": pk,
            "uniques": uniques,
            "indexes": indexes,
            "foreign_keys": fks,
        }
    return snapshot


def diff_snapshots(
    left: dict[str, dict[str, Any]], right: dict[str, dict[str, Any]], left_label: str, right_label: str
) -> list[str]:
    errors: list[str] = []
    for table in sorted(set(left) - set(right)):
        errors.append(f"[{left_label} 独有表] {table}")
    for table in sorted(set(right) - set(left)):
        errors.append(f"[{right_label} 独有表] {table}")
    for table in sorted(set(left) & set(right)):
        lcols, rcols = left[table]["columns"], right[table]["columns"]
        for name in sorted(set(lcols) - set(rcols)):
            errors.append(f"{table}.{name}: 仅 {left_label} 有")
        for name in sorted(set(rcols) - set(lcols)):
            errors.append(f"{table}.{name}: 仅 {right_label} 有")
        for name in sorted(set(lcols) & set(rcols)):
            if lcols[name]["type"] != rcols[name]["type"]:
                errors.append(
                    f"{table}.{name}: 类型不一致 {left_label}={lcols[name]['type']} {right_label}={rcols[name]['type']}"
                )
            if lcols[name]["nullable"] != rcols[name]["nullable"]:
                errors.append(
                    f"{table}.{name}: 可空不一致 {left_label}={lcols[name]['nullable']} "
                    f"{right_label}={rcols[name]['nullable']}"
                )
        if sorted(left[table]["primary_key"]) != sorted(right[table]["primary_key"]):
            errors.append(
                f"{table}: 主键不一致 {left_label}={left[table]['primary_key']} {right_label}={right[table]['primary_key']}"
            )
        for kind in ("uniques", "indexes", "foreign_keys"):
            lset = {k: sorted(map(str, v)) if isinstance(v, (list, tuple)) else v for k, v in left[table][kind].items()}
            rset = {k: sorted(map(str, v)) if isinstance(v, (list, tuple)) else v for k, v in right[table][kind].items()}
            lonly = {k: lset[k] for k in set(lset) - set(rset)}
            ronly = {k: rset[k] for k in set(rset) - set(lset)}
            if kind == "indexes":
                # InnoDB 会为外键自动建立同名索引；它不是 schema/模型声明的独立索引。
                # 只忽略“右侧独有、名字 fk_ 前缀、列与某条外键完全一致”的派生索引。
                fk_columns = {
                    tuple(sorted(map(str, fk[0]))) for fk in right[table]["foreign_keys"].values()
                }
                ronly = {
                    k: v for k, v in ronly.items()
                    if not (k.startswith("fk_") and tuple(sorted(map(str, v))) in fk_columns)
                }
            # 名称不同但列相同视为命名差异（提示而非失败）
            for name, cols in list(lonly.items()):
                match = [k for k, v in ronly.items() if v == cols]
                if match:
                    errors.append(
                        f"{table}.{kind}: 命名不一致 {left_label}={name} vs {right_label}={match[0]}（列相同）"
                    )
                    lonly.pop(name)
                    ronly.pop(match[0])
            for name in lonly:
                errors.append(f"{table}.{kind}: 仅 {left_label} 有 {name}={lonly[name]}")
            for name in ronly:
                errors.append(f"{table}.{kind}: 仅 {right_label} 有 {name}={ronly[name]}")
    return errors


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


# 契约（openapi）枚举与 schema.sql 枚举的绑定：列 → (schema 名.属性, 比对模式)
#   equal     : 两侧取值必须完全一致
#   api_subset: openapi 的取值必须是库表取值的子集（API 只暴露其中一部分，属设计约束）
#   audit_projection: 所有旧审计状态都有 API 投影，等待超时映射为 unknown
ENUM_BINDINGS: list[tuple[str, str, str, str]] = [
    ("data_sources", "status", "DataSource.status", "equal"),
    ("data_sources", "source_type", "DataSource.source_type", "equal"),
    ("sync_jobs", "trigger_type", "SyncJob.trigger_type", "equal"),
    ("sync_jobs", "status", "SyncJob.status", "equal"),
    ("activity_streams", "stream_type", "Streams.stream_type", "equal"),
    ("user_profiles", "hr_zone_model", "HrZones.model", "equal"),
    ("agent_messages", "role", "ConversationMessageOut.role", "api_subset"),
    ("agent_tool_calls", "status", "ToolAuditOut.state", "audit_projection"),
]

_RE_ENUM = re.compile(r"^enum\((.*)\)$", re.IGNORECASE)


def _enum_values(column_type: str) -> list[str] | None:
    match = _RE_ENUM.match(_norm_type(column_type))
    if not match:
        return None
    return [v.strip().strip("'") for v in match.group(1).split(",") if v.strip()]


def _collect_contract_enums(doc: dict[str, Any]) -> dict[str, list[str]]:
    """收集 openapi 中的枚举，键形如 'Schema.prop' / 'Schema.prop.sub'（items/allOf 折叠）。"""
    found: dict[str, list[str]] = {}

    def walk(node: Any, path: list[str]) -> None:
        if not isinstance(node, dict):
            return
        clean = [p for p in path if p not in ("items", "allOf", "oneOf", "anyOf")]
        if isinstance(node.get("enum"), list):
            found.setdefault(".".join(clean), [str(v) for v in node["enum"]])
        for key, value in (node.get("properties") or {}).items():
            walk(value, [*path, str(key)])
        if "items" in node:
            walk(node["items"], [*path, "items"])
        for sub in node.get("allOf") or []:
            walk(sub, [*path, "allOf"])
        for sub in node.get("oneOf") or []:
            walk(sub, [*path, "oneOf"])
        for sub in node.get("anyOf") or []:
            walk(sub, [*path, "anyOf"])

    for schema_name, schema in ((doc.get("components") or {}).get("schemas") or {}).items():
        walk(schema, [schema_name])
    return {k: v for k, v in found.items() if k.count(".") >= 1}


def check_enums(sql_tables: dict[str, SqlTable], openapi_path: Path) -> list[str]:
    """schema.sql 的 ENUM 取值是否都出现在 openapi 对应枚举里（契约内部一致性）。"""
    errors: list[str] = []
    try:
        doc = yaml.safe_load(openapi_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return [f"openapi.yaml 解析失败，无法比对枚举: {exc}"]
    contract_enums = _collect_contract_enums(doc)

    for table, column, binding, mode in ENUM_BINDINGS:
        sql_table = sql_tables.get(table)
        if sql_table is None or column not in sql_table.columns:
            continue
        sql_values = _enum_values(sql_table.columns[column]["raw_type"])
        if sql_values is None:
            continue
        candidates = {k: v for k, v in contract_enums.items() if k == binding or k.startswith(binding + ".")}
        if not candidates:
            errors.append(f"{table}.{column}: openapi 中找不到枚举绑定 {binding}")
            continue
        for key, values in candidates.items():
            if mode == "api_subset":
                not_in_db = [v for v in values if v not in sql_values]
                if not_in_db:
                    errors.append(f"{key}: openapi 取值不在 {table}.{column} 枚举内 {not_in_db}")
                continue
            projected = ["unknown" if v == "timeout" else v for v in sql_values] if mode == "audit_projection" else sql_values
            missing = [v for v in projected if v not in values]
            extra = [v for v in values if v not in sql_values] if mode == "equal" else []
            if missing:
                errors.append(f"{table}.{column} vs openapi {key}: openapi 缺少取值 {missing}")
            if extra:
                errors.append(f"{table}.{column} vs openapi {key}: openapi 多出取值 {extra}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="RunnerData 契约一致性检查")
    parser.add_argument("--no-db", action="store_true", help="跳过数据库相关检查")
    parser.add_argument("--json", type=str, default=None, help="把结果写入 JSON 文件")
    args = parser.parse_args(argv)

    report: dict[str, Any] = {"ok": True, "checks": {}}

    # 1. schema.sql
    sql_errors: list[str] = []
    try:
        sql_tables = parse_schema_sql(SCHEMA_SQL)
        if not sql_tables:
            sql_errors.append("schema.sql 未解析出任何 CREATE TABLE")
        for table in sql_tables.values():
            if not table.columns:
                sql_errors.append(f"{table.name}: 未解析出列定义")
            if not table.primary_key:
                sql_errors.append(f"{table.name}: 未定义主键")
    except FileNotFoundError:
        sql_errors.append(f"找不到契约文件: {SCHEMA_SQL}")
        sql_tables = {}
    report["checks"]["schema_sql"] = {"tables": sorted(sql_tables), "errors": sql_errors}

    # 2. openapi
    oa_errors, oa_warnings, contract_ops = check_openapi(OPENAPI_YAML)
    report["checks"]["openapi"] = {
        "paths": len(contract_ops),
        "errors": oa_errors,
        "warnings": oa_warnings,
    }

    # 3. 路由 ↔ 契约
    try:
        actual_routes = collect_app_routes()
        route_errors, route_warnings = compare_routes(contract_ops, actual_routes)
    except Exception as exc:  # noqa: BLE001
        route_errors = [f"路由枚举失败: {exc}"]
        route_warnings = []
        actual_routes = {}
    report["checks"]["routes"] = {
        "implemented": len(actual_routes),
        "declared": len(contract_ops),
        "errors": route_errors,
        "warnings": route_warnings,
    }

    # 3b. 枚举一致性（schema.sql ↔ openapi）
    enum_errors = check_enums(sql_tables, OPENAPI_YAML)
    report["checks"]["enum_vs_contract"] = {"errors": enum_errors, "warnings": []}

    # 4. 模型 / 实表 / schema.sql
    if not args.no_db:
        from app.core.config import get_settings

        url = get_settings().DATABASE_URL
        try:
            live = db_snapshot(url)
            models = model_snapshot()
            model_errors = diff_snapshots(models, live, "模型", "实表")
            contract_views = {
                name: {
                    "columns": {c: {"type": d["type"], "nullable": d["nullable"]} for c, d in t.columns.items()},
                    "primary_key": t.primary_key,
                    "uniques": t.uniques,
                    "indexes": t.indexes,
                    "foreign_keys": t.foreign_keys,
                }
                for name, t in sql_tables.items()
            }
            contract_errors = diff_snapshots(contract_views, live, "schema.sql", "实表")
            report["checks"]["models_vs_db"] = {"errors": model_errors}
            report["checks"]["schema_vs_db"] = {"errors": contract_errors}
        except Exception as exc:  # noqa: BLE001
            report["checks"]["models_vs_db"] = {"errors": [f"数据库检查跳过/失败: {exc}"]}
            report["checks"]["schema_vs_db"] = {"errors": []}
    else:
        report["checks"]["models_vs_db"] = {"errors": [], "skipped": True}
        report["checks"]["schema_vs_db"] = {"errors": [], "skipped": True}

    blocking = 0
    print("=" * 78)
    print("RunnerData 契约一致性检查")
    print("=" * 78)
    for name, payload in report["checks"].items():
        errors = payload.get("errors", [])
        warnings = payload.get("warnings", [])
        skipped = payload.get("skipped", False)
        status = "SKIP" if skipped else ("FAIL" if errors else "PASS")
        print(f"\n[{status}] {name}")
        for line in errors:
            print(f"  - ERROR: {line}")
        for line in warnings:
            print(f"  ~ WARN : {line}")
        if errors:
            blocking += len(errors)

    report["ok"] = blocking == 0
    print("\n" + "=" * 78)
    print(f"结论: {'PASS' if report['ok'] else 'FAIL'}（阻断项 {blocking}）")
    print("=" * 78)

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON 报告: {out}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
