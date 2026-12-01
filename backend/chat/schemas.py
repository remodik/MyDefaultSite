from pydantic import BaseModel, field_validator

MAX_CHAT_MESSAGE_LENGTH = 1000


class ChatMessagePayload(BaseModel):
    message: str

    @field_validator("message")
    @classmethod
    def validate_message(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("Message cannot be empty")
        if len(clean) > MAX_CHAT_MESSAGE_LENGTH:
            raise ValueError(f"Message too long (max {MAX_CHAT_MESSAGE_LENGTH} chars)")
        return clean


class ConversationCreatePayload(BaseModel):
    user_id: str


class DirectMessageCreatePayload(BaseModel):
    text: str
