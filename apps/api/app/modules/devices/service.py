"""Devices: the only way other modules reach push tokens (ADR 0003).

A user registers and removes only their own tokens; removing answers the same whether or not
the token existed. A device with no session left removes its own token by presenting it (#345):
the exact token is the proof, and nothing but that one row can go. Logs carry user and device
ids and counts: never a token.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, Select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.devices.models import DevicePlatform
from app.modules.devices.repository import DeviceRepository
from app.modules.devices.schemas import DeviceRegistration
from app.modules.users.types import UserAccount

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PushTarget:
    device_id: uuid.UUID
    expo_push_token: str


class DeviceService:
    def __init__(self, session: AsyncSession, max_devices_per_user: int) -> None:
        self._session = session
        self._devices = DeviceRepository(session)
        self._max_devices = max_devices_per_user

    async def register(self, user: UserAccount, data: DeviceRegistration) -> None:
        """Upserts by token (a phone that changed hands moves to the caller), then keeps only
        the caller's most recently seen devices, and commits.

        Locks, always in this order: the token, then every owner the transaction changes (the
        caller and the token's previous owner) sorted by id. The token lock keeps that owner
        from changing before its lock is taken. Owner locks make two registrations of one
        user take turns, so each prunes after seeing the other's device and the cap holds; the
        sorted order makes two crossing transfers (A takes B's token while B takes A's) queue
        instead of deadlocking. unregister, unregister_by_token and forget delete one row each
        and take no other lock while waiting on it, so they cannot close a cycle with this order.
        A sessionless unregister racing a registration of the same token at most waits on
        that row, in either order, and the one that commits last decides: the delete after
        the upsert removes the device, the upsert after the delete creates it again."""
        await self._devices.lock_token(data.expo_push_token)
        owners = {user.id}
        if (previous_owner := await self._devices.owner_of(data.expo_push_token)) is not None:
            owners.add(previous_owner)
        for owner_id in sorted(owners):
            await self._devices.lock_owner(owner_id)
        device_id = await self._devices.upsert(
            user.id, data.expo_push_token, data.platform, datetime.now(UTC)
        )
        dropped = await self._devices.keep_most_recent(user.id, self._max_devices)
        await self._session.commit()
        logger.info(
            "device_registered",
            extra={"user_id": str(user.id), "device_id": str(device_id), "dropped": dropped},
        )

    async def unregister(self, user: UserAccount, token: str) -> None:
        """Removes the token only if it is the caller's; says nothing either way."""
        removed = await self._devices.delete_own(user.id, token)
        await self._session.commit()
        logger.info("device_unregistered", extra={"user_id": str(user.id), "removed": removed})

    async def unregister_by_token(self, token: str) -> None:
        """Removes the token's device for a caller with no session (#345): holding the exact
        token is the proof, so it removes that one row and never reads who owned it.

        One DELETE and one commit whether or not the token was registered, so neither the
        answer nor the work done tells a caller if a token exists. No advisory lock: see the
        lock order in `register`. The log says only whether a row went."""
        removed = await self._devices.delete_by_token(token)
        await self._session.commit()
        logger.info("device_unregistered_without_session", extra={"removed": removed})

    async def targets_for(self, user_id: uuid.UUID) -> list[PushTarget]:
        return [
            PushTarget(device_id=device.id, expo_push_token=device.expo_push_token)
            for device in await self._devices.list_for_user(user_id)
        ]

    async def iphones_of(self, user_id: uuid.UUID) -> list[PushTarget]:
        """The user's iPhones: their Live Activities get the job's live updates (#596)."""
        return await self._targets_on(user_id, DevicePlatform.IOS)

    @staticmethod
    def iphone_ids_of(user_id: uuid.UUID | ColumnElement[uuid.UUID]) -> Select[uuid.UUID]:
        """The ids of the user's iPhones, as a statement for another module's query: a Live
        Activity's token goes once its iPhone is no longer the job's customer's (#597), decided
        by the statement that deletes it."""
        return DeviceRepository.ids_on(user_id, DevicePlatform.IOS)

    async def androids_of(self, user_id: uuid.UUID) -> list[PushTarget]:
        """The user's Android devices: an Android live update (#596) goes to these."""
        return await self._targets_on(user_id, DevicePlatform.ANDROID)

    async def _targets_on(self, user_id: uuid.UUID, platform: DevicePlatform) -> list[PushTarget]:
        return [
            PushTarget(device_id=device.id, expo_push_token=device.expo_push_token)
            for device in await self._devices.list_for_user_on(user_id, platform)
        ]

    async def own_device_id(self, user_id: uuid.UUID, token: str) -> uuid.UUID | None:
        """The id of `user_id`'s own device with this push token, for what hangs off a device
        (a Live Activity's token, #596); None when no device of theirs has it."""
        return await self._devices.own_id(user_id, token)

    async def forget(self, device_id: uuid.UUID) -> None:
        """Deletes a device Expo reports as no longer registered, and commits. Idempotent."""
        if await self._devices.delete_by_id(device_id):
            logger.info("device_forgotten", extra={"device_id": str(device_id)})
        await self._session.commit()
