"""What the sync needs from a CRM. Nothing outside app/crm knows which one is in use."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class ErrorCategory(StrEnum):
    TEMPORARY = "temporary"  # outage, timeout, lost response: retry
    RATE_LIMIT = "rate_limit"  # retry after the requested delay, pause the worker
    AUTH = "auth"  # 401/403: a person has to fix the token or its scopes
    CONFIG = "config"  # wrong account, unknown pipeline or stage
    INVALID = "invalid"  # the CRM refused this payload: retrying cannot help


RETRYABLE = {ErrorCategory.TEMPORARY, ErrorCategory.RATE_LIMIT}
BLOCKING = {ErrorCategory.AUTH, ErrorCategory.CONFIG}


class CRMError(Exception):
    """Carries codes only. CRM error messages may quote submitted values."""

    def __init__(
        self,
        category: ErrorCategory,
        *,
        http_status: int | None = None,
        retry_after: float | None = None,
        correlation_id: str | None = None,
        detail: str = "",
    ):
        super().__init__(f"{category} status={http_status} {detail}".strip())
        self.category = category
        self.http_status = http_status
        self.retry_after = retry_after
        self.correlation_id = correlation_id


@dataclass(frozen=True)
class CompanyData:
    domain: str
    name: str | None
    country: str | None


@dataclass(frozen=True)
class ContactData:
    email: str
    first_name: str | None
    last_name: str
    country: str | None


@dataclass(frozen=True)
class DealData:
    lead_id: str
    name: str
    stage: str
    description: str


class CRMClient(Protocol):
    account: str

    def verify(self) -> None:
        """Raise CRMError if the account, pipeline or stages are not the expected ones."""

    def find_or_create_company(self, data: CompanyData) -> str: ...

    def upsert_contact(self, data: ContactData) -> str: ...

    def find_or_create_deal(self, data: DealData) -> str:
        """An existing deal is returned untouched, so a stage set by a person survives."""

    def update_deal_stage(self, deal_id: str, stage: str) -> None: ...

    def associate(self, from_type: str, from_id: str, to_type: str, to_id: str) -> None:
        """Idempotent."""
