"""File ingestion stays available; technical downloads are absent."""

from html.parser import HTMLParser
from fastapi.testclient import TestClient
from portfolio.web import create_app


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href", ""))


def test_analyst_pages_have_no_technical_downloads(app):
    with TestClient(create_app(app)) as client:
        for path in ("/", "/configure", "/prepare", "/help/upload"):
            response = client.get(path)
            assert response.status_code == 200
            links = Links()
            links.feed(response.text)
            assert not any(
                "/api/demo-data/" in url or url.endswith((".csv", ".json")) for url in links.links
            )
            assert "Скачать CSV" not in response.text
        assert 'id="exportCsv"' not in client.get("/").text
        script = client.get("/static/prepare.js").text
        assert "Витрина CSV" not in script
        assert "Каталог для CLI" not in script
        assert "report.json" not in script
        assert ".xlsx,.parquet" in script
        assert "Поиск проблемных сегментов" in script
