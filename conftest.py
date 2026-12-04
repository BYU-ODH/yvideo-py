from unittest import mock

import pytest


@pytest.fixture(autouse=True)
def no_youtube_title_requests():
    """Keep tests off the network; tests that need a title patch it themselves."""
    with mock.patch("core.youtube_utils.fetch_youtube_title", return_value=None):
        yield
