from fastapi import APIRouter

from ledger.api.deps import AccountPath, CurrentClient, Session
from ledger.api.schemas import NOT_FOUND, AccountCreate, AccountResponse
from ledger.services.accounts import AccountView, create_account, get_account_view

router = APIRouter(prefix="/v1/accounts", tags=["accounts"])


def to_response(view: AccountView) -> AccountResponse:
    return AccountResponse(
        id=view.id,
        currency=view.currency,
        balance=view.balance,
        held=view.held,
        available=view.available,
        created_at=view.created_at,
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
