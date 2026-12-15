from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import AwareDatetime

from ledger.api.deps import AccountPath, CurrentClient, PageCursor, PageLimit, Session
from ledger.api.schemas import (
    COMMON_ERRORS,
    NOT_FOUND,
    AccountCreate,
    AccountListResponse,
    AccountResponse,
    StatementEntryResponse,
    StatementResponse,
)
from ledger.services.accounts import AccountView, create_account, get_account_view, list_accounts
from ledger.services.statements import StatementKind, get_statement

router = APIRouter(prefix="/v1/accounts", tags=["accounts"], responses=COMMON_ERRORS)


def to_response(view: AccountView) -> AccountResponse:
    return AccountResponse(
        id=view.id,
        currency=view.currency,
        balance=view.balance,
        held=view.held,
        available=view.available,
        created_at=view.created_at,
    )


@router.get("", response_model=AccountListResponse, summary="List your accounts")
async def list_my_accounts(
    client_id: CurrentClient,
    session: Session,
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> AccountListResponse:
    page = await list_accounts(session, client_id, limit=limit, cursor=cursor)
    return AccountListResponse(
        items=[to_response(view) for view in page.items], next_cursor=page.next_cursor
    )


@router.post("", status_code=201, response_model=AccountResponse, summary="Open an account")
async def open_account(
    body: AccountCreate, client_id: CurrentClient, session: Session
) -> AccountResponse:
    account = await create_account(session, client_id=client_id, currency=body.currency)
    return to_response(await get_account_view(session, client_id, account.id))


@router.get(
    "/{account_id}",
    response_model=AccountResponse,
    summary="Read an account and its balance",
    responses=NOT_FOUND,
)
async def read_account(
    account_id: AccountPath, client_id: CurrentClient, session: Session
) -> AccountResponse:
    return to_response(await get_account_view(session, client_id, account_id))


@router.get(
    "/{account_id}/entries",
    response_model=StatementResponse,
    summary="Account statement, newest first",
    responses=NOT_FOUND,
)
async def read_statement(
    account_id: AccountPath,
    client_id: CurrentClient,
    session: Session,
    limit: PageLimit = 50,
    cursor: PageCursor = None,
    kind: Annotated[
        StatementKind | None, Query(description="Only entries of transfers of this kind")
    ] = None,
    created_from: Annotated[
        AwareDatetime | None,
        Query(description="Inclusive lower bound with a timezone, e.g. 2026-01-01T00:00:00Z"),
    ] = None,
    created_to: Annotated[
        AwareDatetime | None, Query(description="Exclusive upper bound with a timezone")
    ] = None,
) -> StatementResponse:
    page = await get_statement(
        session,
        client_id,
        account_id,
        limit=limit,
        cursor=cursor,
        kind=kind,
        created_from=created_from,
        created_to=created_to,
    )
    return StatementResponse(
        items=[
            StatementEntryResponse(
                id=entry.id,
                transfer_id=entry.transfer_id,
                kind=entry.kind,
                amount=entry.amount,
                currency=entry.currency,
                balance_after=entry.balance_after,
                created_at=entry.created_at,
            )
            for entry in page.items
        ],
        next_cursor=page.next_cursor,
    )
