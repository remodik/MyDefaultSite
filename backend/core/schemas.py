from pydantic import BaseModel, ConfigDict


class _StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
