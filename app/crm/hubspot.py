"""HubSpot adapter for the date-versioned CRM API.

Endpoints and limits follow https://developers.hubspot.com/docs (read on 2026-12-31,
version 2026-09). Writes are refused unless the token belongs to the expected account
and HubSpot reports that account as a developer test account or a sandbox.
"""

import time
from collections.abc import Callable

import httpx

from app.config import Settings
from app.crm.base import CompanyData, ContactData, CRMError, DealData, ErrorCategory

BASE_URL = "https://api.hubapi.com"
API_VERSION = "2026-09"
TEST_ACCOUNT_TYPES = {"DEVELOPER_TEST", "SANDBOX"}
LOCAL_STAGES = {"new", "demo_scheduled", "proposal", "won", "lost"}

# Custom properties created with hasUniqueValue=true by scripts/hubspot_setup.py.
COMPANY_KEY = "ilm_company_key"
DEAL_KEY = "ilm_lead_key"

TIMEOUT_SECONDS = 10.0
# The search endpoints allow five requests per second per account.
SEARCH_INTERVAL_SECONDS = 0.25
# 429 responses are not documented to carry Retry-After, so these are the fallbacks.
ROLLING_LIMIT_WAIT = 10.0
DAILY_LIMIT_WAIT = 3600.0


