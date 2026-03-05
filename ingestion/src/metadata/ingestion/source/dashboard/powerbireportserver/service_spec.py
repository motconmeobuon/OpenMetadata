from metadata.ingestion.source.dashboard.powerbireportserver.metadata import (
    PowerBIReportServerSource,
)
from metadata.utils.service_spec import BaseSpec

ServiceSpec = BaseSpec(metadata_source_class=PowerBIReportServerSource)
