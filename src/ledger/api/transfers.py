from fastapi import APIRouter, Response

from ledger.api.deps import CurrentClient, IdempotencyKey, Session, TransferPath
from ledger.api.observability import record_operation
from ledger.api.schemas import (
    COMMON_ERRORS,
    CONFLICT,
    NOT_FOUND,
    EntryResponse,
    TransferCreate,
    TransferDetailResponse,
    TransferResponse,
)
from ledger.services.accounts import ensure_owned
from ledger.services.queries import get_transfer_view
from ledger.services.reversals import reverse_transfer
from ledger.services.transfers import TransferResult, transfer

router = APIRouter(prefix="/v1/transfers", tags=["transfers"], responses=COMMON_ERRORS)


def to_response(result: TransferResult, response: Response, operation: str) -> TransferResponse:
    record_operation(operation, transfer_id=result.transfer_id, replayed=result.replayed)
    if result.replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return TransferResponse(
        transfer_id=result.transfer_id,
        from_balance=result.from_balance,
        to_balance=result.to_balance,
        replayed=result.replayed,
    )


@router.post(
    "",
    status_code=201,
    response_model=TransferResponse,
    summary="Transfer money between two of your accounts",
    responses={**NOT_FOUND, **CONFLICT},
)
async def create_transfer(
    body: TransferCreate,
    client_id: CurrentClient,
    session: Session,
    response: Response,
    idempotency_key: IdempotencyKey,
) -> TransferResponse:
    await ensure_owned(session, client_id, [body.from_account_id, body.to_account_id])
    result = await transfer(
        session,
        client_id=client_id,
        idempotency_key=idempotency_key,
        from_account_id=body.from_account_id,
        to_account_id=body.to_account_id,
        amount=body.amount,
    )
    return to_response(result, response, "transfer")


@router.get(
    "/{transfer_id}",
    response_model=TransferDetailResponse,
    summary="Read a transfer with its entries",
    responses=NOT_FOUND,
)
async def read_transfer(
    transfer_id: TransferPath, client_id: CurrentClient, session: Session
) -> TransferDetailResponse:
    view = await get_transfer_view(session, client_id, transfer_id)
    return TransferDetailResponse(
        id=view.id,
        kind=view.kind,
        reverses_transfer_id=view.reverses_transfer_id,
        created_at=view.created_at,
        entries=[
            EntryResponse(
                account_id=e.account_id,
                amount=e.amount,
                currency=e.currency,
                balance_after=e.balance_after,
            )
            for e in view.entries
        ],
    )


@router.post(
    "/{transfer_id}/reversal",
    status_code=201,
    response_model=TransferResponse,
    summary="Reverse a transfer with mirrored entries",
    responses={**NOT_FOUND, **CONFLICT},
)
async def reverse(
    transfer_id: TransferPath,
    client_id: CurrentClient,
    session: Session,
    response: Response,
    idempotency_key: IdempotencyKey,
) -> TransferResponse:
    result = await reverse_transfer(
        session, client_id=client_id, idempotency_key=idempotency_key, transfer_id=transfer_id
    )
    return to_response(result, response, "reversal")
