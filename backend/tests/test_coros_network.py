"""COROS 网络设置：三档模式、优先级、密码不外泄、格式校验。"""
from __future__ import annotations

import json

import pytest

from app.services import coros_network as net


@pytest.fixture()
def root(tmp_path, monkeypatch):
    """隔离数据根 + 清空环境变量，避免受宿主机代理影响。"""
    monkeypatch.setenv("RUNNERDATA_COROS_PROXY", "")
    from app.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr(net, "windows_system_proxy", lambda: None)
    return tmp_path


def test_default_is_auto_and_falls_back_to_direct(root, monkeypatch):
    monkeypatch.setattr(net, "_env_proxy", lambda: None)
    eff = net.effective(root)
    assert eff.mode == "auto" and eff.url is None and eff.source == "direct"
    assert "直连" in eff.display


def test_env_beats_system_but_loses_to_manual(root, monkeypatch):
    monkeypatch.setattr(net, "_env_proxy", lambda: "http://127.0.0.1:7897")
    monkeypatch.setattr(net, "windows_system_proxy", lambda: "http://127.0.0.1:1080")
    eff = net.effective(root)
    assert (eff.url, eff.source) == ("http://127.0.0.1:7897", "env")

    net.save_config(root, {"mode": "manual", "proxy": "http://127.0.0.1:8080"})
    eff = net.effective(root)
    assert (eff.url, eff.source) == ("http://127.0.0.1:8080", "manual")


def test_direct_mode_ignores_everything(root, monkeypatch):
    monkeypatch.setattr(net, "_env_proxy", lambda: "http://127.0.0.1:7897")
    monkeypatch.setattr(net, "windows_system_proxy", lambda: "http://127.0.0.1:1080")
    net.save_config(root, {"mode": "direct"})
    eff = net.effective(root)
    assert eff.url is None and eff.source == "direct"


def test_broken_manual_config_degrades_to_auto_not_silent_direct(root, monkeypatch):
    """手动配置写坏了：应回退到 env/system 探测，而不是悄悄直连。"""
    monkeypatch.setattr(net, "_env_proxy", lambda: "http://127.0.0.1:7897")
    path = net.config_path(root)
    path.write_text(json.dumps({"mode": "manual", "proxy": "不是地址"}), encoding="utf-8")
    eff = net.effective(root)
    assert eff.source == "env" and eff.url == "http://127.0.0.1:7897"


@pytest.mark.parametrize("raw", ["", "ftp://host:1", "http://", "http://host:0",
                                 "http://host:70000", "http://host:8080/path"])
def test_invalid_proxy_urls_are_rejected(raw):
    with pytest.raises(net.NetworkConfigError):
        net.validate_proxy_url(raw)


def test_proxy_url_is_normalized():
    assert net.validate_proxy_url("127.0.0.1:7897") == "http://127.0.0.1:7897"
    assert net.validate_proxy_url("https://PROXY.local:443/") == "https://proxy.local:443"


def test_password_is_encrypted_and_never_returned(root, monkeypatch):
    monkeypatch.setattr(net, "_env_proxy", lambda: None)
    saved = net.save_config(root, {"mode": "manual", "proxy": "http://127.0.0.1:8080",
                                   "username": "runner", "password": "s3cret"})
    assert saved["manual"]["has_password"] is True
    assert "s3cret" not in json.dumps(saved, ensure_ascii=False)

    raw = net.config_path(root).read_text(encoding="utf-8")
    assert "s3cret" not in raw                      # 明文不落盘
    assert "password_enc" in raw


def test_unknown_mode_rejected(root):
    with pytest.raises(net.NetworkConfigError):
        net.save_config(root, {"mode": "proxy"})


