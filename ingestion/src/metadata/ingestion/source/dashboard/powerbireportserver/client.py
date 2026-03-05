#  Copyright 2026 Collate
#  Licensed under the Collate Community License, Version 1.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#  https://github.com/open-metadata/OpenMetadata/blob/main/ingestion/LICENSE
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
"""
Power BI Report Server API client.
"""
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

try:
    from requests_ntlm import HttpNtlmAuth
except ImportError:
    HttpNtlmAuth = None

from metadata.generated.schema.entity.services.connections.dashboard.powerBIReportServerConnection import (
    PowerBIReportServerConnection,
)
from metadata.ingestion.connections.test_connections import SourceConnectionException
from metadata.utils.helpers import clean_uri
from metadata.utils.logger import ingestion_logger

logger = ingestion_logger()

API_TIMEOUT = 30
DEFAULT_WEB_PORTAL_VIRTUAL_DIRECTORY = "Reports"


class PowerBIReportServerApiClient:
    """
    Client handling Power BI Report Server REST API communication.
    """

    def __init__(self, config: PowerBIReportServerConnection):
        self.config = config
        self.host_port = clean_uri(str(config.hostPort))
        self.web_portal_virtual_directory = (
            config.webPortalVirtualDirectory or DEFAULT_WEB_PORTAL_VIRTUAL_DIRECTORY
        ).strip("/")
        self.username = config.username
        self.password = (
            config.password.get_secret_value() if config.password else None
        )
        self._using_ntlm = False

        self._session = requests.Session()
        self._session.headers.update({"Accept": "application/json"})
        if self.username and self.password:
            self._session.auth = (self.username, self.password)

        self._api_roots = self._build_api_roots()

    def _build_api_roots(self) -> List[str]:
        roots = [f"{self.host_port}/api/v2.0"]

        parsed = urlparse(self.host_port)
        base_path = parsed.path.strip("/").lower()
        portal_dir = self.web_portal_virtual_directory.lower()

        if portal_dir and not base_path.endswith(portal_dir):
            roots.append(
                f"{self.host_port}/{self.web_portal_virtual_directory}/api/v2.0"
            )

        deduped_roots = []
        for root in roots:
            cleaned = clean_uri(root)
            if cleaned not in deduped_roots:
                deduped_roots.append(cleaned)

        return deduped_roots

    @staticmethod
    def _extract_items(payload: Any) -> List[Dict[str, Any]]:
        """
        Normalize different OData response envelopes into a list.
        """
        if isinstance(payload, list):
            return payload

        if isinstance(payload, dict):
            if isinstance(payload.get("value"), list):
                return payload["value"]

            d_payload = payload.get("d")
            if isinstance(d_payload, dict) and isinstance(
                d_payload.get("results"), list
            ):
                return d_payload["results"]

            if isinstance(payload.get("Items"), list):
                return payload["Items"]

        return []

    @staticmethod
    def _is_powerbi_report(item: Dict[str, Any]) -> bool:
        item_type = str(item.get("Type") or item.get("TypeName") or "").lower()
        return item_type in {"powerbireport", "power bi report", "13"}

    @staticmethod
    def _is_ntlm_challenge(response: requests.Response) -> bool:
        authenticate_header = response.headers.get("WWW-Authenticate", "")
        return "ntlm" in authenticate_header.lower()

    def _switch_to_ntlm(self) -> bool:
        if self._using_ntlm:
            return True

        if not (self.username and self.password):
            return False

        if HttpNtlmAuth is None:
            logger.warning(
                "Power BI Report Server requested NTLM authentication but "
                "`requests-ntlm` is not installed. Install "
                "`openmetadata-ingestion[powerbireportserver]`."
            )
            return False

        self._session.auth = HttpNtlmAuth(self.username, self.password)
        self._using_ntlm = True
        logger.info(
            "Power BI Report Server requested NTLM authentication. "
            "Retrying request with NTLM credentials."
        )
        return True

    def _request(
        self, method: str, path: str, params: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        errors = []
        for api_root in self._api_roots:
            url = f"{api_root}/{path.lstrip('/')}"
            try:
                response = self._session.request(
                    method=method,
                    url=url,
                    params=params,
                    timeout=API_TIMEOUT,
                )
                if response.status_code == 404:
                    continue

                if (
                    response.status_code == 401
                    and self._is_ntlm_challenge(response)
                    and self._switch_to_ntlm()
                ):
                    response = self._session.request(
                        method=method,
                        url=url,
                        params=params,
                        timeout=API_TIMEOUT,
                    )
                    if response.status_code == 404:
                        continue

                if response.status_code == 401 and self._is_ntlm_challenge(response):
                    errors.append(
                        f"{url}: Server requires NTLM authentication. "
                        "Install `openmetadata-ingestion[powerbireportserver]` "
                        "and use username in `DOMAIN\\\\user` or `user@domain` format."
                    )
                    continue

                response.raise_for_status()
                return response.json() if response.text else {}
            except Exception as exc:
                errors.append(f"{url}: {exc}")

        msg = (
            "Failed to execute Power BI Report Server API request "
            f"for endpoint `{path}`. Tried {len(self._api_roots)} base URL(s). "
            f"Details: {' | '.join(errors)}"
        )
        raise SourceConnectionException(msg)

    def fetch_reports(self) -> List[Dict[str, Any]]:
        """
        Fetch all available Power BI reports from PBIRS.
        """
        try:
            reports_payload = self._request("GET", "PowerBIReports")
            reports = self._extract_items(reports_payload)
            if reports:
                return reports
        except SourceConnectionException as exc:
            logger.debug(f"Unable to fetch `PowerBIReports` endpoint: {exc}")

        # Fallback for installations exposing only CatalogItems.
        catalog_payload = self._request("GET", "CatalogItems")
        catalog_items = self._extract_items(catalog_payload)

        return [item for item in catalog_items if self._is_powerbi_report(item)]

    def close(self) -> None:
        if self._session:
            self._session.close()
