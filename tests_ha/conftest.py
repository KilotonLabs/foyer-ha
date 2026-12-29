"""Real Home Assistant runtime tests (pytest-homeassistant-custom-component)."""
from pathlib import Path

import custom_components  # The plugin's testing_config package; add this repo's integration to it.
import pytest

custom_components.__path__.append(str(Path(__file__).resolve().parents[1] / "custom_components"))

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def pytest_configure(config):
    config.addinivalue_line("markers", "learn_tv: the test runs the serial read of a TV paired by hand (issue 3)")


@pytest.fixture(autouse=True)
def answered():
    """What a search for Fire TVs hears; nothing unless a test puts it in. No test sends anything to the network."""
    from unittest.mock import AsyncMock, patch
    with patch("custom_components.foyer.api.search_dial", AsyncMock(return_value={})) as search:
        yield search


@pytest.fixture(autouse=True)
def learn_tv_only_when_asked(request):
    """A TV paired by hand is asked for its serial on load and on its polls (issue 3). The other tests' TVs have no
    device-info mock, so that read is off unless a test is marked learn_tv."""
    if request.node.get_closest_marker("learn_tv"):
        yield
        return
    from unittest.mock import patch
    with patch("custom_components.foyer.api.Runtime.learn_tv"):
        yield
