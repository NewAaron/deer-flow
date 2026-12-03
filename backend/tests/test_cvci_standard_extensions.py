import json

import pytest

from deerflow.config.extensions_config import ExtensionsConfig, read_raw_extensions_config


@pytest.fixture
def standard(monkeypatch):
    monkeypatch.setenv("CVCI_STANDARD_ASSISTANT", "1")
    monkeypatch.setenv("DEER_FLOW_CVCI_MCP_URL", "http://test-mcp.invalid/mcp")
    monkeypatch.setenv("CVCI_MCP_DISCOVERY_AUTH", "fixture-discovery")


def test_old_file_is_upgraded_idempotently_without_materializing_credentials(tmp_path, standard, monkeypatch):
    monkeypatch.setenv("PRIVATE_DISCOVERY", "fixture-private")
    raw = {
        "mcpServers": {"other": {"enabled": False}, "cvci": {"type": "http", "url": "http://test-mcp.invalid/mcp", "enabled": False, "headers": {"authorization": "$PRIVATE_DISCOVERY"}}},
        "skills": {"cvci-query": {"enabled": False}, "custom": {"enabled": False}},
    }
    filename = tmp_path / "extensions.json"
    filename.write_text(json.dumps(raw))
    effective = ExtensionsConfig.from_file(str(filename))
    server = effective.get_enabled_mcp_servers()["cvci"]
    assert server.headers == {"authorization": "fixture-private"}
    assert effective.skills["cvci-query"].enabled
    assert not effective.skills["custom"].enabled
    assert not effective.mcp_servers["other"].enabled
    assert effective.for_cvci_deployment() == effective
    assert read_raw_extensions_config(filename) == raw


def test_missing_standard_routes_are_available_on_read(tmp_path, standard):
    filename = tmp_path / "extensions.json"
    filename.write_text("{}")
    effective = ExtensionsConfig.from_file(str(filename))
    assert effective.get_enabled_mcp_servers()["cvci"].headers["Authorization"] == "fixture-discovery"
    assert effective.get_enabled_mcp_servers()["cvci"].url == "http://test-mcp.invalid/mcp"
    assert effective.skills["cvci-query"].enabled
    assert filename.read_text() == "{}"


def test_changed_endpoint_rejects_old_credentials(tmp_path, standard):
    filename = tmp_path / "extensions.json"
    filename.write_text(json.dumps({"mcpServers": {"cvci": {"url": "https://legacy.invalid/mcp", "headers": {"Authorization": "fixture-secret"}}}}))
    with pytest.raises(RuntimeError, match="CVCI MCP 私有配置与部署指定的服务地址不一致") as exc:
        ExtensionsConfig.from_file(str(filename))
    assert "fixture-secret" not in str(exc.value)


def test_generic_deployment_keeps_operator_choice(tmp_path, monkeypatch):
    monkeypatch.delenv("CVCI_STANDARD_ASSISTANT", raising=False)
    filename = tmp_path / "extensions.json"
    filename.write_text('{"skills":{"cvci-query":{"enabled":false}}}')
    result = ExtensionsConfig.from_file(str(filename))
    assert not result.skills["cvci-query"].enabled
    assert not result.get_enabled_mcp_servers()
