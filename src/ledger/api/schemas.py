from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt

MAX_ROW_ID = 9_223_372_036_854_775_807  # BIGINT; larger ids would be a database error
MAX_AMOUNT = 10**15

RowId = Annotated[StrictInt, Field(gt=0, le=MAX_ROW_ID)]
PositiveAmount = Annotated[StrictInt, Field(gt=0, le=MAX_AMOUNT)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$", description="ISO 4217 code, e.g. USD")]


class StrictModel(BaseModel):
    """Request bodies reject unknown fields, so clients cannot smuggle in extra settings."""

    model_config = ConfigDict(extra="forbid")


class AccountCreate(StrictModel):
    currency: Currency


class TransferCreate(StrictModel):
    from_account_id: RowId
    to_account_id: RowId
    amount: PositiveAmount = Field(description="Integer in minor units (cents)")


class HoldCreate(StrictModel):
    source_account_id: RowId
    destination_account_id: RowId
    amount: PositiveAmount = Field(description="Integer in minor units (cents)")


class AccountResponse(BaseModel):
    id: int
    currency: str
    balance: int
    held: int
    available: int = Field(description="balance minus held")
    created_at: datetime


class AccountListResponse(BaseModel):
    items: list[AccountResponse]
    next_cursor: str | None = Field(
        description="Pass it as `cursor` to get the next page; null on the last page"
    )


class TransferResponse(BaseModel):
    transfer_id: int
    from_balance: int = Field(
        description="Balance after the operation of the debited account "
        "(for a reversal: the account the reversal debits)"
    )
    to_balance: int = Field(description="Balance after the operation of the credited account")
    replayed: bool = Field(description="True when this is the stored result of an earlier request")


class EntryResponse(BaseModel):
    account_id: int
    amount: int
    currency: str
    balance_after: int


class TransferDetailResponse(BaseModel):
    id: int
    kind: str
    reverses_transfer_id: int | None
    created_at: datetime
    entries: list[EntryResponse]


class StatementEntryResponse(BaseModel):
    id: int = Field(description="Entry id; pages are ordered by it, newest first")
    transfer_id: int
    kind: str = Field(description="Kind of the transfer: transfer, reversal or capture")
    amount: int = Field(description="Negative for a debit, positive for a credit")
    currency: str
    balance_after: int
    created_at: datetime


class StatementResponse(BaseModel):
    items: list[StatementEntryResponse]
    next_cursor: str | None = Field(
        description="Pass it as `cursor` to get the next page; null on the last page"
    )


class HoldResponse(BaseModel):
    hold_id: int
    transfer_id: int = Field(description="The transfer row of this operation (hold, capture, void)")
    status: str = Field(description="active, captured or voided")
    replayed: bool = Field(description="True when this is the stored result of an earlier request")


class HoldDetailResponse(BaseModel):
    id: int
    source_account_id: int
    destination_account_id: int
    currency: str
    amount: int
    status: str
    hold_transfer_id: int
    settle_transfer_id: int | None
    created_at: datetime
    settled_at: datetime | None


class FieldError(BaseModel):
    field: str
    message: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    fields: list[FieldError] | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


Responses = dict[int | str, dict[str, Any]]

# Documented on every router: any /v1 operation can answer 401 or 422.
COMMON_ERRORS: Responses = {
    401: {"model": ErrorResponse, "description": "Missing or invalid API key"},
    422: {"model": ErrorResponse, "description": "Invalid request or a business rule violated"},
    429: {
        "model": ErrorResponse,
        "description": "Rate limit exceeded; wait for the number of seconds in Retry-After",
    },
}
NOT_FOUND: Responses = {
    404: {
        "model": ErrorResponse,
        "description": "Not found (also returned for resources of other clients)",
    },
}
CONFLICT: Responses = {
    409: {
        "model": ErrorResponse,
        "description": "The idempotency key was used for a different request, "
        "or the state does not allow the operation",
    },
}
