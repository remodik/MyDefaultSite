import hashlib
import json

from server import app


def test_openapi_contract_survives_router_split():
    # Includes the versioned signatures in the license and AutoMute schemas.
    expected = "c3d29deb6fcf8584c74ebc755c422394eef6bab0a41f53d703c9520aa6080786"
    actual = json.dumps(app.openapi(), sort_keys=True).encode()
    assert hashlib.sha256(actual).hexdigest() == expected
