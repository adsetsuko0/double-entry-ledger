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


class AccountResponse(BaseModel):
    id: int
    currency: str
    balance: int
    held: int
    available: int = Field(description="balance minus held")
    created_at: datetime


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


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


Responses = dict[int | str, dict[str, Any]]

AUTH_ERRORS: Responses = {
    401: {"model": ErrorResponse, "description": "Missing or invalid API key"}
}
NOT_FOUND: Responses = {
    **AUTH_ERRORS,
    404: {
        "model": ErrorResponse,
        "description": "Not found (also returned for resources of other clients)",
    },
}
