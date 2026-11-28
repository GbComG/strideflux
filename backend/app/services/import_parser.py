"""导入文件解析层（P2-T1）：格式判定、编码探测、分隔符探测、CSV/JSON 解析。

边界（docs/design/P2-T1_import_parse_preview_design.md §1.3）：
- 只做"字节 → 表头 + 行"的搬运，不认识 canonical 字段语义；
- 不查库、不换算单位、不判断行是否可入库（那些属于 ImportService / NormalizationService）；
- 任何结构性致命问题抛 AppError（422），行级问题由上层汇总到 `issues`。

设计取舍：
- **不静默截断**：超过行数上限直接拒绝，避免"导了一半"的数据幻觉；
- **不猜测编码**：UTF-8 / GBK 都做严格解码，均失败即拒绝并说明；
- 本模块不新增第三方依赖（不引 charset_normalizer），GBK 用严格解码兜底。
"""

from __future__ import annotations

import csv
import io
import json
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.errors import ErrorCode, PayloadTooLargeError, ValidationAppError

_CSV_SNIFF_CHARS = 8192
_DELIMITER_CANDIDATES = (",", ";", "\t", "|")
_SUPPORTED_FORMATS = ("csv", "json")
_JSON_ARRAY_KEYS = ("data", "activities", "items")


@dataclass(slots=True)
class ParsedTable:
    """解析结果：表头、原始数据行号与行值。JSON 小数保留十进制精度。"""

    detected_format: str
    encoding: str
    headers: list[str]
    rows: list[dict[str, Any]] = field(default_factory=list)
    row_numbers: list[int] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    synthetic: bool = False

    @property
    def total_rows(self) -> int:
        return len(self.rows)


def _fail(code: str, message: str, detail: Any = None) -> None:
    raise ValidationAppError(message, code=code, detail=detail)


# ---------------------------------------------------------------------------
# 编码与格式
# ---------------------------------------------------------------------------


def decode_bytes(data: bytes) -> tuple[str, str]:
    """严格解码：BOM → utf-8-sig；否则 utf-8；再否则 gbk；全部失败即拒绝。"""
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError as exc:
            _fail(
                ErrorCode.IMPORT_ENCODING_UNDETECTED,
                "文件带 UTF-8 BOM 但内容不是合法 UTF-8，请另存为 UTF-8 或 GBK",
                {"encoding_tried": ["utf-8-sig"], "reason": "invalid_utf8_bytes", "position": exc.start},
            )
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gbk"), "gbk"
    except UnicodeDecodeError:
        _fail(
            ErrorCode.IMPORT_ENCODING_UNDETECTED,
            "无法识别文件编码（已尝试 UTF-8 与 GBK），请另存为 UTF-8 后重试",
            {"encoding_tried": ["utf-8", "gbk"]},
        )
        raise AssertionError("unreachable")  # pragma: no cover


def _extension(filename: str | None) -> str:
    if not filename or "." not in filename:
        return ""
    return filename.rsplit(".", 1)[1].strip().lower()


def detect_format(filename: str | None, format_hint: str | None, text: str) -> str:
    """格式判定顺序：显式 format → 扩展名 → 内容嗅探。"""
    hint = (format_hint or "").strip().lower()
    if hint:
        if hint not in _SUPPORTED_FORMATS:
            _fail(
                ErrorCode.IMPORT_UNSUPPORTED_FORMAT,
                "format 只支持 csv 或 json",
                {"format": hint},
            )
        return hint

    ext = _extension(filename)
    if ext in _SUPPORTED_FORMATS:
        return ext

    stripped = text.lstrip()
    if stripped.startswith(("[", "{")):
        return "json"
    first_line = stripped.splitlines()[0] if stripped else ""
    if any(delimiter in first_line for delimiter in _DELIMITER_CANDIDATES):
        return "csv"

    _fail(
        ErrorCode.IMPORT_UNSUPPORTED_FORMAT,
        "无法判断文件格式（仅支持 CSV / JSON），请检查扩展名或显式指定 format",
        {"filename_ext": ext},
    )
    raise AssertionError("unreachable")  # pragma: no cover


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def sniff_delimiter(sample: str) -> tuple[str, bool]:
    """返回 (分隔符, 是否为嗅探成功)；失败时按首行候选符计数兜底。"""
    try:
        dialect = csv.Sniffer().sniff(sample[:_CSV_SNIFF_CHARS], delimiters="".join(_DELIMITER_CANDIDATES))
        if dialect.delimiter:
            return dialect.delimiter, True
    except csv.Error:
        pass

    first_line = sample.splitlines()[0] if sample.strip() else ""
    counts = {delimiter: first_line.count(delimiter) for delimiter in _DELIMITER_CANDIDATES}
    best = max(counts, key=lambda key: counts[key])
    return (best, False) if counts[best] > 0 else (",", False)


