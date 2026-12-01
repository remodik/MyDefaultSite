from core.schemas import _StrictSchema
from pydantic import Field, field_validator, model_validator


class PurchaseResponse(_StrictSchema):
    id: str
    user_id: str
    course_id: str | None
    part_id: str | None
    amount: int
    status: str
    sbp_comment: str | None
    yookassa_payment_id: str | None = None
    created_at: str

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        allowed = {"pending", "completed", "cancelled"}
        if value not in allowed:
            raise ValueError("Недопустимый статус покупки")
        return value


class PurchaseWithPaymentResponse(_StrictSchema):
    purchase: PurchaseResponse
    confirmation_url: str | None = None

    @model_validator(mode="after")
    def validate_payment_payload(self) -> "PurchaseWithPaymentResponse":
        if self.purchase.status == "pending" and not self.confirmation_url:
            raise ValueError("Для ожидающей покупки требуется confirmation_url ЮKassa")
        return self


class AdminPurchaseResponse(PurchaseResponse):
    username: str
    course_title: str | None
    part_title: str | None


class DonateRequest(_StrictSchema):
    amount: int = Field(..., ge=10, le=300000, description="Сумма пожертвования в рублях")
    message: str | None = Field(default=None, max_length=200)


class AdminDonationResponse(_StrictSchema):
    id: str
    amount: int
    message: str | None
    status: str
    created_at: str | None
    completed_at: str | None
