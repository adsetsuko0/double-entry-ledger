from fastapi import APIRouter, Response

from ledger.api.deps import CurrentClient, HoldPath, IdempotencyKey, Session
from ledger.api.observability import record_operation
from ledger.api.schemas import (
    COMMON_ERRORS,
    CONFLICT,
    NOT_FOUND,
    HoldCreate,
    HoldDetailResponse,
    HoldResponse,
)
from ledger.services.accounts import ensure_owned
from ledger.services.holds import HoldResult, capture_hold, create_hold, void_hold
from ledger.services.queries import get_hold_view

router = APIRouter(prefix="/v1/holds", tags=["holds"], responses=COMMON_ERRORS)

NOT_FOUND_OR_CONFLICT = {**NOT_FOUND, **CONFLICT}


def to_response(result: HoldResult, response: Response, operation: str) -> HoldResponse:
    record_operation(
        operation,
        transfer_id=result.transfer_id,
        replayed=result.replayed,
        hold_id=result.hold_id,
    )
    if result.replayed:
        response.headers["Idempotent-Replayed"] = "true"
    return HoldResponse(
        hold_id=result.hold_id,
        transfer_id=result.transfer_id,
        status=result.status,
        replayed=result.replayed,
    )


@router.post(
    "",
    status_code=201,
    response_model=HoldResponse,
    summary="Reserve money on one of your accounts",
    responses=NOT_FOUND_OR_CONFLICT,
)
async def hold(
    body: HoldCreate,
    client_id: CurrentClient,
    session: Session,
    response: Response,
    idempotency_key: IdempotencyKey,
) -> HoldResponse:
    accounts = [body.source_account_id, body.destination_account_id]
    await ensure_owned(session, client_id, accounts)
    result = await create_hold(
        session,
        client_id=client_id,
        idempotency_key=idempotency_key,
        source_account_id=body.source_account_id,
        destination_account_id=body.destination_account_id,
        amount=body.amount,
    )
    return to_response(result, response, "hold")


@router.post(
    "/{hold_id}/capture",
    response_model=HoldResponse,
    summary="Move the held money to the destination account",
    responses=NOT_FOUND_OR_CONFLICT,
)
async def capture(
    hold_id: HoldPath,
    client_id: CurrentClient,
    session: Session,
    response: Response,
    idempotency_key: IdempotencyKey,
) -> HoldResponse:
    result = await capture_hold(
        session, client_id=client_id, idempotency_key=idempotency_key, hold_id=hold_id
    )
    return to_response(result, response, "capture")


@router.post(
    "/{hold_id}/void",
    response_model=HoldResponse,
    summary="Release the held money",
    responses=NOT_FOUND_OR_CONFLICT,
)
async def void(
    hold_id: HoldPath,
    client_id: CurrentClient,
    session: Session,
    response: Response,
    idempotency_key: IdempotencyKey,
) -> HoldResponse:
    result = await void_hold(
        session, client_id=client_id, idempotency_key=idempotency_key, hold_id=hold_id
    )
    return to_response(result, response, "void")


@router.get(
    "/{hold_id}",
    response_model=HoldDetailResponse,
    summary="Read a hold",
    responses=NOT_FOUND,
)
async def read_hold(
    hold_id: HoldPath, client_id: CurrentClient, session: Session
) -> HoldDetailResponse:
    view = await get_hold_view(session, client_id, hold_id)
    return HoldDetailResponse(
        id=view.id,
        source_account_id=view.source_account_id,
        destination_account_id=view.destination_account_id,
        currency=view.currency,
        amount=view.amount,
        status=view.status,
        hold_transfer_id=view.hold_transfer_id,
        settle_transfer_id=view.settle_transfer_id,
        created_at=view.created_at,
        settled_at=view.settled_at,
    )
