from pydantic import BaseModel, EmailStr


class UserCreate(BaseModel):
    username: str
    email: EmailStr | None = None
    password: str


class UserLogin(BaseModel):
    username: str
    password: str


class GoogleAuthPayload(BaseModel):
    credential: str


class GoogleLinkPayload(GoogleAuthPayload):
    password: str


class WebSessionResponse(BaseModel):
    user: dict


class PasswordResetRequest(BaseModel):
    email: str


class PasswordReset(BaseModel):
    token: str
    new_password: str


class ProfileUpdatePayload(BaseModel):
    display_name: str | None = None
    bio: str | None = None
    avatar_url: str | None = None
    accent_color: str | None = None
    privacy_dm: str | None = None
