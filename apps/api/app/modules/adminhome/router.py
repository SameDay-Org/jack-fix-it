from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_app_settings
from app.db import get_session
from app.errors import ErrorResponse
from app.middleware import NoStoreRoute
from app.modules.adminhome.schemas import AdminHomeOut
from app.modules.adminhome.service import AdminHomeService, HomeConfig, utc_now
from app.modules.auth.permissions import PanelUser

# The panel's home board, for agents and admins (#777). No HTTP cache keeps an answer, errors
# included: the page polls it.
staff_router = APIRouter(prefix="/admin/home", tags=["admin-home"], route_class=NoStoreRoute)


def _error(description: str) -> dict[str, Any]:
    return {"model": ErrorResponse, "description": description}


def get_home_clock() -> Callable[[], datetime]:
    """FastAPI dependency: the server's clock for the board's ages and "today" (a fixed one in
    tests)."""
    return utc_now


def get_admin_home_service(
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    clock: Annotated[Callable[[], datetime], Depends(get_home_clock)],
) -> AdminHomeService:
    return AdminHomeService(session, HomeConfig.from_settings(settings), clock)


@staff_router.get(
    "",
    response_model=AdminHomeOut,
    summary="What needs the team now (staff)",
    responses={
        status.HTTP_401_UNAUTHORIZED: _error("invalid_token: missing, invalid or expired token."),
        status.HTTP_403_FORBIDDEN: _error("forbidden: only agents and admins."),
    },
)
async def staff_home(
    user: PanelUser,
    service: Annotated[AdminHomeService, Depends(get_admin_home_service)],
) -> AdminHomeOut:
    """The panel's home board in one read: per work area the reader may open, how many rows
    wait, since when and the few to show, plus the reader's own numbers. A row is named by
    safe facts (`label`), never by a contact or by text someone typed. A card that cannot
    be read answers `available` false and the rest still answer. Read-only."""
    return await service.read(user)
