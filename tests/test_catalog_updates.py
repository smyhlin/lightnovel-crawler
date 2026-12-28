import gzip
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from lncrawl.services import github


def test_source_update_paths(tmp_path, monkeypatch):
    root = tmp_path / "sources"
    root.mkdir()
    downloaded = []
    crawler = SimpleNamespace(user_sources=root, index_file_download_url="https://example.org/dev/sources/_index.zip")
    http = SimpleNamespace(download=lambda url, file: downloaded.append((url, file)))
    monkeypatch.setattr(github, "ctx", SimpleNamespace(config=SimpleNamespace(crawler=crawler), http=http))
    client = github.GitHubService()
    client.download_online_source("sources/en/a book.py")
    for path in ["/sources/x.py", "sources/../x.py", "sources/en\\x.py", "sources/en/file.zip", "other/x.py"]:
        with pytest.raises(ValueError):
            client.download_online_source(path)
    assert downloaded == [("https://example.org/dev/sources/en/a%20book.py", root / "en/a book.py")]


def test_bad_catalog_does_not_poison_refresh(monkeypatch):
    catalog = Path(__file__).resolve().parents[1] / "sources" / "_index.zip"
    responses = iter([gzip.compress(b"not json"), catalog.read_bytes()])
    crawler = SimpleNamespace(index_file_download_url="https://example.org/dev/sources/_index.zip")
    http = SimpleNamespace(get=lambda url: next(responses))
    monkeypatch.setattr(github, "ctx", SimpleNamespace(config=SimpleNamespace(crawler=crawler), http=http))
    client = github.GitHubService()
    with pytest.raises(ValidationError):
        client.fetch_online_source()
    assert client.fetch_online_source().supported["https://tigertranslations.org/"]