def _normalize_header_cell(cell: str, index: int) -> str:
    name = unicodedata.normalize("NFKC", cell).replace("\ufeff", "").strip()
    return name or f"列{index + 1}"


def _build_headers(row: list[str]) -> tuple[list[str], set[str]]:
    headers: list[str] = []
    duplicates: set[str] = set()
    for index, cell in enumerate(row):
        name = _normalize_header_cell(cell, index)
        if name in headers:
            duplicates.add(name)
        headers.append(name)
    return headers, duplicates


def _unwrap_outer_quoted_csv(text: str) -> tuple[str, bool]:
    """兼容「整行再包一层引号」的 CSV（Garmin 导出中实际出现）。

    Garmin 的部分导出会把每一行写成 ``"字段1,字段2,..."``，字段内的引号再转义为
    ``""``；标准 ``csv.reader`` 会把整行看成一个字段。这里仅在表头去除外层引号后
    能解析出多列、且数据行同样整行包裹并带转义引号时，去掉最外层这一层引号，
    其余标准 CSV 原样返回，避免影响现有解析路径。
    """
    lines = text.splitlines(keepends=True)
    nonempty = [line for line in lines if line.strip()]
    if len(nonempty) < 2:
        return text, False

    def outer_body(line: str) -> tuple[str, str] | None:
        body = line
        ending = ""
        while body.endswith(("\n", "\r")):
            ending = body[-1] + ending
            body = body[:-1]
        if len(body) < 2 or not (body.startswith('"') and body.endswith('"')):
            return None
        return body[1:-1].replace('""', '"'), ending

    header = outer_body(nonempty[0])
    if header is None:
        return text, False
    try:
        header_cells = next(csv.reader([header[0]]))
    except csv.Error:
        return text, False
    if len(header_cells) <= 1:
        return text, False

    rows = [outer_body(line) for line in nonempty]
    if any(row is None for row in rows):
        return text, False
    if not any('""' in line for line in nonempty[1:]):
        return text, False

    rebuilt: list[str] = []
    for line in lines:
        row = outer_body(line)
        rebuilt.append(line if row is None else row[0] + row[1])
    return "".join(rebuilt), True


