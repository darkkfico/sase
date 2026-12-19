"""Registry of all configured auto-parts website scrapers."""

from __future__ import annotations

from typing import Any

from scrapers.autoblic import AutoBlicScraper
from scrapers.base import BaseScraper
from scrapers.partsshop import PartsShopSiteScraper
from scrapers.partsshop_v2 import PartsShopV2Scraper
from scrapers.solid import SolidScraper
from scrapers.tetnet import TetNetScraper
from scrapers.topmotive import TopMotiveScraper

_REGISTRY: dict[str, BaseScraper] | None = None


def _build_registry() -> dict[str, BaseScraper]:
    scrapers: list[BaseScraper] = [
        PartsShopSiteScraper(
            source_id="proleter",
            source_name="Пролетер АС",
            source_url="https://proleter.partsshop.mk",
            source_color="#3b82f6",
            username_env="PARTSSHOP_USERNAME",
            password_env="PARTSSHOP_PASSWORD",
        ),
        PartsShopV2Scraper(
            source_id="lprmak",
            source_name="ЛПР-Мак",
            source_url="https://lprmak.partsshop.mk",
            source_color="#10b981",
            username_env="LPRMAK_USERNAME",
            password_env="LPRMAK_PASSWORD",
        ),
        SolidScraper(),
        PartsShopV2Scraper(
            source_id="nikosan",
            source_name="Никосан",
            source_url="https://nikosan.partsshop.mk",
            source_color="#f59e0b",
            username_env="NIKOSAN_USERNAME",
            password_env="NIKOSAN_PASSWORD",
        ),
        PartsShopSiteScraper(
            source_id="unikomerc",
            source_name="Уникомерц",
            source_url="https://unikomerc.partsshop.mk",
            source_color="#8b5cf6",
            username_env="UNIKOMERC_USERNAME",
            password_env="UNIKOMERC_PASSWORD",
        ),
        PartsShopSiteScraper(
            source_id="dubrovkinja",
            source_name="Дубровкиња",
            source_url="https://dubrovkinja.partsshop.mk",
            source_color="#ec4899",
            username_env="DUBROVKINJA_USERNAME",
            password_env="DUBROVKINJA_PASSWORD",
        ),
        TetNetScraper(
            source_id="autostar",
            source_name="АутоСтар",
            source_url="https://www.autostar.mk",
            api_base="https://vps.autostar.mk:3020",
            source_color="#06b6d4",
            username_env="AUTOSTAR_USERNAME",
            password_env="AUTOSTAR_PASSWORD",
        ),
        TetNetScraper(
            source_id="benfiko",
            source_name="Бенфико",
            source_url="https://www.benfiko.mk",
            api_base="https://vps.benfiko.mk:3020",
            source_color="#84cc16",
            username_env="BENFIKO_USERNAME",
            password_env="BENFIKO_PASSWORD",
        ),
        AutoBlicScraper(),
        TopMotiveScraper(
            source_id="megaautoparts",
            source_name="Мега Ауто Партс",
            default_login_url="https://web1.carparts-cat.com/Login.aspx?11=70&14=25&12=1003",
            source_color="#0ea5e9",
            login_url_env="MEGAAUTOPARTS_LOGIN_URL",
            username_env="MEGAAUTOPARTS_USERNAME",
            password_env="MEGAAUTOPARTS_PASSWORD",
            erp_batch_size=5,
            max_erp_items=25,
        ),
        TopMotiveScraper(
            source_id="ciak",
            source_name="Ц.И.А.К.",
            default_login_url="https://web1.carparts-cat.com/Login.aspx?11=328&14=25",
            source_color="#eab308",
            login_url_env="CIAK_LOGIN_URL",
            username_env="CIAK_USERNAME",
            password_env="CIAK_PASSWORD",
            erp_batch_size=5,
            max_erp_items=25,
        ),
    ]
    return {s.source_id: s for s in scrapers}


def get_registry() -> dict[str, BaseScraper]:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = _build_registry()
    return _REGISTRY


def get_source(source_id: str) -> BaseScraper | None:
    return get_registry().get(source_id)


def list_sources() -> list[dict[str, Any]]:
    return [s.metadata() for s in get_registry().values()]


def resolve_sources(sources_param: str | None) -> list[BaseScraper]:
    """Resolve a comma-separated `sources` query param into scraper instances."""
    registry = get_registry()
    if not sources_param or sources_param.strip().lower() in ("", "all"):
        configured = [s for s in registry.values() if s.is_configured()]
        return configured or list(registry.values())

    selected: list[BaseScraper] = []
    seen: set[str] = set()
    for raw_id in sources_param.split(","):
        sid = raw_id.strip().lower()
        if sid in registry and sid not in seen:
            seen.add(sid)
            selected.append(registry[sid])
    return selected