class HubSpotCRM:
    def __init__(
        self,
        token: str,
        portal_id: str,
        pipeline_id: str = "",
        stage_map: dict[str, str] | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not token or not portal_id:
            raise CRMError(ErrorCategory.CONFIG, detail="HUBSPOT_TOKEN and HUBSPOT_PORTAL_ID are required")
        self.account = f"hubspot:{portal_id}"
        self._portal_id = portal_id
        self._pipeline_id = pipeline_id
        self._stage_map = stage_map or {}
        self._sleep = sleep
        self._last_search = 0.0
        self._verified = False
        self._http = httpx.Client(
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT_SECONDS,
            transport=transport,
        )

    @classmethod
    def from_settings(cls, settings: Settings, **kwargs) -> "HubSpotCRM":
        return cls(
            settings.hubspot_token.get_secret_value(),
            settings.hubspot_portal_id,
            settings.hubspot_pipeline_id,
            settings.stage_map,
            **kwargs,
        )

    # Checks before the first write

    def account_details(self) -> dict:
        return self._request("GET", f"/account-info/{API_VERSION}/details")

    def pipelines(self) -> list[dict]:
        return self._request("GET", f"/crm/pipelines/{API_VERSION}/deals")["results"]

    def verify_account(self) -> None:
        details = self.account_details()
        if str(details.get("portalId")) != self._portal_id:
            raise CRMError(ErrorCategory.CONFIG, detail="the token belongs to another account")
        if details.get("accountType") not in TEST_ACCOUNT_TYPES:
            raise CRMError(ErrorCategory.CONFIG, detail="not a developer test account or sandbox")

    def verify(self) -> None:
        self.verify_account()
        pipeline = next((p for p in self.pipelines() if p["id"] == self._pipeline_id), None)
        if pipeline is None:
            raise CRMError(ErrorCategory.CONFIG, detail="HUBSPOT_PIPELINE_ID does not exist in this account")
        known = {stage["id"] for stage in pipeline["stages"]}
        if missing := LOCAL_STAGES - self._stage_map.keys():
            raise CRMError(ErrorCategory.CONFIG, detail=f"unmapped stages: {sorted(missing)}")
        if unknown := {s for s in LOCAL_STAGES if self._stage_map[s] not in known}:
            raise CRMError(ErrorCategory.CONFIG, detail=f"stage IDs not in the pipeline: {sorted(unknown)}")
        self._verified = True

    def create_unique_properties(self) -> dict[str, str]:
        """Creates the two key properties, or confirms that they exist and are unique."""
        self.verify_account()
        outcome = {}
        for object_type, name, label, neighbour in (
            ("companies", COMPANY_KEY, "Lead app company key", "domain"),
            ("deals", DEAL_KEY, "Lead app lead key", "dealname"),
        ):
            path = f"/crm/properties/{API_VERSION}/{object_type}"
            existing = self._request("GET", f"{path}/{name}", none_on_404=True)
            if existing is None:
                # Group names are not guessed: ours goes where a standard property already is.
                group = self._request("GET", f"{path}/{neighbour}")["groupName"]
                body = {
                    "groupName": group,
                    "name": name,
                    "label": label,
                    "hasUniqueValue": True,
                    "type": "string",
                    "fieldType": "text",
                }
                self._request("POST", path, json=body)
                outcome[name] = "created"
            elif existing.get("hasUniqueValue"):
                outcome[name] = "already there"
            else:
                raise CRMError(ErrorCategory.CONFIG, detail=f"{name} exists but is not unique")
        return outcome

    # CRMClient

    def find_or_create_company(self, data: CompanyData) -> str:
        """Our own key first, then the domain, then create.

        The key lookup reads the record itself. The domain search only catches companies that
        somebody else created, and its index can lag, so it must not be the only check.
        """
        if found := self._by_key("companies", COMPANY_KEY, data.domain):
            return found["id"]
        if found_id := self._search_company(data.domain):
            return found_id
        properties = {
            "domain": data.domain,
            "name": data.name,
            "country": data.country,
            COMPANY_KEY: data.domain,
        }
        return self._create("companies", COMPANY_KEY, data.domain, properties)

    def upsert_contact(self, data: ContactData) -> str:
        properties = {
            "email": data.email,
            "firstname": data.first_name,
            "lastname": data.last_name,
            "country": data.country,
        }
        entry = {"idProperty": "email", "id": data.email, "properties": _filled(properties)}
        body = self._write("POST", f"/crm/objects/{API_VERSION}/contacts/batch/upsert", {"inputs": [entry]})
        results = body.get("results") or []
        if len(results) != 1:  # 207: the single input was refused
            raise CRMError(ErrorCategory.INVALID, http_status=207)
        return results[0]["id"]

    def find_or_create_deal(self, data: DealData) -> str:
        if found := self._by_key("deals", DEAL_KEY, data.lead_id):
            return found["id"]
        properties = {
            "dealname": data.name,
            "pipeline": self._pipeline_id,
            "dealstage": self._stage_id(data.stage),
            "description": data.description,
            DEAL_KEY: data.lead_id,
        }
        return self._create("deals", DEAL_KEY, data.lead_id, properties)

    def update_deal_stage(self, deal_id: str, stage: str) -> None:
        properties = {"pipeline": self._pipeline_id, "dealstage": self._stage_id(stage)}
        self._write("PATCH", f"/crm/objects/{API_VERSION}/deals/{deal_id}", {"properties": properties})

    def associate(self, from_type: str, from_id: str, to_type: str, to_id: str) -> None:
        path = f"/crm/objects/{API_VERSION}/{from_type}/{from_id}/associations/default/{to_type}/{to_id}"
        self._write("PUT", path)

    def associated_ids(self, from_type: str, from_id: str, to_type: str) -> list[str]:
        path = f"/crm/objects/{API_VERSION}/{from_type}/{from_id}/associations/{to_type}"
        return [str(item["toObjectId"]) for item in self._request("GET", path)["results"]]

    # Helpers

    def _stage_id(self, stage: str) -> str:
        if stage not in self._stage_map:
            raise CRMError(ErrorCategory.CONFIG, detail=f"unmapped stage: {stage}")
        return self._stage_map[stage]

    def _by_key(self, object_type: str, key: str, value: str) -> dict | None:
        path = f"/crm/objects/{API_VERSION}/{object_type}/{value}"
        return self._request("GET", path, params={"idProperty": key}, none_on_404=True)

    def _search_company(self, domain: str) -> str | None:
        wait = self._last_search + SEARCH_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            self._sleep(wait)
        self._last_search = time.monotonic()
        body = {
            "filterGroups": [{"filters": [{"propertyName": "domain", "operator": "EQ", "value": domain}]}],
            "sorts": [{"propertyName": "createdate", "direction": "ASCENDING"}],
            "properties": ["domain"],
            "limit": 1,
        }
        results = self._request("POST", f"/crm/objects/{API_VERSION}/companies/search", json=body)["results"]
        return results[0]["id"] if results else None

    def _create(self, object_type: str, key: str, value: str, properties: dict) -> str:
        try:
            body = {"properties": _filled(properties)}
            return self._write("POST", f"/crm/objects/{API_VERSION}/{object_type}", body)["id"]
        except CRMError as exc:
            # Somebody else may have created the record since the lookup: the unique key
            # makes HubSpot refuse ours. Any other refusal is raised unchanged.
            if exc.category is ErrorCategory.INVALID and (found := self._by_key(object_type, key, value)):
                return found["id"]
            raise

    def _write(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self._verified:
            self.verify()
        return self._request(method, path, json=body)

    def _request(self, method: str, path: str, *, none_on_404: bool = False, **kwargs) -> dict | None:
        try:
            response = self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            # Includes timeouts: the write may or may not have happened. The next attempt
            # starts with a lookup by unique key, so repeating it is safe.
            raise CRMError(ErrorCategory.TEMPORARY, detail=type(exc).__name__) from None
        if response.status_code == 404 and none_on_404:
            return None
        if response.is_success:
            return response.json() if response.content else {}
        raise _error_from(response)


def _filled(properties: dict) -> dict:
    return {name: value for name, value in properties.items() if value is not None}


def _error_from(response: httpx.Response) -> CRMError:
    status = response.status_code
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    retry_after = None
    try:
        retry_after = max(0.0, float(response.headers["Retry-After"]))
    except (KeyError, ValueError):
        pass

    if status in (401, 403):
        category = ErrorCategory.AUTH
    elif status == 429:
        category = ErrorCategory.RATE_LIMIT
        if retry_after is None:
            retry_after = DAILY_LIMIT_WAIT if body.get("policyName") == "DAILY" else ROLLING_LIMIT_WAIT
    # 423: locked for two seconds. 477: account being migrated, comes with Retry-After.
    elif status in (408, 423, 477) or status >= 500:
        category = ErrorCategory.TEMPORARY
    else:
        category = ErrorCategory.INVALID
    correlation_id = body.get("correlationId")
    return CRMError(
        category,
        http_status=status,
        retry_after=retry_after,
        correlation_id=correlation_id[:64] if isinstance(correlation_id, str) else None,
    )
