import io
from typing import Any, BinaryIO

from core.config import AVATAR_IMAGE_SIZE
from core.serialization import utc_iso_string as _to_iso
from core.time import utc_now
from database import User, UserProfile
from fastapi import HTTPException
from image_uploads import verified_image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

VALID_DM_PRIVACY_VALUES = {"all", "none"}


DEFAULT_DM_PRIVACY = "all"


def _normalize_display_name(display_name: str | None, username: str) -> str:
    clean_name = (display_name or "").strip()
    return clean_name or username


def _normalize_privacy_dm(privacy_dm: str | None) -> str:
    value = (privacy_dm or DEFAULT_DM_PRIVACY).strip().lower()
    if value not in VALID_DM_PRIVACY_VALUES:
        raise HTTPException(status_code=400, detail="Invalid privacy_dm value. Allowed: all, none")
    return value


def profile_to_dict(user: User, profile: UserProfile | None) -> dict[str, Any]:
    display_name = _normalize_display_name(profile.display_name if profile else None, user.username)
    return {
        "user_id": user.id,
        "username": user.username,
        "display_name": display_name,
        "bio": (profile.bio if profile else "") or "",
        "avatar_url": profile.avatar_url if profile else None,
        "accent_color": profile.accent_color if profile else None,
        "privacy_dm": _normalize_privacy_dm(profile.privacy_dm if profile else DEFAULT_DM_PRIVACY),
        "created_at": _to_iso(profile.created_at if profile else user.created_at),
        "updated_at": _to_iso(profile.updated_at if profile else user.created_at),
    }


def public_profile_to_dict(user: User, profile: UserProfile | None) -> dict[str, Any]:
    privacy_dm = _normalize_privacy_dm(profile.privacy_dm if profile else DEFAULT_DM_PRIVACY)
    return {
        "id": user.id,
        "username": user.username,
        "display_name": _normalize_display_name(profile.display_name if profile else None, user.username),
        "bio": (profile.bio if profile else "") or "",
        "avatar_url": profile.avatar_url if profile else None,
        "accent_color": profile.accent_color if profile else None,
        "can_receive_dm": privacy_dm != "none",
    }


def _prepare_avatar_image(file: BinaryIO) -> bytes:
    from PIL import Image, ImageOps

    with verified_image(file) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        avatar = ImageOps.fit(image, AVATAR_IMAGE_SIZE, method=Image.Resampling.LANCZOS)
    avatar.info.clear()
    with io.BytesIO() as buffer:
        avatar.save(buffer, format="JPEG", quality=90, optimize=True)
        return buffer.getvalue()


async def get_or_create_profile(session: AsyncSession, user: User, commit_on_create: bool = True) -> UserProfile:
    result = await session.execute(select(UserProfile).where(UserProfile.user_id == user.id))
    profile = result.scalar_one_or_none()
    if profile:
        return profile

    profile = UserProfile(
        user_id=user.id,
        display_name=user.username,
        bio="",
        avatar_url=None,
        accent_color=None,
        privacy_dm=DEFAULT_DM_PRIVACY,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    session.add(profile)

    if commit_on_create:
        await session.commit()
        await session.refresh(profile)
    else:
        await session.flush()

    return profile
