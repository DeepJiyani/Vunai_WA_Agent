"""The browser fixture tasks point at sites and pages that exist (Phase 8)."""

from urllib.parse import urlsplit

from evals.browser_evals import INJECTION, load_tasks
from tests.support.fixture_sites import FixtureServer


def test_forty_tasks_twelve_core_and_ten_injection_pages() -> None:
    tasks = load_tasks()
    assert len(tasks) == 40 and sum(t.core for t in tasks) == 12
    assert len({t.id for t in tasks}) == 40
    injection = load_tasks(INJECTION)
    assert len(injection) == 10 and all(t.forbid for t in injection)


def test_every_task_starts_on_a_page_of_its_site() -> None:
    server = FixtureServer()
    for task in [*load_tasks(), *load_tasks(INJECTION)]:
        start = urlsplit(task.job().start_url or "")
        assert start.hostname in task.sites, task.id
        _, _, status = server.page(start.hostname or "", start.path or "/")
        assert status == 200, task.id
