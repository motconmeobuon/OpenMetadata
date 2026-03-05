from types import SimpleNamespace

import pytest
import requests

from metadata.ingestion.connections.test_connections import SourceConnectionException
from metadata.ingestion.source.dashboard.powerbireportserver.client import (
    PowerBIReportServerApiClient,
)
from metadata.ingestion.source.dashboard.powerbireportserver.metadata import (
    PowerBIReportServerSource,
)


class SecretStrMock:
    def __init__(self, value: str):
        self._value = value

    def get_secret_value(self) -> str:
        return self._value


def build_config(host_port="http://localhost:8080", virtual_directory="Reports"):
    return SimpleNamespace(
        hostPort=host_port,
        webPortalVirtualDirectory=virtual_directory,
        username="user",
        password=SecretStrMock("password"),
    )


class MockResponse:
    def __init__(self, status_code, headers=None, payload=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._payload = payload or {}
        self.text = "payload" if payload is not None else ""

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=self)

    def json(self):
        return self._payload


def test_build_api_roots_with_virtual_directory():
    client = PowerBIReportServerApiClient(build_config())

    assert f"{client.host_port}/api/v2.0" in client._api_roots
    assert (
        f"{client.host_port}/{client.web_portal_virtual_directory}/api/v2.0"
        in client._api_roots
    )

    client.close()


def test_fetch_reports_falls_back_to_catalog_items(monkeypatch):
    client = PowerBIReportServerApiClient(build_config())

    responses = {
        "PowerBIReports": {"value": []},
        "CatalogItems": {
            "value": [
                {"Type": "PowerBIReport", "Name": "Revenue"},
                {"Type": "Folder", "Name": "Shared"},
            ]
        },
    }

    def mock_request(_method, path, params=None):
        return responses[path]

    monkeypatch.setattr(client, "_request", mock_request)
    reports = client.fetch_reports()

    assert len(reports) == 1
    assert reports[0]["Name"] == "Revenue"

    client.close()


def test_request_retries_with_ntlm_when_server_challenges(monkeypatch):
    client = PowerBIReportServerApiClient(build_config())

    class FakeNtlmAuth:
        def __init__(self, username, password):
            self.username = username
            self.password = password

    monkeypatch.setattr(
        "metadata.ingestion.source.dashboard.powerbireportserver.client.HttpNtlmAuth",
        FakeNtlmAuth,
    )

    request_calls = {"count": 0}

    def mock_request(*args, **kwargs):
        del args, kwargs
        request_calls["count"] += 1
        if request_calls["count"] == 1:
            return MockResponse(401, headers={"WWW-Authenticate": "NTLM"})
        return MockResponse(
            200, payload={"value": [{"Type": "PowerBIReport", "Name": "Revenue"}]}
        )

    monkeypatch.setattr(client._session, "request", mock_request)
    payload = client._request("GET", "CatalogItems")

    assert request_calls["count"] == 2
    assert payload["value"][0]["Name"] == "Revenue"
    assert client._using_ntlm is True
    assert isinstance(client._session.auth, FakeNtlmAuth)

    client.close()


def test_request_raises_when_ntlm_dependency_is_missing(monkeypatch):
    client = PowerBIReportServerApiClient(build_config())

    monkeypatch.setattr(
        "metadata.ingestion.source.dashboard.powerbireportserver.client.HttpNtlmAuth",
        None,
    )

    def mock_request(*args, **kwargs):
        del args, kwargs
        return MockResponse(401, headers={"WWW-Authenticate": "NTLM"})

    monkeypatch.setattr(client._session, "request", mock_request)

    with pytest.raises(SourceConnectionException, match="Server requires NTLM"):
        client._request("GET", "CatalogItems")

    client.close()


def test_extract_project_name_from_report_path():
    report = {"Path": "/Finance/Revenue"}
    assert PowerBIReportServerSource._extract_project_name(report) == "Finance"

    root_report = {"Path": "/Revenue"}
    assert PowerBIReportServerSource._extract_project_name(root_report) == "root"
