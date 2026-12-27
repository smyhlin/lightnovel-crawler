import json
from types import SimpleNamespace
from unittest.mock import Mock

import scraper as scraper_lib

from lncrawl.config import Config
from lncrawl.context import ctx
from lncrawl.services.scraper import ScraperService
from lncrawl.utils.proxy_tools import ProxyExit, ProxyKind


class FakeState:
    def __init__(self, exits):
        self.exits = SimpleNamespace(release_all=Mock())
        self.configured_exits = exits


def proxy(url, label):
    return ProxyExit(url=url, label=label, kind=ProxyKind.isp)


def test_additive_save_preserves_assignments_and_uses_new_proxy(monkeypatch, tmp_path):
    config = Config()
    config.crawler.enable_proxy = True
    config.crawler.can_use_browser = False
    config.crawler.spread_across_exits = True
    config.crawler.proxies = [
        proxy("http://proxy-a.test:8000", "a"),
        proxy("http://proxy-b.test:8000", "b"),
    ]
    monkeypatch.setattr(ctx, "config", config)

    service = ScraperService()
    spawned = []

    def spawn(rotation):
        state = FakeState(rotation)
        spawned.append(state)
        return state

    monkeypatch.setattr(service, "_spawn", spawn)
    before = service.states()
    # Consumer-visible assignment: sessions draw states round-robin.
    monkeypatch.setattr(scraper_lib, "Scraper", SimpleNamespace)
    old_sessions = [service.open("https://one.test"), service.open("https://two.test")]
    old_assignments = [session.state for session in old_sessions]
    assert old_assignments == before

    service.proxies = lambda: []
    new_proxy = proxy("http://proxy-c.test:8000", "c")
    config.config_file = tmp_path / "config.json"
    result = service.set_proxies(config.crawler.proxies + [new_proxy])

    assert result == []
    saved = json.loads(config.config_file.read_text(encoding="utf-8"))
    assert [entry["url"] for entry in saved["crawler"]["proxies"]] == [
        "http://proxy-a.test:8000",
        "http://proxy-b.test:8000",
        new_proxy.url,
    ]
    assert service.states()[:2] == before
    new_session = service.open("https://three.test")
    assert new_session.state is spawned[-1]
    assert new_session.state.configured_exits[0].url == new_proxy.url
    assert new_session.state not in old_assignments
    assert [session.state for session in old_sessions] == old_assignments
