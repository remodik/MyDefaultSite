import re
import time
from datetime import UTC, datetime, timedelta, timezone

import pytest
from license import utils


def test_license_key_uses_cryptographic_choice(monkeypatch):
    draws = iter("ABCD1234WXYZ")

    def choose(alphabet):
        char = next(draws)
        assert char in alphabet
        return char

    monkeypatch.setattr(utils.secrets, "choice", choose)
    assert utils.generate_license_key() == "ABCD-1234-WXYZ"
    assert next(draws, None) is None


def test_response_signature_covers_keys_and_boundaries_without_logging(caplog):
    with caplog.at_level("WARNING"):
        first = utils.sign_response({"a": "12", "b": "3"})
        second = utils.sign_response({"a": "1", "b": "23"})
    assert first != second
    assert first != utils.sign_response({"x": "12", "y": "3"})
    assert first == utils.sign_response({"b": "3", "sign": "ignored", "a": "12"})
    assert first == utils.hmac_sha256_hex('{"a":"12","b":"3"}')
    assert not caplog.records


def test_json_serializes_nested_structures_and_preserves_wire_types():
    payload = {"list": [True, None, 1.0], "dict": {"я": "значение", "a": 2}}
    canonical = '{"dict":{"a":2,"я":"значение"},"list":[true,null,1.0]}'
    assert utils._gson_str(payload) == canonical
    assert utils._gson_str([{"b": 2, "a": 1}]) == '[{"a":1,"b":2}]'
    assert utils._gson_str(1.0) == "1"
    assert utils.sign_response(payload) == utils.hmac_sha256_hex(canonical)


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_non_finite_floats_are_rejected(value):
    with pytest.raises(ValueError, match="Non-finite"):
        utils._gson_str(value)
    with pytest.raises(ValueError):
        utils.sign_response({"nested": [{"value": value}]})


def test_offline_token_is_bound_to_license_device_and_expiry():
    hwid = "test|device"
    expires_at = 1767225600000
    key = "TEST-KEYS-0001"
    token = utils.generate_offline_token(hwid, expires_at, license_key=key)
    assert re.fullmatch(r"v2\.[0-9a-f]{64}", token)
    assert utils.verify_offline_token(hwid, expires_at, token, license_key=key)
    assert not utils.verify_offline_token(hwid, expires_at, token, license_key="TEST-KEYS-0002")
    assert not utils.verify_offline_token("different-device", expires_at, token, license_key=key)
    assert not utils.verify_offline_token(hwid, expires_at + 1, token, license_key=key)
    assert not utils.verify_offline_token(hwid, expires_at, "невалидный токен", license_key=key)
    legacy = utils.hmac_sha256_hex(f"{hwid}|{expires_at}")
    assert not utils.verify_offline_token(hwid, expires_at, legacy, license_key=key)


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="Platform cannot change process timezone")
def test_dt_to_ms_treats_naive_values_as_utc_regardless_of_system_timezone(monkeypatch):
    utc = datetime(2026, 1, 1, 0, 0, 0, 123000, tzinfo=UTC)
    aware = utc.astimezone(timezone(timedelta(hours=3)))
    naive = utc.replace(tzinfo=None)
    try:
        with monkeypatch.context() as env:
            for tz in ("GMT+8", "GMT-9"):
                env.setenv("TZ", tz)
                time.tzset()
                assert utils.dt_to_ms(naive) == utils.dt_to_ms(aware) == 1767225600123
    finally:
        time.tzset()
    assert utils.dt_to_ms(None) is None
