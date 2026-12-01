import asyncio
import logging
import uuid
from contextlib import suppress
from datetime import datetime
from typing import Any

from auth.profiles import (
    DEFAULT_DM_PRIVACY,
    _normalize_display_name,
    _normalize_privacy_dm,
)
from chat.connections import manager
from chat.schemas import (
    MAX_CHAT_MESSAGE_LENGTH,
    ChatMessagePayload,
    ConversationCreatePayload,
    DirectMessageCreatePayload,
)
from core.database import ensure_db_connection
from core.limiter import limiter
from core.security import (
    SESSION_COOKIE,
    _is_trusted_site_origin,
    get_current_user_model,
    session_user_query,
    web_session_claims,
)
from core.serialization import utc_iso_string as _to_iso
from core.time import as_utc, utc_now
from database import (
    ChatMessage,
    Conversation,
    ConversationRead,
    DirectMessage,
    User,
    UserProfile,
    async_session_factory,
    get_session,
)
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from jwt import InvalidTokenError as JWTError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


logger = logging.getLogger(__name__)
SESSION_RECHECK_SECONDS = 15


MAX_DM_MESSAGE_LENGTH = 1000


def chat_message_to_dict(message: ChatMessage, avatar_url: str | None = None) -> dict[str, Any]:
    return {
        "id": message.id,
        "user_id": message.user_id,
        "username": message.username,
        "avatar_url": avatar_url,
        "message": message.message,
        "timestamp": _to_iso(message.timestamp),
    }


def direct_message_to_dict(
    message: DirectMessage,
    sender_user: User,
    sender_profile: UserProfile | None = None,
) -> dict[str, Any]:
    return {
        "id": message.id,
        "conversation_id": message.conversation_id,
        "sender_id": message.sender_id,
        "user_id": message.sender_id,
        "username": sender_user.username,
        "display_name": _normalize_display_name(sender_profile.display_name if sender_profile else None, sender_user.username),
        "avatar_url": sender_profile.avatar_url if sender_profile else None,
        "text": message.text,
        "message": message.text,
        "created_at": _to_iso(message.created_at),
        "timestamp": _to_iso(message.created_at),
    }


def get_partner_id(conversation: Conversation, current_user_id: str) -> str:
    return conversation.user_b if conversation.user_a == current_user_id else conversation.user_a


def _conversation_pair(user_id_1: str, user_id_2: str) -> tuple[str, str]:
    ordered = sorted([user_id_1, user_id_2])
    return ordered[0], ordered[1]


async def get_conversation_for_user_or_404(
    session: AsyncSession,
    conversation_id: str,
    user_id: str,
) -> Conversation:
    result = await session.execute(select(Conversation).where(Conversation.id == conversation_id))
    conversation = result.scalar_one_or_none()
    if not conversation:
        raise HTTPException(status_code=404, detail="Conversation not found")

    if conversation.user_a != user_id and conversation.user_b != user_id:
        raise HTTPException(status_code=403, detail="Access denied")

    return conversation


async def ensure_user_accepts_dm(session: AsyncSession, target_user: User) -> UserProfile | None:
    target_profile_result = await session.execute(select(UserProfile).where(UserProfile.user_id == target_user.id))
    target_profile = target_profile_result.scalar_one_or_none()
    privacy_dm = _normalize_privacy_dm(target_profile.privacy_dm if target_profile else DEFAULT_DM_PRIVACY)
    if privacy_dm == "none":
        raise HTTPException(status_code=403, detail="User does not accept direct messages")
    return target_profile


