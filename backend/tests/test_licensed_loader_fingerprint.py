import hashlib

import pytest

from licensed_loader import LicensedLoaderError, LicensedProject, fingerprint


@pytest.fixture(autouse=True)
def machine_sources(monkeypatch, tmp_path):
    monkeypatch.delenv("LICENSE_MACHINE_ID", raising=False)
    monkeypatch.delenv("LICENSE_MACHINE_ID_FILE", raising=False)
    monkeypatch.setattr(fingerprint.platform, "system", lambda: "Linux")
    path = tmp_path / "machine-id"
    monkeypatch.setattr(fingerprint, "_MACHINE_ID_PATHS", (path,))
    return path


@pytest.mark.parametrize("source", ["machine-id", "env", "persistent-file"])
def test_fingerprint_is_stable_across_container_restart(monkeypatch, machine_sources, source):
    machine_id = "persisted-device-01"
    if source == "env":
        monkeypatch.setenv("LICENSE_MACHINE_ID", machine_id)
        machine_sources.write_text("a-different-system-id", encoding="utf-8")
    else:
        machine_sources.write_text(machine_id + "\n", encoding="utf-8")
        if source == "persistent-file":
            monkeypatch.setenv("LICENSE_MACHINE_ID_FILE", str(machine_sources))

    nodes = iter((0x010000000001, 0x010000000002))
    monkeypatch.setattr(fingerprint.uuid, "getnode", lambda: next(nodes))
    monkeypatch.setattr(fingerprint.platform, "node", lambda: "container-before")
    before = fingerprint.hardware_fingerprint()
    monkeypatch.setattr(fingerprint.platform, "node", lambda: "container-after")
    after = fingerprint.hardware_fingerprint()
    expected = hashlib.sha256(f"machine-id:{machine_id}".encode()).hexdigest()[:32]
    assert before == after == expected


def test_random_mac_is_rejected_without_a_stable_id(monkeypatch):
    monkeypatch.setattr(fingerprint.uuid, "getnode", lambda: 0x010000000002)
    with pytest.raises(LicensedLoaderError, match="LICENSE_MACHINE_ID"):
        fingerprint.hardware_fingerprint()


def test_unicast_mac_is_available_as_a_fallback(monkeypatch):
    monkeypatch.setattr(fingerprint.uuid, "getnode", lambda: 0x02123456789A)
    expected = hashlib.sha256(b"mac:02123456789a").hexdigest()[:32]
    assert fingerprint.hardware_fingerprint() == expected


def test_explicit_fingerprint_remains_supported(monkeypatch):
    monkeypatch.setattr(fingerprint.uuid, "getnode", lambda: 0x010000000002)
    args = ("LL_synthetic_fingerprint", "https://licensing.example.test", "project")
    assert LicensedProject(*args, hardware_fingerprint="legacy-bound-id").hardware_fingerprint == "legacy-bound-id"
    assert LicensedProject(*args, hardware_fingerprint="").hardware_fingerprint == ""
