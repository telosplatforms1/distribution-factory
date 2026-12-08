import pytest

from campaign_mcp import oauth


@pytest.fixture(autouse=True)
def no_installed_sign_in_broker():
    """Keep tests independent of an installed plugin (such as campaign-mcp-telos) that registers a broker."""
    previous = oauth._broker
    oauth.set_sign_in_broker(None)
    yield
    oauth.set_sign_in_broker(previous)
