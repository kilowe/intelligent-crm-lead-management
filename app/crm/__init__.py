from app.config import Settings
from app.crm.base import CRMClient


def account_key(settings: Settings) -> str:
    return f"hubspot:{settings.hubspot_portal_id}" if settings.crm_backend == "hubspot" else "mock"


def build_client(settings: Settings) -> CRMClient:
    if settings.crm_backend == "hubspot":
        from app.crm.hubspot import HubSpotCRM

        return HubSpotCRM.from_settings(settings)

    from app.crm.mock import MockCRM
    from app.db import get_engine

    return MockCRM(get_engine(), fault_every=settings.mock_fault_every)
