from core.schemas import _StrictSchema
from pydantic import Field, field_validator


class CourseCreate(_StrictSchema):
    title: str = Field(..., min_length=1, max_length=255)
    short_description: str = Field("", max_length=512)
    description: str = Field("", max_length=50000)
    price: int = Field(0, ge=0)
    cover_url: str | None = Field(None, max_length=512)
    is_published: bool = False

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Название курса не может быть пустым")
        return cleaned

    @field_validator("short_description", "description")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()

    @field_validator("cover_url")
    @classmethod
    def normalize_cover_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CourseUpdate(_StrictSchema):
    title: str | None = Field(None, min_length=1, max_length=255)
    short_description: str | None = Field(None, max_length=512)
    description: str | None = Field(None, max_length=50000)
    price: int | None = Field(None, ge=0)
    cover_url: str | None = None
    is_published: bool | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return value
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Название курса не может быть пустым")
        return cleaned

    @field_validator("short_description", "description")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return value.strip()

    @field_validator("cover_url")
    @classmethod
    def normalize_optional_cover_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class CourseResponse(_StrictSchema):
    id: str
    title: str
    short_description: str
    description: str
    price: int
    cover_url: str | None
    is_published: bool
    created_at: str
    updated_at: str
    parts: list["CoursePartResponse"] | None = None


class CoursePartCreate(_StrictSchema):
    module_title: str = Field("", max_length=255)
    title: str = Field(..., min_length=1, max_length=255)
    description: str = Field("", max_length=512)
    content: str = Field("", max_length=500000)
    price: int = Field(0, ge=0)
    order: int = Field(0, ge=0)
    is_preview: bool = False

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Название раздела не может быть пустым")
        return cleaned

    @field_validator("description")
    @classmethod
    def strip_description(cls, value: str) -> str:
        return value.strip()


class CoursePartUpdate(_StrictSchema):
    module_title: str | None = Field(None, max_length=255)
    title: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = Field(None, max_length=512)
    content: str | None = Field(None, max_length=500000)
    price: int | None = Field(None, ge=0)
    order: int | None = Field(None, ge=0)
    is_preview: bool | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return value
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Название раздела не может быть пустым")
        return cleaned

    @field_validator("description")
    @classmethod
    def strip_optional_description(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return value.strip()


class CoursePartResponse(_StrictSchema):
    id: str
    course_id: str
    module_title: str
    title: str
    description: str
    price: int
    order: int
    is_preview: bool
    has_access: bool
    created_at: str
    updated_at: str


class CoursePartContentResponse(CoursePartResponse):
    content: str


CourseResponse.model_rebuild()
