import pytest
from playwright.sync_api import Page

from tests.fixtures.db import PlaywrightRunner


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_health_endpoint_on_desktop_and_mobile(
    run_in_playwright: PlaywrightRunner,
    live_server_url: str,
    width: int,
    height: int,
) -> None:
    def _scenario(page: Page) -> None:
        page.set_viewport_size({"width": width, "height": height})
        response = page.goto(f"{live_server_url}/health")

        assert response is not None
        assert response.status == 200
        assert response.json() == {"status": "ok", "database": "ok"}
        assert page.evaluate("() => window.innerWidth") == width

    run_in_playwright(_scenario)
