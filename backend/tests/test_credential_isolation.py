"""Credential directory isolation: per-owner paths, whitelisted child env, owner-only ACL."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from app.services import garmin_sidecar as sidecar

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows path/ACL semantics")


@pytest.fixture()
def managers(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    first = sidecar.GarminSidecar(bundle, tmp_path / "data", owner=7)
    second = sidecar.GarminSidecar(bundle, tmp_path / "data", owner=8)
    return first, second


def test_child_environment_is_whitelisted_and_owned(tmp_path, managers, monkeypatch):
    first, _ = managers
    foreign_profile = tmp_path / "foreign-profile"
    monkeypatch.setenv("GARMINTOKENS", str(foreign_profile / "tokens"))
    monkeypatch.setenv("GARMINTOKENS_BASE64", str(foreign_profile / "export"))
    monkeypatch.setenv("APPDATA", str(foreign_profile / "AppData" / "Roaming"))
    monkeypatch.setenv("USERPROFILE", str(foreign_profile))
    monkeypatch.setenv("GARMIN_MCP_HTTP_TOKEN", "leaked")
    monkeypatch.setenv("GARMIN_IS_CN", "false")
    env = first._env()
    inherited = {"SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP"}
    fixed = {"GARMINTOKENS", "GARMINTOKENS_BASE64", "PYTHONNOUSERSITE", "GARMIN_IS_CN"}
    assert set(env) == {key for key in os.environ if key.upper() in inherited} | fixed
    assert env["GARMIN_IS_CN"] == "true"
    assert env["GARMINTOKENS"] == str(first.data / "credentials")
    assert env["GARMINTOKENS_BASE64"] == str(first.data / "credentials.export")
    for key in ("APPDATA", "USERPROFILE", "GARMIN_MCP_HTTP_TOKEN"):
        assert key not in env
    assert foreign_profile.name not in json.dumps(env)


def test_owners_get_separate_directories_within_the_data_root(tmp_path, managers):
    first, second = managers
    root = (tmp_path / "data").resolve()
    assert first.data.resolve().is_relative_to(root)
    assert second.data.resolve().is_relative_to(root)
    assert first.data != second.data
    assert not second.data.is_relative_to(first.data)
    assert str(first.data / "credentials") not in second._env()["GARMINTOKENS"]
    assert first._env()["GARMINTOKENS"] != second._env()["GARMINTOKENS"]


def test_private_directory_has_exactly_the_current_user_ace(tmp_path):
    target = tmp_path / "credentials"
    target.mkdir()
    sidecar._make_private(target)
    script = (
        "$d=[IO.DirectoryInfo]::new($env:RUNNERDATA_ACL_TARGET);"
        "$s=$d.GetAccessControl();"
        "$r=$s.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]);"
        "@{protected=$s.AreAccessRulesProtected;sids=@($r|ForEach-Object{$_.IdentityReference.Value})}|ConvertTo-Json -Compress"
    )
    env = dict(os.environ, RUNNERDATA_ACL_TARGET=str(target))
    out = subprocess.run(
        [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
         "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=True,
    )
    payload = json.loads(out.stdout.strip())
    who = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    current_sid = who.stdout.strip().strip('"').split('","')[-1].strip('"')
    assert payload["protected"] is True
    assert payload["sids"] == [current_sid]