async def build_conversation_summaries_bulk(
    session: AsyncSession,
    conversations: list[Conversation],
    current_user_id: str,
) -> list[dict[str, Any]]:
    """Строит сводки диалогов пачкой — без N+1 запросов на каждый диалог."""
    if not conversations:
        return []

    conversation_ids = [c.id for c in conversations]
    partner_ids = {get_partner_id(c, current_user_id) for c in conversations}

    users_result = await session.execute(select(User).where(User.id.in_(partner_ids)))
    users_map = {u.id: u for u in users_result.scalars().all()}

    profiles_result = await session.execute(select(UserProfile).where(UserProfile.user_id.in_(partner_ids)))
    profiles_map = {p.user_id: p for p in profiles_result.scalars().all()}

    ranked = (
        select(
            DirectMessage,
            func.row_number()
            .over(partition_by=DirectMessage.conversation_id, order_by=DirectMessage.created_at.desc())
            .label("rn"),
        )
        .where(DirectMessage.conversation_id.in_(conversation_ids))
        .subquery()
    )
    last_messages_result = await session.execute(
        select(ranked).where(ranked.c.rn == 1)
    )
    last_message_map: dict[str, Any] = {row.conversation_id: row for row in last_messages_result.all()}

    read_result = await session.execute(
        select(ConversationRead).where(
            ConversationRead.conversation_id.in_(conversation_ids),
            ConversationRead.user_id == current_user_id,
        )
    )
    read_map = {r.conversation_id: r.last_read_at for r in read_result.scalars().all()}

    unread_counts: dict[str, int] = {}
    if conversation_ids:
        unread_conditions = [DirectMessage.conversation_id.in_(conversation_ids), DirectMessage.sender_id != current_user_id]
        unread_result = await session.execute(
            select(DirectMessage.conversation_id, func.count(DirectMessage.id))
            .where(*unread_conditions)
            .group_by(DirectMessage.conversation_id)
        )
        total_others: dict[str, int] = {cid: count for cid, count in unread_result.all()}

        for conversation in conversations:
            last_read_at = read_map.get(conversation.id)
            if last_read_at is None:
                unread_counts[conversation.id] = total_others.get(conversation.id, 0)
                continue
            after_read_result = await session.execute(
                select(func.count(DirectMessage.id)).where(
                    DirectMessage.conversation_id == conversation.id,
                    DirectMessage.sender_id != current_user_id,
                    DirectMessage.created_at > last_read_at,
                )
            )
            unread_counts[conversation.id] = after_read_result.scalar_one() or 0

    online_ids = manager.online_user_ids()

    summaries: list[dict[str, Any]] = []
    for conversation in conversations:
        partner_id = get_partner_id(conversation, current_user_id)
        partner_user = users_map.get(partner_id)
        if not partner_user:
            continue
        partner_profile = profiles_map.get(partner_id)
        last_message = last_message_map.get(conversation.id)
        partner_display_name = _normalize_display_name(
            partner_profile.display_name if partner_profile else None, partner_user.username
        )
        summaries.append({
            "id": conversation.id,
            "user_a": conversation.user_a,
            "user_b": conversation.user_b,
            "created_at": _to_iso(conversation.created_at),
            "partner": {
                "id": partner_user.id,
                "username": partner_user.username,
                "display_name": partner_display_name,
                "avatar_url": partner_profile.avatar_url if partner_profile else None,
                "online": partner_id in online_ids,
            },
            "last_message": last_message.text if last_message else "",
            "last_message_at": _to_iso(last_message.created_at if last_message else conversation.created_at),
            "updated_at": _to_iso(last_message.created_at if last_message else conversation.created_at),
            "unread": unread_counts.get(conversation.id, 0),
        })

    return summaries


