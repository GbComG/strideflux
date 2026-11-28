"""Original synthetic descriptors for public COROS regression tests."""

from __future__ import annotations

import json
import os
from pathlib import Path


def load_private_descriptor(name: str) -> dict | None:
    """Opt in to archived contract verification on an authorized runner."""
    archive = os.environ.get("RUNNERDATA_PRIVATE_COROS_SCHEMA")
    if not archive:
        return None
    tools = json.loads(Path(archive).read_bytes())
    record = next(tool for tool in tools if tool["name"] == name)
    descriptor = dict(record) if name == "queryDevices" else {
        key: record[key] for key in ("name", "description", "annotations")
    }
    descriptor["inputSchema"] = {
        "type": "object",
        "properties": record["parameters"],
        "required": record["required"],
    }
    descriptor.pop("parameters", None)
    descriptor.pop("required", None)
    return descriptor


def synthetic_descriptor(name: str) -> dict:
    properties = {}
    hints = {"readOnlyHint": True, "destructiveHint": False}
    if name == "queryDevices":
        hints["openWorldHint"] = False
    else:
        properties = {"labelId": {"type": "string"}, "sportType": {"type": "integer"}}
    return {
        "name": name,
        "description": f"Synthetic {name} test descriptor.",
        "annotations": hints,
        "inputSchema": {"type": "object", "properties": properties, "required": list(properties)},
    }
