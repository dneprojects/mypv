"""No deprecated Home Assistant API is used (#65, #66)."""

import importlib.util
import logging
from pathlib import Path

import pytest

from custom_components import mypv
from custom_components.mypv.config_flow import MpvConfigFlow


@pytest.mark.parametrize("module", ["climate", "water_heater"])
def test_no_deprecated_temperature_members(
    caplog: pytest.LogCaptureFixture, module: str
) -> None:
    """HA checks the members when the class is created, so load a fresh copy."""
    spec = importlib.util.spec_from_file_location(
        f"custom_components.mypv._probe_{module}",
        Path(mypv.__file__).parent / f"{module}.py",
    )
    assert spec is not None
    assert spec.loader is not None
    with caplog.at_level(logging.WARNING):
        spec.loader.exec_module(importlib.util.module_from_spec(spec))

    assert not [r for r in caplog.records if "provides the deprecated" in r.message]


def test_no_connection_class() -> None:
    """The config flow no longer sets the deprecated connection class (#66)."""
    assert "CONNECTION_CLASS" not in MpvConfigFlow.__dict__
