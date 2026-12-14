"""Guard the native dev defaults without invoking Make or starting either server."""

from pathlib import Path

MAKEFILE = (Path(__file__).resolve().parents[3] / "Makefile").read_text(encoding="utf-8")
# The separate Compose targets below the gate document their own web port.
DEV = MAKEFILE.split("\ncheck:", 1)[0]


def test_dev_defaults_avoid_live_installation() -> None:
    assert "8091" not in DEV
    assert "9443" not in DEV
    assert "/run/crewhub-loops" not in DEV
    assert "crewhub-loops-data" not in DEV


def test_dev_data_and_socket_default_to_checkout() -> None:
    for name in ("CHL_STATE_DIR", "CHL_UPLOADS_DIR", "CHL_SOCKET_PATH"):
        assert f"{name} ?= $(CURDIR)/.dev/" in DEV
