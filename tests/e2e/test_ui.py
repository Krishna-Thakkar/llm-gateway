"""The admin UI in a real browser, against the platform that `make dev` starts.

They are not part of `make test`, because they need a running platform. `make e2e` runs them.
"""

import os
import uuid
from collections.abc import Callable, Iterator

import httpx2
import pytest
from playwright.sync_api import Browser, Page, expect, sync_playwright

URL = os.environ.get("URL", "http://localhost:8080")
LAPTOP, PHONE = {"width": 1280, "height": 800}, {"width": 390, "height": 844}
PAGES = {
    "/": "Overview",
    "/traces": "Traces",
    "/teams": "Teams",
    "/routes": "Routes",
    "/shadow": "Shadow",
    "/prompts": "Prompts",
    "/evals": "Evals",
    "/playground": "Playground",
    "/refunds": "Refund agent",
}
Login = Callable[[str], Page]


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    """One browser for the tests in this file. Each of them gets a window without cookies."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def login(browser: Browser) -> Iterator[Login]:
    """Log in with one of the two users, and fail the test if a page raises an error."""
    context = browser.new_context(base_url=URL, viewport=LAPTOP)
    problems: list[str] = []

    def open_as(user: str) -> Page:
        """A page after the login. The passwords of `make dev` are the names of the users."""
        page = context.new_page()
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.goto("/")
        page.get_by_label("Email").fill(f"{user}@example.com")
        page.get_by_label("Password").fill(user)
        page.get_by_role("button", name="Log in").click()
        expect(page.get_by_role("heading", name="Overview")).to_be_visible()
        return page

    yield open_as
    context.close()
    assert problems == []


def test_a_wrong_password_is_explained(browser: Browser) -> None:
    """Nothing says whether the email exists."""
    page = browser.new_page(base_url=URL)
    page.goto("/teams")
    page.get_by_label("Email").fill("admin@example.com")
    page.get_by_label("Password").fill("wrong")
    page.get_by_role("button", name="Log in").click()
    expect(page.get_by_role("alert")).to_have_text("The email or the password is wrong")
    page.close()


@pytest.mark.parametrize("size", [LAPTOP, PHONE], ids=["laptop", "phone"])
def test_every_page_fits_the_screen(login: Login, size: dict[str, int]) -> None:
    """A page has its title and loads, and only tables scroll sideways."""
    page = login("viewer")
    page.set_viewport_size(size)
    for path, title in PAGES.items():
        page.goto(path)
        expect(page.get_by_role("heading", name=title, exact=True, level=1)).to_be_visible()
        page.wait_for_load_state("networkidle")
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= size["width"], f"{path} is {width} pixels wide"


def test_a_viewer_sees_no_buttons_that_change_something(login: Login) -> None:
    """The API refuses the changes too."""
    page = login("viewer")
    for path, button in (("/teams", "New team"), ("/routes", "New route")):
        page.goto(path)
        expect(page.get_by_role("table").first).to_be_visible()
        expect(page.get_by_role("button", name=button)).to_have_count(0)


def test_a_new_key_works_until_it_is_revoked(login: Login) -> None:
    """From the team to the first request, and back."""
    page = login("admin")
    page.goto("/teams")
    page.get_by_role("button", name="New team").click()
    page.get_by_label("Name").fill(f"Browser test {uuid.uuid4().hex[:6]}")
    page.get_by_role("button", name="Create team").click()
    page.get_by_role("button", name="New key").click()
    page.get_by_role("button", name="Create key").click()
    key = page.get_by_role("dialog").get_by_text("tmt_").inner_text()
    page.get_by_role("button", name="Close").click()

    body = {"model": "auto", "messages": [{"role": "user", "content": "Hello"}]}
    headers = {"authorization": f"Bearer {key}"}
    answer = httpx2.post(f"{URL}/v1/chat/completions", json=body, headers=headers)
    assert answer.status_code == 200, answer.text

    page.get_by_role("button", name="Revoke").click()
    page.get_by_role("button", name="Revoke key").click()
    expect(page.get_by_text("Revoked on")).to_be_visible()
    refused = httpx2.post(f"{URL}/v1/chat/completions", json=body, headers=headers)
    assert refused.status_code == 401


def test_the_playground_shows_a_fallback(login: Login) -> None:
    """The failed provider and the one that answered are both on the time axis."""
    page = login("viewer")
    page.goto("/playground")
    page.get_by_label("Message").fill("Where is my order?")
    page.get_by_label("Model", exact=True).select_option("gpt-6-luna")
    page.get_by_label("Pretend that a provider is down").select_option("openai")
    page.get_by_role("button", name="Send request").click()
    expect(page.get_by_role("heading", name="Answer from")).not_to_contain_text("gpt-6-luna")
    page.get_by_role("button", name="Good answer").click()
    expect(page.get_by_text("Thank you")).to_be_visible()
    page.get_by_role("link", name="Open the trace").click()
    expect(page.get_by_text("gpt-6-luna").first).to_be_visible()
    expect(page.get_by_text("Mock").first).to_be_visible()


def test_a_route_with_an_ab_test(login: Login) -> None:
    """Mistakes are shown in the form, and a removed route is gone from the list."""
    page = login("admin")
    name = f"browser-{uuid.uuid4().hex[:6]}"
    page.goto("/routes")
    page.get_by_role("button", name="New route").click()
    page.get_by_label("Name", exact=True).fill(name)
    page.get_by_label("gpt-6-luna", exact=True).check()
    expect(page.get_by_text("Only one provider is selected")).to_be_visible()
    page.get_by_label("gpt-6-luna", exact=True).uncheck()
    page.get_by_label("A/B test").check()
    page.get_by_label("Variant", exact=True).nth(1).fill("a")
    page.get_by_role("button", name="Create route").click()
    expect(page.get_by_role("alert")).to_have_text("Two variants have the same name")
    page.get_by_label("Variant", exact=True).nth(1).fill("b")
    page.get_by_role("button", name="Create route").click()
    expect(page.get_by_role("heading", name="A/B test")).to_be_visible()
    page.get_by_role("button", name="Remove route").click()
    page.get_by_role("dialog").get_by_role("button", name="Remove route").click()
    expect(page.get_by_role("heading", name="Routes", exact=True)).to_be_visible()
    expect(page.get_by_text(name)).to_have_count(0)


def test_the_refund_agent_answers(login: Login) -> None:
    """Mock models only look up the order, but the steps and the answer have to appear."""
    page = login("viewer")
    page.goto("/refunds")
    page.get_by_label("Message from the customer").fill("One item was missing")
    page.get_by_role("button", name="Send message").click()
    steps = page.get_by_role("region", name="Steps")
    expect(steps.get_by_text("Look up order").first).to_be_visible(timeout=15_000)
    expect(page.get_by_role("button", name="Send message")).to_be_enabled(timeout=15_000)
