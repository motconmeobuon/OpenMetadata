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
Power BI Report Server source module.
"""
import hashlib
import re
import traceback
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import quote

from metadata.generated.schema.api.data.createChart import CreateChartRequest
from metadata.generated.schema.api.data.createDashboard import CreateDashboardRequest
from metadata.generated.schema.api.lineage.addLineage import AddLineageRequest
from metadata.generated.schema.entity.data.chart import Chart
from metadata.generated.schema.entity.services.connections.dashboard.powerBIReportServerConnection import (
    PowerBIReportServerConnection,
)
from metadata.generated.schema.entity.services.ingestionPipelines.status import (
    StackTraceError,
)
from metadata.generated.schema.metadataIngestion.workflow import (
    Source as WorkflowSource,
)
from metadata.generated.schema.type.basic import (
    EntityName,
    FullyQualifiedEntityName,
    Markdown,
    SourceUrl,
)
from metadata.ingestion.api.models import Either
from metadata.ingestion.api.steps import InvalidSourceException
from metadata.ingestion.ometa.ometa_api import OpenMetadata
from metadata.ingestion.source.dashboard.dashboard_service import DashboardServiceSource
from metadata.ingestion.source.dashboard.powerbireportserver.client import (
    DEFAULT_WEB_PORTAL_VIRTUAL_DIRECTORY,
    PowerBIReportServerApiClient,
)
from metadata.utils import fqn
from metadata.utils.helpers import clean_uri
from metadata.utils.logger import ingestion_logger

logger = ingestion_logger()


class PowerBIReportServerSource(DashboardServiceSource):
    """
    Power BI Report Server Source Class.
    """

    def __init__(
        self,
        config: WorkflowSource,
        metadata: OpenMetadata,
    ):
        super().__init__(config, metadata)
        self.client: PowerBIReportServerApiClient = self.connection_obj
        self.reports: List[Dict[str, Any]] = []

    @classmethod
    def create(
        cls,
        config_dict: dict,
        metadata: OpenMetadata,
        pipeline_name: Optional[str] = None,
    ):
        config: WorkflowSource = WorkflowSource.model_validate(config_dict)
        connection: PowerBIReportServerConnection = config.serviceConnection.root.config
        if not isinstance(connection, PowerBIReportServerConnection):
            raise InvalidSourceException(
                f"Expected PowerBIReportServerConnection, but got {connection}"
            )
        return cls(config, metadata)

    def prepare(self):
        self.reports = self.client.fetch_reports()

    def close(self):
        self.metadata.close()
        self.client.close()

    @staticmethod
    def _get_field(report: Dict[str, Any], key: str) -> Optional[Any]:
        # PBIRS payload can return either PascalCase or camelCase keys.
        if key in report:
            return report.get(key)
        camel_key = f"{key[0].lower()}{key[1:]}"
        return report.get(camel_key)

    def _get_display_name(self, report: Dict[str, Any]) -> str:
        return str(
            self._get_field(report, "Name")
            or self._get_field(report, "Path")
            or self._get_field(report, "Id")
            or "PowerBIReport"
        )

    def _get_entity_name(self, report: Dict[str, Any]) -> EntityName:
        entity_key = str(self._get_field(report, "Id") or "").strip()
        if not entity_key:
            hash_base = str(
                self._get_field(report, "Path") or self._get_display_name(report)
            )
            entity_key = hashlib.md5(hash_base.encode("utf-8")).hexdigest()[:12]

        sanitized_key = re.sub(r"[^A-Za-z0-9_.-]", "_", entity_key).strip("_")
        if not sanitized_key:
            sanitized_key = "powerbi_report"

        return EntityName(sanitized_key)

    def _build_report_url(self, report: Dict[str, Any]) -> str:
        host = clean_uri(str(self.service_connection.hostPort))
        portal_dir = (
            self.service_connection.webPortalVirtualDirectory
            or DEFAULT_WEB_PORTAL_VIRTUAL_DIRECTORY
        ).strip("/")

        portal_root = (
            host
            if host.lower().endswith(f"/{portal_dir.lower()}")
            else f"{host}/{portal_dir}"
        )

        report_path = str(self._get_field(report, "Path") or "").strip()
        if not report_path:
            return portal_root

        if not report_path.startswith("/"):
            report_path = f"/{report_path}"

        return f"{portal_root}?ItemPath={quote(report_path, safe='')}"

    @staticmethod
    def _extract_project_name(report: Dict[str, Any]) -> Optional[str]:
        report_path = str(
            report.get("Path") or report.get("path") or report.get("Name") or ""
        ).strip("/")
        if not report_path:
            return None
        parts = report_path.split("/")
        if len(parts) > 1:
            return parts[0]
        return "root"

    def get_dashboards_list(self) -> Optional[List[Dict[str, Any]]]:
        return self.reports

    def get_dashboard_name(self, dashboard: Dict[str, Any]) -> str:
        return self._get_display_name(dashboard)

    def get_dashboard_details(self, dashboard: Dict[str, Any]) -> Dict[str, Any]:
        return dashboard

    def get_project_name(self, dashboard_details: Dict[str, Any]) -> Optional[str]:
        return self._extract_project_name(dashboard_details)

    def yield_dashboard(
        self, dashboard_details: Dict[str, Any]
    ) -> Iterable[Either[CreateDashboardRequest]]:
        """Method to Get Dashboard Entity"""
        try:
            dashboard_request = CreateDashboardRequest(
                name=self._get_entity_name(dashboard_details),
                displayName=self._get_display_name(dashboard_details),
                description=(
                    Markdown(str(self._get_field(dashboard_details, "Description")))
                    if self._get_field(dashboard_details, "Description")
                    else None
                ),
                charts=[
                    FullyQualifiedEntityName(
                        fqn.build(
                            self.metadata,
                            entity_type=Chart,
                            service_name=self.context.get().dashboard_service,
                            chart_name=chart,
                        )
                    )
                    for chart in self.context.get().charts or []
                ],
                service=FullyQualifiedEntityName(self.context.get().dashboard_service),
                sourceUrl=SourceUrl(self._build_report_url(dashboard_details)),
            )
            yield Either(right=dashboard_request)
            self.register_record(dashboard_request=dashboard_request)

        except Exception as exc:
            yield Either(
                left=StackTraceError(
                    name="Dashboard",
                    error=f"Error to yield dashboard for {dashboard_details}: {exc}",
                    stackTrace=traceback.format_exc(),
                )
            )

    def yield_dashboard_chart(
        self, _dashboard_details: Dict[str, Any]
    ) -> Iterable[Either[CreateChartRequest]]:
        """
        PBIRS APIs expose reports directly. There is no chart-level granularity to ingest.
        """
        yield from []

    def yield_dashboard_lineage_details(
        self,
        _dashboard_details: Dict[str, Any],
        _db_service_prefix: Optional[str] = None,
    ) -> Iterable[Either[AddLineageRequest]]:
        """
        PBIRS report-level API does not provide dataset/table lineage metadata.
        """
        yield from []