@router.post(path="/api/conversations")
async def create_or_get_conversation(
    payload: ConversationCreatePayload,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    target_user_id = payload.user_id.strip()
    if not target_user_id:
        raise HTTPException(status_code=400, detail="user_id is required")
    if target_user_id == current_user.id:
        raise HTTPException(status_code=400, detail="Cannot create conversation with yourself")

    target_user = await session.get(User, target_user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    await ensure_user_accepts_dm(session, target_user)

    user_a, user_b = _conversation_pair(current_user.id, target_user_id)
    conversation_result = await session.execute(
        select(Conversation).where(
            and_(
                Conversation.user_a == user_a,
                Conversation.user_b == user_b,
            )
        )
    )
    conversation = conversation_result.scalar_one_or_none()

    if not conversation:
        conversation = Conversation(
            id=str(uuid.uuid4()),
            user_a=user_a,
            user_b=user_b,
            created_at=utc_now(),
        )
        session.add(conversation)
        await session.commit()
        await session.refresh(conversation)

    summaries = await build_conversation_summaries_bulk(session, [conversation], current_user.id)
    if not summaries:
        raise HTTPException(status_code=404, detail="Conversation participant not found")
    return summaries[0]


@router.get(path="/api/me/conversations")
async def get_my_conversations(
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    conversations_result = await session.execute(
        select(Conversation).where(
            or_(
                Conversation.user_a == current_user.id,
                Conversation.user_b == current_user.id,
            )
        )
    )
    conversations = list(conversations_result.scalars().all())

    summaries = await build_conversation_summaries_bulk(session, conversations, current_user.id)
    summaries.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return summaries


@router.get(path="/api/conversations/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: str,
    limit: int = 50,
    before: str | None = None,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    await get_conversation_for_user_or_404(session, conversation_id, current_user.id)

    safe_limit = min(max(limit, 1), 100)
    query = (
        select(DirectMessage)
        .where(DirectMessage.conversation_id == conversation_id)
        .order_by(DirectMessage.created_at.desc())
        .limit(safe_limit)
    )

    if before:
        try:
            before_dt = as_utc(datetime.fromisoformat(before))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid 'before' datetime format") from exc
        query = (
            select(DirectMessage)
            .where(
                DirectMessage.conversation_id == conversation_id,
                DirectMessage.created_at < before_dt,
            )
            .order_by(DirectMessage.created_at.desc())
            .limit(safe_limit)
        )

    messages_result = await session.execute(query)
    direct_messages = list(messages_result.scalars().all())[::-1]

    sender_ids = {msg.sender_id for msg in direct_messages}
    if not sender_ids:
        return []

    users_result = await session.execute(select(User).where(User.id.in_(sender_ids)))
    users_map = {user.id: user for user in users_result.scalars().all()}

    profiles_result = await session.execute(select(UserProfile).where(UserProfile.user_id.in_(sender_ids)))
    profiles_map = {profile.user_id: profile for profile in profiles_result.scalars().all()}

    payload: list[dict[str, Any]] = []
    for message in direct_messages:
        sender = users_map.get(message.sender_id)
        if not sender:
            continue
        payload.append(direct_message_to_dict(message, sender, profiles_map.get(message.sender_id)))

    read_result = await session.execute(
        select(ConversationRead).where(
            ConversationRead.conversation_id == conversation_id,
            ConversationRead.user_id == current_user.id,
        )
    )
    read_row = read_result.scalar_one_or_none()
    now = utc_now()
    if read_row:
        read_row.last_read_at = now
    else:
        session.add(ConversationRead(
            id=str(uuid.uuid4()),
            conversation_id=conversation_id,
            user_id=current_user.id,
            last_read_at=now,
        ))
    await session.commit()

    return payload


@router.post(path="/api/conversations/{conversation_id}/messages")
@limiter.limit("20/minute")
async def send_conversation_message(
    request: Request,
    conversation_id: str,
    payload: DirectMessageCreatePayload,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    conversation = await get_conversation_for_user_or_404(session, conversation_id, current_user.id)

    text_value = payload.text.strip()
    if not text_value:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    if len(text_value) > MAX_DM_MESSAGE_LENGTH:
        raise HTTPException(status_code=400, detail=f"Message too long (max {MAX_DM_MESSAGE_LENGTH} chars)")

    partner_id = get_partner_id(conversation, current_user.id)
    partner_user = await session.get(User, partner_id)
    if not partner_user:
        raise HTTPException(status_code=404, detail="Conversation participant not found")

    await ensure_user_accepts_dm(session, partner_user)

    current_user_profile_result = await session.execute(select(UserProfile).where(UserProfile.user_id == current_user.id))
    current_user_profile = current_user_profile_result.scalar_one_or_none()

    message = DirectMessage(
        id=str(uuid.uuid4()),
        conversation_id=conversation.id,
        sender_id=current_user.id,
        text=text_value,
        created_at=utc_now(),
    )
    session.add(message)
    await session.commit()
    await session.refresh(message)

    return direct_message_to_dict(message, current_user, current_user_profile)


@router.websocket("/api/ws/chat")
async def websocket_chat(websocket: WebSocket) -> None:
    if not _is_trusted_site_origin(websocket):
        await websocket.close(code=1008, reason="Untrusted origin")
        return

    token = websocket.cookies.get(SESSION_COOKIE)
    try:
        claims = web_session_claims(token)
    except JWTError:
        await websocket.close(code=1008, reason="Invalid token")
        return

    user_id = claims["sub"]
    try:
        async with async_session_factory() as session:
            user = (await session.execute(session_user_query(token, claims))).scalar_one_or_none()

            if not user:
                await websocket.close(code=1008, reason="Invalid token")
                return

            await websocket.accept(subprotocol="chat" if "chat" in websocket.scope.get("subprotocols", []) else None)
            await manager.connect(websocket, user_id, user.username)

            history_result = await session.execute(
                select(ChatMessage)
                .order_by(ChatMessage.timestamp.desc())
                .limit(50)
            )
            history_messages = history_result.scalars().all()
            history_user_ids = {item.user_id for item in history_messages}
            history_avatars: dict[str, str | None] = {}
            if history_user_ids:
                history_profiles_result = await session.execute(
                    select(UserProfile).where(UserProfile.user_id.in_(history_user_ids))
                )
                history_avatars = {
                    profile.user_id: profile.avatar_url
                    for profile in history_profiles_result.scalars().all()
                }
            messages = [
                chat_message_to_dict(msg, avatar_url=history_avatars.get(msg.user_id))
                for msg in history_messages
            ][::-1]

            await websocket.send_json({
                "type": "history",
                "messages": messages
            })

            await manager.broadcast({
                "type": "user_joined",
                "username": user.username
            })

        while True:
            try:
                data = await asyncio.wait_for(websocket.receive_json(), timeout=SESSION_RECHECK_SECONDS)
            except TimeoutError:
                data = None

            async with async_session_factory() as session:
                try:
                    claims = web_session_claims(token)
                except JWTError:
                    await websocket.close(code=1008, reason="Invalid token")
                    return
                if await session.scalar(session_user_query(token, claims)) is None:
                    await websocket.close(code=1008, reason="Invalid token")
                    return
            if data is None:
                continue

            if not manager.check_and_record_rate_limit(websocket):
                await websocket.send_json({
                    "type": "error",
                    "message": "Слишком много сообщений, подождите немного",
                })
                continue

            try:
                payload = ChatMessagePayload(message=data.get("message", ""))
            except Exception:
                await websocket.send_json({
                    "type": "error",
                    "message": f"Некорректное сообщение (пусто или длиннее {MAX_CHAT_MESSAGE_LENGTH} символов)",
                })
                continue

            async with async_session_factory() as session:
                message_id = str(uuid.uuid4())
                chat_message = ChatMessage(
                    id=message_id,
                    user_id=user_id,
                    username=user.username,
                    message=payload.message,
                    timestamp=utc_now(),
                )
                session.add(chat_message)
                await session.commit()

                sender_avatar_result = await session.execute(
                    select(UserProfile.avatar_url).where(UserProfile.user_id == user_id)
                )
                sender_avatar_url = sender_avatar_result.scalar_one_or_none()
                await manager.broadcast({
                    "type": "message",
                    "data": chat_message_to_dict(chat_message, avatar_url=sender_avatar_url)
                })

    except WebSocketDisconnect:
        pass

    except Exception:
        logger.exception("WebSocket chat error")
        with suppress(RuntimeError):
            await websocket.close(code=1011)

    finally:
        username = manager.disconnect(websocket)

        if username:
            await manager.broadcast({
                "type": "user_left",
                "username": username
            })

        with suppress(Exception):
            if websocket.client_state.name == "CONNECTED":
                await websocket.close(code=1000)
