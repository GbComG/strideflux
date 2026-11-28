"""P2-T1 解析层单测：编码、分隔符、结构、上限（对应用例 U-01～U-16）。"""

from __future__ import annotations

import json

import pytest

from app.core.errors import ErrorCode, PayloadTooLargeError, ValidationAppError
from app.services.import_parser import decode_bytes, detect_format, parse_upload

MAX_BYTES = 1024 * 1024
MAX_ROWS = 100

CSV_TEXT = "日期,类型,距离,时长,平均心率\n2026-11-01 07:30:00,跑步,5.0,30:00,148\n"


def parse_csv_bytes(
    data: bytes,
    *,
    filename: str | None = "run.csv",
    format_hint: str | None = None,
    max_rows: int = MAX_ROWS,
    max_file_bytes: int = MAX_BYTES,
):
    return parse_upload(
        data,
        filename=filename,
        format_hint=format_hint,
        max_file_bytes=max_file_bytes,
        max_rows=max_rows,
    )


def error_code_of(func, *args, **kwargs) -> str:
    with pytest.raises(ValidationAppError) as exc_info:
        func(*args, **kwargs)
    return exc_info.value.code


def test_u01_utf8_bom_detected():
    table = parse_csv_bytes(CSV_TEXT.encode("utf-8-sig"))
    assert table.encoding == "utf-8-sig"
    assert table.headers[0] == "日期"  # BOM 不得残留在表头


def test_u02_plain_utf8():
    table = parse_csv_bytes(CSV_TEXT.encode("utf-8"))
    assert table.encoding == "utf-8"
    assert table.headers == ["日期", "类型", "距离", "时长", "平均心率"]
    assert table.total_rows == 1


def test_u02b_outer_quoted_garmin_csv_unwrapped():
    """Garmin 整行外层引号：去掉一层后按正常 CSV 解析，不丢字段内逗号。"""
    text = (
        '"活动类型,日期,距离,时间,平均心率"\n'
        '"跑步,2026-11-01 07:30:00,""5,000"",""30:00"",""148"""\n'
    )
    table = parse_csv_bytes(text.encode("utf-8"))
    assert table.headers == ["活动类型", "日期", "距离", "时间", "平均心率"]
    assert table.total_rows == 1
    assert table.rows[0]["距离"] == "5,000"
    assert table.rows[0]["时间"] == "30:00"
    assert any("外层引号" in note for note in table.notes)


def test_u03_gbk_decoded():
    table = parse_csv_bytes(CSV_TEXT.encode("gbk"))
    assert table.encoding == "gbk"
    assert table.headers[2] == "距离"


def test_u04_undecodable_bytes_rejected():
    with pytest.raises(ValidationAppError) as exc_info:
        decode_bytes(b"\x81\x20")
    assert exc_info.value.code == ErrorCode.IMPORT_ENCODING_UNDETECTED


def test_u05_comma_delimiter():
    table = parse_csv_bytes(CSV_TEXT.encode("utf-8"))
    assert table.headers == ["日期", "类型", "距离", "时长", "平均心率"]


def test_u06_semicolon_delimiter():
    text = "日期;类型;距离;时长\n2026-11-01 07:30:00;跑步;5.0;30:00\n"
    table = parse_csv_bytes(text.encode("utf-8"))
    assert table.headers == ["日期", "类型", "距离", "时长"]
    assert table.rows[0]["距离"] == "5.0"


def test_u07_tab_delimiter():
    text = "日期\t类型\t距离\t时长\n2026-11-01 07:30:00\t跑步\t5.0\t30:00\n"
    table = parse_csv_bytes(text.encode("utf-8"))
    assert table.headers == ["日期", "类型", "距离", "时长"]


def test_u08_duplicate_headers_rejected():
    text = "日期,距离,距离,时长\n2026-11-01 07:30:00,5.0,5.1,30:00\n"
    assert error_code_of(parse_csv_bytes, text.encode("utf-8")) == ErrorCode.IMPORT_INVALID_HEADER


def test_u09_empty_file_and_header_only_rejected():
    assert error_code_of(parse_csv_bytes, b"") == ErrorCode.IMPORT_EMPTY_FILE
    assert error_code_of(parse_csv_bytes, "日期,距离,时长\n".encode("utf-8")) == ErrorCode.IMPORT_EMPTY_FILE


def test_u10_too_many_rows_rejected_not_truncated():
    text = "日期,距离,时长\n" + "".join(f"2026-11-0{index} 07:00:00,5.0,30:00\n" for index in range(1, 4))
    assert error_code_of(parse_csv_bytes, text.encode("utf-8"), max_rows=2) == ErrorCode.IMPORT_TOO_MANY_ROWS


def test_u11_u13_json_structures():
    items = [{"日期": "2026-11-01 07:30:00", "距离": 5.0, "时长": 1800}]
    for payload in (items, {"data": items}, {"activities": items}, {"items": items}):
        table = parse_csv_bytes(
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            filename="run.json",
        )
        assert table.detected_format == "json"
        assert table.total_rows == 1
        assert table.headers == ["日期", "距离", "时长"]


def test_u14_json_non_object_element_rejected():
    payload = json.dumps([{"日期": "2026-11-01"}, "bad"]).encode("utf-8")
    assert error_code_of(parse_csv_bytes, payload, filename="x.json") == ErrorCode.IMPORT_INVALID_STRUCTURE


def test_u15_format_sniffed_when_extension_unknown():
    data = json.dumps([{"日期": "2026-11-01", "距离": 5, "时长": 1800}]).encode("utf-8")
    assert detect_format("export.dat", None, data.decode("utf-8")) == "json"
    table = parse_csv_bytes(data, filename="export.dat")
    assert table.detected_format == "json"


def test_u16_blank_rows_skipped():
    text = "日期,距离,时长\n2026-11-01 07:30:00,5.0,30:00\n,,\n2026-11-02 07:30:00,6.0,33:00\n"
    table = parse_csv_bytes(text.encode("utf-8"))
    assert table.total_rows == 2


def test_file_size_limit_enforced():
    with pytest.raises(PayloadTooLargeError):
        parse_upload(
            b"a,b,c\n" + b"1,2,3\n" * 100,
            filename="big.csv",
            format_hint=None,
            max_file_bytes=10,
            max_rows=MAX_ROWS,
        )


def test_unsupported_format_rejected():
    assert (
        error_code_of(parse_csv_bytes, b"hello world\nno delimiters here\n", filename="notes.txt")
        == ErrorCode.IMPORT_UNSUPPORTED_FORMAT
    )
    assert (
        error_code_of(parse_csv_bytes, CSV_TEXT.encode("utf-8"), format_hint="xlsx")
        == ErrorCode.IMPORT_UNSUPPORTED_FORMAT
    )
