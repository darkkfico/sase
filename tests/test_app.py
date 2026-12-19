"""Offline-safe smoke, auth, and parser unit tests for CI/CD."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import app
from scrapers.autoblic import AutoBlicScraper
from scrapers.base import BaseScraper
from scrapers.partsshop_v2 import PartsShopV2Scraper
from scrapers.solid import SolidScraper
from scrapers.topmotive import TopMotiveScraper
from script import PartsShopClient


@pytest.fixture(autouse=True)
def _set_test_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_AUTH_USERNAME", "testuser")
    monkeypatch.setenv("APP_AUTH_PASSWORD", "testpass123")
    monkeypatch.setenv("APP_AUTH_SECRET", "test-secret-key-for-ci")


@pytest.fixture()
def anon_client() -> TestClient:
    return TestClient(app)


@pytest.fixture()
def auth_client() -> TestClient:
    c = TestClient(app)
    resp = c.post("/login", json={"username": "testuser", "password": "testpass123"})
    assert resp.status_code == 200
    return c


# ---------------------------------------------------------------------------
# 1. Authentication & route protection tests
# ---------------------------------------------------------------------------

def test_unauthenticated_root_redirects_to_login(anon_client: TestClient) -> None:
    resp = anon_client.get("/", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/login"


def test_unauthenticated_api_returns_401(anon_client: TestClient) -> None:
    resp = anon_client.get("/api/sources")
    assert resp.status_code == 401
    resp2 = anon_client.get("/api/search", params={"oe": "1J0422804A"})
    assert resp2.status_code == 401


def test_login_page_accessible_without_auth(anon_client: TestClient) -> None:
    resp = anon_client.get("/login")
    assert resp.status_code == 200
    assert 'id="loginForm"' in resp.text
    assert "register" not in resp.text.lower()


def test_login_rejects_wrong_credentials(anon_client: TestClient) -> None:
    resp = anon_client.post("/login", json={"username": "testuser", "password": "wrong"})
    assert resp.status_code == 401


def test_login_and_logout_flow(anon_client: TestClient) -> None:
    resp = anon_client.post("/login", json={"username": "testuser", "password": "testpass123"})
    assert resp.status_code == 200
    assert "parts_session" in anon_client.cookies

    # Now authenticated: can reach /
    home = anon_client.get("/", follow_redirects=False)
    assert home.status_code == 200

    # Logout clears session and redirects to /login
    out = anon_client.get("/logout", follow_redirects=False)
    assert out.status_code == 302
    assert out.headers["location"] == "/login"

    # After logout, / redirects to /login again
    after = anon_client.get("/", follow_redirects=False)
    assert after.status_code == 302
    assert after.headers["location"] == "/login"


def test_railway_health_endpoint_stays_public(anon_client: TestClient) -> None:
    resp = anon_client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# 2. Authenticated API & Frontend smoke tests
# ---------------------------------------------------------------------------

def test_index_serves_macedonian_frontend(auth_client: TestClient) -> None:
    resp = auth_client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert 'id="oeInput"' in resp.text
    assert 'lang="mk"' in resp.text


def test_health_endpoint(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert isinstance(data["sources"], list)
    assert data["total_sources"] >= 1


def test_sources_endpoint_lists_registered_scrapers(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/sources")
    assert resp.status_code == 200
    data = resp.json()
    ids = {s["id"] for s in data["sources"]}
    expected = {
        "proleter",
        "lprmak",
        "solid",
        "nikosan",
        "unikomerc",
        "dubrovkinja",
        "autostar",
        "benfiko",
        "autoblic",
        "megaautoparts",
        "ciak",
    }
    assert expected.issubset(ids)


def test_search_rejects_short_query(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/search", params={"oe": "a"})
    assert resp.status_code == 400


def test_proxy_image_blocks_path_traversal(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/source/proleter/proxy-image", params={"path": "/etc/passwd"})
    assert resp.status_code == 400
    resp2 = auth_client.get(
        "/api/source/proleter/proxy-image",
        params={"path": "/Content/images/../../.env"},
    )
    assert resp2.status_code == 400


def test_unknown_source_returns_404(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/source/nonexistent_site/article/123")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 3. Multi-site aggregation & fault isolation (mocked, no network)
# ---------------------------------------------------------------------------

class _FakeOkScraper(BaseScraper):
    source_id = "fake_ok"
    source_name = "Тест ОК"
    source_url = "https://example.test"
    source_color = "#10b981"

    def is_configured(self) -> bool:
        return True

    def search_by_number(self, number: str, **kwargs: Any) -> dict[str, Any]:
        items = self.tag_items(
            [
                {
                    "article_id": "101",
                    "product_id": "201",
                    "brand": "SIDEM",
                    "part_number": "37410",
                    "title": "Спона волан",
                    "price": 730.0,
                    "price_display": "730.00 ден.",
                    "in_stock": True,
                    "stock_status": "in_stock",
                    "stock_label": "На залиха",
                    "has_rabat": False,
                    "image_url": "",
                    "brand_logo_url": "",
                    "source_url": self.source_url,
                }
            ]
        )
        return {
            "query": number,
            "items": items,
            "count": 1,
            "total_items": 1,
            "pagination": {"current_page": 1, "total_pages": 1, "has_prev": False, "has_next": False},
            "filters": None,
            "elapsed_ms": 5,
        }


class _FakeFailScraper(BaseScraper):
    source_id = "fake_fail"
    source_name = "Тест Грешка"
    source_url = "https://fail.test"
    source_color = "#ef4444"

    def is_configured(self) -> bool:
        return True

    def search_by_number(self, number: str, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("Simulated upstream failure")


def test_multisite_search_isolates_failing_source(auth_client: TestClient) -> None:
    with patch("app.resolve_sources", return_value=[_FakeOkScraper(), _FakeFailScraper()]):
        resp = auth_client.get(
            "/api/search",
            params={"oe": "1J0422804A", "sources": "all", "in_stock_only": "true"},
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 1
    assert data["items"][0]["brand"] == "SIDEM"
    assert data["items"][0]["source_id"] == "fake_ok"
    statuses = {sr["source_id"]: sr["status"] for sr in data["source_results"]}
    assert statuses == {"fake_ok": "ok", "fake_fail": "error"}


# ---------------------------------------------------------------------------
# 4. Stock-availability parser regression tests
# ---------------------------------------------------------------------------

def test_partsshop_v1_detects_case_insensitive_onstock_and_outoffstock() -> None:
    html = """
    <div class="panel panel-primary available">
      <div class="panel-heading"><strong>KOLBENSCHMIDT</strong> - 50014502</div>
      <div class="article-panel" art-id="1">
        <div class="col-2"><h4 class="list-group-item-heading">Филтер</h4></div>
        <div class="col-3">
          <p class="actual_price">400.00 ден.</p>
          <img src="/Content/images/onStock25x25.png" />
        </div>
      </div>
    </div>
    <div class="panel panel-primary available">
      <div class="panel-heading"><strong>BOSCH</strong> - 99999</div>
      <div class="article-panel" art-id="2">
        <div class="col-2"><h4 class="list-group-item-heading">Филтер 2</h4></div>
        <div class="col-3">
          <img src="/Content/images/outOffStock25x25.png" />
        </div>
      </div>
    </div>
    """
    ps = PartsShopClient()
    items, _ = ps._parse_search_results(html)
    assert len(items) == 2
    assert items[0]["in_stock"] is True
    assert items[1]["in_stock"] is False


def test_autoblic_distinguishes_in_stock_from_out_of_stock_and_parses_rabat() -> None:
    html = """
    <ul class="cards cards--list" data-results="">
      <li class="card is-in-stock" data-brand="SARDES" data-stock="1" data-price="183.33">
        <div class="card__img"><img src="/media/articles/SARDES/SO1029.jpg"/></div>
        <div class="card__body">
          <button class="card__title">Филтер масло голф СО 1029</button>
          <div class="card__number">Арт. број: <span class="mono">SO1029</span></div>
          <ul class="card__criteria"><li><span>Visina [mm]:</span> 100 mm</li></ul>
          <div class="card__oe"><a class="oe-chip">VAG <span class="mono">03L 115 466</span></a></div>
        </div>
        <div class="card__buy">
          <div class="price-pair">
            <div class="price-pair__row--retail"><span class="price-pair__value">291,00 ден.</span></div>
            <div class="price-pair__row--net"><span class="price-pair__off">−37%</span><span class="price-pair__value">183,33 ден.</span></div>
          </div>
          <div class="stock stock--ok">На залиха</div>
          <form><input name="erp_code" value="06551"/></form>
        </div>
      </li>
      <li class="card is-out" data-brand="MAXGEAR" data-stock="0" data-price="195.93">
        <div class="card__body">
          <button class="card__title">Филтер масло</button>
          <div class="card__number">Арт. број: <span class="mono">260735</span></div>
        </div>
        <div class="card__buy">
          <div class="price-pair">
            <div class="price-pair__row--retail"><span class="price-pair__value">311,00 ден.</span></div>
            <div class="price-pair__row--net"><span class="price-pair__off">−37%</span><span class="price-pair__value">195,93 ден.</span></div>
          </div>
          <div class="stock stock--no">Нема на залиха</div>
          <form><input name="erp_code" value="09999"/></form>
        </div>
      </li>
    </ul>
    """
    scraper = AutoBlicScraper()
    items = scraper._parse_results(html, query="03L115562")
    assert len(items) == 2
    assert items[0]["brand"] == "SARDES" and items[0]["in_stock"] is True
    assert items[0]["price"] == 291.0 and items[0]["has_rabat"] is True
    assert items[1]["brand"] == "MAXGEAR" and items[1]["in_stock"] is False
    assert items[1]["stock_status"] == "out_of_stock"
    rabat = scraper.get_rabat_price("06551")
    assert rabat["percent_rabat"] == 37 and rabat["rabat_price"] == 183.33
    extra = scraper.get_article_extra("06551")
    assert extra["oe_numbers"] == ["03L 115 466"]
    assert extra["specifications"][0] == {"key": "Visina [mm]", "value": "100 mm"}


def test_solid_checks_exact_available_filename_not_alt_attr() -> None:
    html = """
    <table class="main">
      <tr class="item_info">
        <td class="inner_table" data-articleid="A1">
          <table>
            <tr>
              <td class="img"></td>
              <td class="brand"><span class="brand_name">RIDEX</span></td>
              <td class="code">A1</td>
              <td class="name"><span>SPONA</span></td>
              <td class="freeqty"><img src="/Content/imgs/available.png" alt="available"/></td>
              <td class="price"><span>720,00</span></td>
              <td class="order"><button class="basket" data-unit-price="720,00"></button></td>
            </tr>
          </table>
        </td>
      </tr>
      <tr class="item_info">
        <td class="inner_table" data-articleid="A2">
          <table>
            <tr>
              <td class="img"></td>
              <td class="brand"><span class="brand_name">TRW</span></td>
              <td class="code">A2</td>
              <td class="name"><span>SPONA</span></td>
              <td class="freeqty"><img src="/Content/imgs/unavailable.png" alt="available"/></td>
              <td class="price"><span>900,00</span></td>
              <td class="order"><button class="basket" data-unit-price="900,00"></button></td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
    """
    scraper = SolidScraper()
    items = scraper._parse_results(html, query_criteria="1J0422804A")
    assert len(items) == 2
    by_brand = {it["brand"]: it for it in items}
    assert by_brand["RIDEX"]["in_stock"] is True
    assert by_brand["TRW"]["in_stock"] is False


def test_partsshop_v2_parses_success_and_failure_badges() -> None:
    html = """
    <div class="products-list__item" art-id="10">
      <div class="product-card__name"><a href="/Search/ArticleDetails?BrandName=ALTE&amp;filter=78399AL">Спона</a></div>
      <div class="product__info-body">
        <div class="status-badge status-badge--style--success"><div class="status-badge__text">Залиха</div></div>
        <div class="product__price--current">668.00 ден.</div>
      </div>
    </div>
    <div class="products-list__item" art-id="11">
      <div class="product-card__name"><a href="/Search/ArticleDetails?BrandName=KND&amp;filter=123">Спона 2</a></div>
      <div class="product__info-body">
        <div class="status-badge status-badge--style--failure"><div class="status-badge__text">Нема Залиха</div></div>
        <div class="product__price--current">0.00 ден.</div>
      </div>
    </div>
    """
    scraper = PartsShopV2Scraper(
        source_id="lprmak",
        source_name="ЛПР-Мак",
        source_url="https://lprmak.partsshop.mk",
        source_color="#10b981",
        username_env="LPRMAK_USERNAME",
        password_env="LPRMAK_PASSWORD",
    )
    items, _, _ = scraper._parse_search_page(html, current_page=1)
    assert len(items) == 2
    assert items[0]["in_stock"] is True
    assert items[1]["in_stock"] is False


def test_topmotive_classifies_ciak_and_megaautoparts_stock_and_prices() -> None:
    assert TopMotiveScraper._classify_stock(".../13.gif", "Dostapno vo maticniot magacin")[0] is True
    assert TopMotiveScraper._classify_stock(".../7.gif", "Kolicina dostapna vo rok od 24 casa")[0] is True
    assert TopMotiveScraper._classify_stock(".../1.gif", "Available")[0] is True
    assert TopMotiveScraper._classify_stock(".../5.gif", "Nedefinirano")[0] is False
    assert TopMotiveScraper._classify_stock(".../2.gif", "Not Available")[0] is False
    assert TopMotiveScraper._classify_stock(".../11.png", "Article available in 3 - 4 days")[0] is False