def parse_csv(text: str, *, max_rows: int) -> ParsedTable:  # noqa: C901 - 结构校验分支集中在一处更易审读
    text, unwrapped_outer_quotes = _unwrap_outer_quoted_csv(text)
    delimiter, sniffed = sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)

    try:
        header_row = next(reader)
    except StopIteration:
        _fail(ErrorCode.IMPORT_EMPTY_FILE, "文件为空，未找到表头", {"delimiter": delimiter})

    headers, duplicates = _build_headers(header_row)
    if duplicates:
        _fail(
            ErrorCode.IMPORT_INVALID_HEADER,
            f"表头存在重复列名：{', '.join(sorted(duplicates))}，请先修正表头",
            {"duplicates": sorted(duplicates)},
        )

    rows: list[dict[str, Any]] = []
    row_numbers: list[int] = []
    for row_index, cells in enumerate(reader, start=1):
        if not any((cell or "").strip() for cell in cells):
            continue  # 全空行跳过
        if len(cells) > len(headers):
            _fail(
                ErrorCode.IMPORT_INVALID_STRUCTURE,
                f"第 {row_index} 行有 {len(cells)} 列，多于表头的 {len(headers)} 列；"
                "请检查是否有未加引号的逗号或分隔符错误",
                {"row": row_index, "expected_columns": len(headers), "actual_columns": len(cells)},
            )
        padded = list(cells) + [""] * (len(headers) - len(cells))
        rows.append(dict(zip(headers, padded)))
        row_numbers.append(row_index)
        if len(rows) > max_rows:
            _fail(
                ErrorCode.IMPORT_TOO_MANY_ROWS,
                f"文件数据行超过上限 {max_rows} 行，请拆分后再导入（未做任何截断）",
                {"max_rows": max_rows},
            )

    if not rows:
        _fail(
            ErrorCode.IMPORT_EMPTY_FILE,
            "文件只有表头、没有数据行",
            {"headers": headers, "delimiter": delimiter},
        )

    notes = [] if sniffed else [f"分隔符未能自动嗅探，按首行出现最多的字符取 '{delimiter}'"]
    if unwrapped_outer_quotes:
        notes.append("检测到整行外层引号（Garmin 导出格式），已去除最外层引号后解析")
    return ParsedTable(
        detected_format="csv",
        encoding="",  # 由 parse_upload 填入
        headers=headers,
        rows=rows,
        row_numbers=row_numbers,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


def _json_rows(payload: Any) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in _JSON_ARRAY_KEYS:
            value = payload.get(key)
            if isinstance(value, list):
                return value
    _fail(
        ErrorCode.IMPORT_INVALID_STRUCTURE,
        "JSON 顶层必须是数组，或 {\"data\": [...]} / {\"activities\": [...]} / {\"items\": [...]}",
        {"top_level_type": type(payload).__name__},
    )
    raise AssertionError("unreachable")  # pragma: no cover


def _parse_json_decimal(literal: str) -> Decimal | str:
    try:
        return Decimal(literal)
    except InvalidOperation:
        # 保留超出 Decimal 指数范围的输入，由字段校验给出行级警告。
        return literal


def json_preview_value(value: Any) -> Any:
    """以 JSON 安全的方式返回样本，避免客户端数值解码改变来源值。"""
    if isinstance(value, Decimal):
        approximate = float(value)
        if Decimal(str(approximate)) == value:
            return approximate
        return str(value)
    if type(value) is int and abs(value) > 2**53 - 1:
        return str(value)
    if isinstance(value, dict):
        return {key: json_preview_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_preview_value(item) for item in value]
    return value


def parse_json(text: str, *, max_rows: int) -> ParsedTable:
    try:
        payload = json.loads(text, parse_float=_parse_json_decimal, parse_constant=str)
    except json.JSONDecodeError as exc:
        _fail(
            ErrorCode.IMPORT_INVALID_STRUCTURE,
            f"JSON 语法错误：第 {exc.lineno} 行第 {exc.colno} 列（{exc.msg}）",
            {"line": exc.lineno, "column": exc.colno},
        )

    synthetic = payload.get("synthetic", False) if isinstance(payload, dict) else False
    if type(synthetic) is not bool:
        _fail(ErrorCode.IMPORT_INVALID_STRUCTURE, "JSON 根级 synthetic 必须是布尔值",
              {"field": "synthetic"})

    items = _json_rows(payload)
    if not items:
        _fail(ErrorCode.IMPORT_EMPTY_FILE, "JSON 数组为空，没有可导入的记录", {"total_rows": 0})
    if len(items) > max_rows:
        _fail(
            ErrorCode.IMPORT_TOO_MANY_ROWS,
            f"JSON 记录数超过上限 {max_rows} 条，请拆分后再导入（未做任何截断）",
            {"max_rows": max_rows},
        )

    headers: list[str] = []
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            _fail(
                ErrorCode.IMPORT_INVALID_STRUCTURE,
                f"JSON 第 {index} 条记录不是对象（而是 {type(item).__name__}）",
                {"index": index, "type": type(item).__name__},
            )
        for key in item:
            if key not in seen:
                seen.add(key)
                headers.append(key)
        rows.append(dict(item))

    return ParsedTable(
        detected_format="json", encoding="", headers=headers, rows=rows,
        row_numbers=list(range(1, len(rows) + 1)),
        synthetic=synthetic,
    )


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def parse_upload(
    data: bytes,
    *,
    filename: str | None,
    format_hint: str | None,
    max_file_bytes: int,
    max_rows: int,
) -> ParsedTable:
    """字节 → ParsedTable。体积、空文件、格式、编码、结构问题都在这里拒绝。"""
    if len(data) > max_file_bytes:
        raise PayloadTooLargeError(
            f"文件超过上限 {max_file_bytes // (1024 * 1024)} MB",
            detail={"size_bytes": len(data), "max_bytes": max_file_bytes},
        )
    if not data.strip():
        _fail(ErrorCode.IMPORT_EMPTY_FILE, "文件为空（0 字节）", {"size_bytes": len(data)})

    text, encoding = decode_bytes(data)
    detected = detect_format(filename, format_hint, text)

    table = parse_csv(text, max_rows=max_rows) if detected == "csv" else parse_json(text, max_rows=max_rows)
    table.encoding = encoding
    return table


__all__ = [
    "ParsedTable",
    "decode_bytes",
    "detect_format",
    "parse_csv",
    "parse_json",
    "parse_upload",
    "sniff_delimiter",
]