def test_describe_exposes_source_for_ui(root, monkeypatch):
    monkeypatch.setattr(net, "_env_proxy", lambda: None)
    monkeypatch.setattr(net, "windows_system_proxy", lambda: "http://127.0.0.1:1080")
    view = net.describe(root)
    assert view["effective"]["source"] == "system"
    assert view["effective"]["display"] == "http://127.0.0.1:1080"
    assert view["modes"] == ["auto", "direct", "manual"]
    assert view["system_proxy"] == "http://127.0.0.1:1080"


def test_coros_proxy_url_follows_saved_setting(root, monkeypatch):
    """`core.network.coros_proxy_url()` 必须读产品设置，而不只是环境变量。"""
    from app.core import network

    monkeypatch.setattr(net, "_env_proxy", lambda: None)
    monkeypatch.setattr(net, "windows_system_proxy", lambda: None)
    from app.core import data_root as data_root_module

    monkeypatch.setattr(data_root_module, "resolve_data_root", lambda: root)
    net.save_config(root, {"mode": "manual", "proxy": "http://127.0.0.1:9090"})
    assert network.coros_proxy_url() == "http://127.0.0.1:9090"

    net.save_config(root, {"mode": "direct"})
    assert network.coros_proxy_url() is None


def test_network_api_roundtrip(client, tmp_path, monkeypatch):
    """HTTP 层：读设置 → 存手动代理 → 再读，生效地址与来源一致。"""
    from app.services import coros_network as cfg

    monkeypatch.setattr(cfg, "_env_proxy", lambda: None)
    monkeypatch.setattr(cfg, "windows_system_proxy", lambda: None)
    # sources.py 直接 import 了 resolve_data_root，必须patch它的命名空间
    from app.api.v1 import sources as sources_module

    monkeypatch.setattr(sources_module, "resolve_data_root", lambda: tmp_path)

    got = client.get("/api/v1/sources/coros/network")
    assert got.status_code == 200, got.text
    assert got.json()["modes"] == ["auto", "direct", "manual"]

    saved = client.put("/api/v1/sources/coros/network",
                       json={"mode": "manual", "proxy": "127.0.0.1:8080",
                             "username": "u", "password": "p"})
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["effective"]["url"] == "http://127.0.0.1:8080"
    assert body["effective"]["source"] == "manual"
    assert body["manual"]["has_password"] is True

    bad = client.put("/api/v1/sources/coros/network",
                     json={"mode": "manual", "proxy": "http://host:99999"})
    assert bad.status_code in {400, 422}


def test_proxy_credentials_roundtrip(root, monkeypatch):
    """手动代理凭据：能存、能解出来用于认证，但永远不出现在 describe() 里。"""
    monkeypatch.setattr(net, "_env_proxy", lambda: None)
    net.save_config(root, {"mode": "manual", "proxy": "http://127.0.0.1:8080",
                           "username": "runner", "password": "s3cret"})
    creds = net.proxy_credentials(root)
    assert creds == ("runner", "s3cret")
    assert "s3cret" not in json.dumps(net.describe(root), ensure_ascii=False)

    net.save_config(root, {"mode": "direct"})
    assert net.proxy_credentials(root) is None


def test_opener_installs_proxy_auth_only_when_configured(root, monkeypatch):
    from app.core import network

    monkeypatch.setattr(net, "_env_proxy", lambda: None)
    from app.core import data_root as data_root_module

    monkeypatch.setattr(data_root_module, "resolve_data_root", lambda: root)

    plain = network.build_proxy_opener("http://127.0.0.1:8080")
    assert not any(isinstance(handler, network.urllib.request.ProxyBasicAuthHandler)
                   for handler in plain.handlers)

    net.save_config(root, {"mode": "manual", "proxy": "http://127.0.0.1:8080",
                           "username": "runner", "password": "s3cret"})
    authed = network.build_proxy_opener("http://127.0.0.1:8080")
    assert any(isinstance(handler, network.urllib.request.ProxyBasicAuthHandler)
               for handler in authed.handlers)

    direct = network.build_proxy_opener(None)
    assert not any(isinstance(handler, network.urllib.request.ProxyBasicAuthHandler)
                   for handler in direct.handlers)
