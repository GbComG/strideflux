"""The read-only tools and argument bounds for the V1 owner acceptance batch."""
from __future__ import annotations

from dataclasses import dataclass

from app.adapters import coros_gate, garmin_contract
from app.adapters.garmin_health import TOOL_PINS


@dataclass(frozen=True, slots=True)
class AcceptanceTool:
    vendor: str
    normalized_sha256: str
    full_sha256: str


_COROS = {
    "querySleepOverview": AcceptanceTool("coros",
        "649e39ca9c4ee5b6140f0e7d02d458d92545263d0ff0bf6981d9170822bb3695",
        "097c732e8339316245eb479e9330f5de4d9f12ae2f62520ca9fe0686e5f4321a"),
    "querySleepHrv": AcceptanceTool("coros",
        "fd4fe45726cb8905db4566eac310adf88260a43c6cccfb38a607c7228ae4b620",
        "149605fb0c4865592b280f18544ebdaf95f37f300d7ac5ee0be7406a6bb553b0"),
    "queryFitnessAssessmentOverview": AcceptanceTool("coros",
        "c5f1ea5574c078dc616225ef7cf277c7f2c16524feb8081fb41a5ba551732154",
        "217a8934526dcd2265decbb4ebf7c23b4692a3c09310dbdfb9f67136c2485131"),
    "downloadActivityFitFiles": AcceptanceTool("coros",
        "e0aa4e74dc4f8947ec5019a9a3fc3c246de9a389ab5da31c975d142aa3c6e9c6",
        "b63123b2a8d9cd4e5d05e5d92825c563b7582ef23b14e166d519167f002491f2"),
}
# Full descriptors regenerated from the installed deployment's tool registry.
_GARMIN_FULL = {
    "get_activities_by_date": "36c275ee500ee3552ad614b7f9ea95de57c806aea8632c0ff949a001e134d641",
    "get_activity": "a888cad6b23314a4e070fa5e22aa2a660f02acefb64fa7299cbddf7a3a96862e",
    "get_activity_splits": "f51d7cdee229203eac2036ee52109a8e8194e779240f10fa2d52f58c95ba17ef",
    "get_activity_fit_data": "f72c356b56cb3eca7d03e122486fc86cd8a20d55a1c6d5bcdbc04a9b0dfcbeb9",
    "get_body_battery": "c3d0f1b8ef02bd91fe413c278a8ca7bf0766c5eac0e1d6dc36502cc25dc98b1b",
    "get_sleep_data": "a017e63ae8abd2b8bc5dcab1400a469bb1a4d05822b6dcc0a1476db6b75fc886",
    "get_recovery_time_remaining": "4a8daf107e3db600a869e235d43c6bc3ef181cc3fe4399cdbdf8396b35c511ba",
    "get_hrv_data": "9616929fef5814cb5248bab2dd13af74d5f83db575fa9976ab56b83ab2668c61",
    "get_lactate_threshold": "7684e0070e8895b0729ad823183ec1fb32f132acc6fa01031949a1133483647c",
}

_TOOLS = {
    **_COROS,
    **{name: AcceptanceTool("garmin", garmin_contract.PINNED_FINGERPRINTS[name], _GARMIN_FULL[name])
       for name in garmin_contract.READ_TOOLS},
    garmin_contract.FIT_TOOL: AcceptanceTool(
        "garmin", garmin_contract.FIT_TOOL_FINGERPRINT, _GARMIN_FULL[garmin_contract.FIT_TOOL]
    ),
    **{name: AcceptanceTool("garmin", TOOL_PINS[name], _GARMIN_FULL[name]) for name in (
        "get_sleep_data", "get_hrv_data", "get_lactate_threshold", "get_body_battery",
        "get_recovery_time_remaining",
    )},
}


def acceptance_tool(operation: str) -> tuple[str, AcceptanceTool] | None:
    prefix = "v1_acceptance:"
    if not isinstance(operation, str) or not operation.startswith(prefix):
        return None
    name = operation.removeprefix(prefix)
    spec = _TOOLS.get(name)
    return (name, spec) if spec else None


def acceptance_arguments(tool: str, arguments: dict) -> dict:
    if not isinstance(arguments, dict):
        raise ValueError("Arguments must be an object")
    garmin_date = "2026-10-06"
    window = {"start_date": garmin_date, "end_date": garmin_date}
    exact = {
        "querySleepOverview": {"startDate": "20260922", "endDate": "20260927"},
        "querySleepHrv": {"startDate": "20260922", "endDate": "20260927"},
        "queryFitnessAssessmentOverview": {},
        "get_activities_by_date": {**window, "page": 0, "page_size": 1, "activity_type": "running"},
        "get_sleep_data": {"date": garmin_date},
        "get_hrv_data": {"date": garmin_date, "return_timeseries": True},
        "get_lactate_threshold": {},
        "get_body_battery": window,
        "get_recovery_time_remaining": {"date": garmin_date},
    }
    if tool in exact:
        expected = exact[tool]
        if (arguments.keys() == expected.keys()
                and all(type(arguments[k]) is type(v) and arguments[k] == v for k, v in expected.items())):
            return arguments
    elif tool == "downloadActivityFitFiles":
        label = arguments.get("labelId")
        sport = arguments.get("sportType")
        limit = arguments.get("limit")
        if (arguments.keys() == {"labelId", "sportType", "limit"}
                and type(label) is str and label.isascii() and label.isdecimal() and len(label) <= 32
                and type(sport) is int and 0 <= sport <= 65535
                and type(limit) is int and limit == 1):
            return arguments
    elif tool in {"get_activity", "get_activity_splits", garmin_contract.FIT_TOOL}:
        activity_id = arguments.get("activity_id")
        expected = {"activity_id": activity_id}
        if tool == garmin_contract.FIT_TOOL:
            expected["include_records"] = True
        if (type(activity_id) is int and 0 < activity_id < 10**19 and arguments == expected
                and (tool != garmin_contract.FIT_TOOL or arguments.get("include_records") is True)):
            return arguments
    raise ValueError("Arguments exceed the V1 acceptance scope")


def verify_descriptor(name: str, spec: AcceptanceTool, descriptor: dict) -> str | None:
    schema = descriptor.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return None
    if spec.vendor == "coros":
        check = coros_gate.verify_tools([descriptor], required=(name,), pinned={name: spec.normalized_sha256})
        return check.hashes.get(name) if check.ok else None
    annotations = descriptor.get("annotations")
    if (not isinstance(annotations, dict) or annotations.get("readOnlyHint") is not True
            or annotations.get("destructiveHint") is not False):
        return None
    digest = garmin_contract.fingerprint_tool(descriptor)
    return digest if digest == spec.normalized_sha256 else None
