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


def test_autoblic_distinguishes_avail_tick_from_noavail_cross() -> None:
    html = """
    <table class="tdlist">
      <tr class="cols">
        <td class="tdbrand"><a class="b">SARDES</a><div>SO1029</div></td>
        <td><img src="/autoparts/templates/partslist/default/images/no-photo.png"/></td>
        <td><b>Филтер за масло</b></td>
        <td><a class="popup" href="/autoparts/props.php?of=111"></a></td>
        <td>
          <table class="listprice">
            <tr class="trow tgreen">
              <td class="avail"><img src="/autoparts/media/images/avail.png"/></td>
              <td class="cost">291.00</td>
              <td class="tocart"><input class="qty-input" max="62"/></td>
            </tr>
          </table>
        </td>
      </tr>
      <tr class="cols">
        <td class="tdbrand"><a class="b">MAXGEAR</a><div>260735</div></td>
        <td><img src="/autoparts/templates/partslist/default/images/no-photo.png"/></td>
        <td><b>Филтер за масло</b></td>
        <td><a class="popup" href="/autoparts/props.php?of=222"></a></td>
        <td>
          <table class="listprice">
            <tr class="trow tgreen">
              <td class="avail"><img src="/autoparts/media/images/noavail.png"/></td>
              <td class="cost">311.00</td>
              <td class="tocart"></td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
    """
    scraper = AutoBlicScraper()
    items, _ = scraper._parse_page(html, art_clean="03L115562", current_page=1)
    assert len(items) == 2
    assert items[0]["brand"] == "SARDES" and items[0]["in_stock"] is True
    assert items[0]["stock_label"] == "На залиха (62)"
    assert items[1]["brand"] == "MAXGEAR" and items[1]["in_stock"] is False
    assert items[1]["stock_status"] == "out_of_stock"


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
