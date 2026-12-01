"""把测试用真实 FIT 的 GPS 轨迹去标识化（镜像到南半球），保持距离几何不变。

为什么必须做：`fit_real_activity.fit` 来自真实账号，内含 322 个真实 GPS 点
（起点落在用户常住城市的田径场）。仓库是公开的，原样提交等于公开用户的常跑地点。

做法：只改 `record`(global 20) 消息里 lat/lon 两个 sint32 半圆值，映射为
``lat' = -lat``、``lon' = 180 - lon``。这是等距变换（球面距离完全不变），
所以 FIT 里由 GPS 推导的距离、配速、圈次一致性检查全部保持原样；
重算文件尾部 CRC-16 后仍是一个合法 FIT。

用法：python sanitize_fit_fixture.py <in.fit> <out.fit>
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

SEMICIRCLE = 180.0 / (2 ** 31)


def crc16(data: bytes) -> int:
    table = []
    for byte in range(256):
        crc = byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
        table.append(crc)
    value = 0
    for byte in data:
        value = (value >> 8) ^ table[(value ^ byte) & 0xFF]
    return value


def sanitize(raw: bytes) -> tuple[bytes, int]:
    header_size = raw[0]
    body = bytearray(raw)
    offset = header_size
    data_size = struct.unpack_from("<I", raw, 4)[0]
    end = header_size + data_size  # 数据区结束，末两字节是文件 CRC
    definitions: dict[int, list[tuple[int, int, int]]] = {}
    patched = 0
    while offset < end:
        header = body[offset]
        offset += 1
        if header & 0x80:  # compressed timestamp header：数据消息，无时间戳字段
            local_type = (header >> 5) & 0x03
            entry = definitions.get(local_type)
            if entry is None:
                raise SystemExit(f"compressed header without definition at {offset}")
            offset += sum(size for _num, size, _base in entry[1])
            continue
        if header & 0x40:  # definition message
            local_type = header & 0x0F
            architecture = body[offset + 1]
            global_num = struct.unpack_from("<H" if architecture == 0 else ">H", body, offset + 2)[0]
            field_count = body[offset + 4]
            cursor = offset + 5
            fields = []
            for _ in range(field_count):
                fields.append((body[cursor], body[cursor + 1], body[cursor + 2]))
                cursor += 3
            if header & 0x20:  # developer fields present
                dev_count = body[cursor]
                cursor += 1 + dev_count * 3
            definitions[local_type] = (global_num, fields)
            offset = cursor
        else:  # data message
            local_type = header & 0x0F
            entry = definitions.get(local_type)
            if entry is None:
                raise SystemExit(f"undefined local type {local_type} at {offset}")
            global_num, fields = entry
            for field_num, size, _base in fields:
                if global_num == 20 and field_num in (0, 1) and size == 4:
                    value = struct.unpack_from("<i", body, offset)[0]
                    if value == 0x7FFFFFFF:  # sint32 无效哨兵：不是坐标，不能镜像
                        offset += size
                        continue
                    degrees = value * SEMICIRCLE
                    shifted = (-degrees if field_num == 0 else 180.0 - degrees) / SEMICIRCLE
                    struct.pack_into("<i", body, offset, int(round(shifted)))
                    patched += 1
                offset += size
    struct.pack_into("<H", body, len(body) - 2, crc16(bytes(body[:-2])))
    return bytes(body), patched


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__)
        return 2
    src, dst = Path(argv[1]), Path(argv[2])
    data, patched = sanitize(src.read_bytes())
    dst.write_bytes(data)
    print(f"sanitized {src.name} -> {dst.name}: patched {patched} coordinates, {len(data)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
