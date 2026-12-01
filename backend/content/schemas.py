from pydantic import BaseModel, EmailStr, Field


class ServiceCreate(BaseModel):
    name: str
    description: str
    price: str
    estimated_time: str
    payment_methods: str
    frameworks: str


class ServiceUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    price: str | None = None
    estimated_time: str | None = None
    payment_methods: str | None = None
    frameworks: str | None = None


class ContactMessage(BaseModel):
    name: str
    email: EmailStr
    phone: str | None = None
    subject: str
    message: str


class WorkBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field("", max_length=2000)
    subject: str = Field("", max_length=255)
    display_date: str = Field("", max_length=64)
    icon: str = Field("book", max_length=64)
    tags: str = Field("", max_length=512)
    is_published: bool = True
    sort_order: int = 0


class WorkUpdate(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = Field(None, max_length=2000)
    subject: str | None = Field(None, max_length=255)
    display_date: str | None = Field(None, max_length=64)
    icon: str | None = Field(None, max_length=64)
    tags: str | None = Field(None, max_length=512)
    is_published: bool | None = None
    sort_order: int | None = None
    slug: str | None = Field(None, max_length=160)
