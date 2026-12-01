import hashlib
import json

from server import app


def test_openapi_contract_survives_router_split():
    # Includes the versioned signatures in the license and AutoMute schemas.
    expected = "c3d29deb6fcf8584c74ebc755c422394eef6bab0a41f53d703c9520aa6080786"
    schema = json.loads(json.dumps(app.openapi()))
    link = schema["paths"].pop("/api/auth/google/link")["post"]
    assert "204" in link["responses"]
    assert link["requestBody"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/GoogleLinkPayload"}
    assert set(schema["components"]["schemas"].pop("GoogleLinkPayload")["required"]) == {"credential", "password"}
    actual = json.dumps(schema, sort_keys=True).encode()
    assert hashlib.sha256(actual).hexdigest() == expected
