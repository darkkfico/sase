"""Proleter AS scraper adapter (https://proleter.partsshop.mk/)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

from dotenv import load_dotenv

from scrapers.base import BaseScraper, ScraperAuthError, ScraperRateLimitError
from script import LoginError, PartsShopClient, RateLimitError

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


class ProleterScraper(BaseScraper):
    source_id = "proleter"
    source_name = "Пролетер АС"
    source_url = "https://proleter.partsshop.mk"
    source_color = "#3b82f6"
    supports_rabat = True
    supports_details = True
    supports_filters = True

    def __init__(self) -> None:
        self._client: PartsShopClient | None = None

    @staticmethod
    def _read_creds() -> tuple[str, str]:
        load_dotenv(ENV_PATH)
        user = os.getenv("PARTSSHOP_USERNAME", "").strip()
        pwd = os.getenv("PARTSSHOP_PASSWORD", "").strip()
        return user, pwd

    def is_configured(self) -> bool:
        user, pwd = self._read_creds()
        return bool(user and pwd)

    def _get_client(self) -> PartsShopClient:
        if self._client is None:
            user, pwd = self._read_creds()
            if not user or not pwd:
                raise ScraperAuthError(
                    "Недостасуваат PARTSSHOP_USERNAME / PARTSSHOP_PASSWORD во .env."
                )
            self._client = PartsShopClient(
                username=user,
                password=pwd,
                delay_seconds=0.2,
                timeout=25.0,
            )
        return self._client

    def search_by_number(
        self,
        number: str,
        article_kind: str = "3",
        page: int = 1,
        supplier_id: str = "",
        part_id: str = "",
        similar: bool = False,
        include_filters: bool = False,
        in_stock_only: bool = False,
        page_size: int = 10,
    ) -> dict[str, Any]:
        try:
            res = self._get_client().search_by_number(
                number=number,
                article_kind=article_kind,
                page=page,
                supplier_id=supplier_id,
                part_id=part_id,
                similar=similar,
                include_filters=include_filters,
                in_stock_only=in_stock_only,
                page_size=page_size,
            )
        except LoginError as exc:
            raise ScraperAuthError(str(exc)) from exc
        except RateLimitError as exc:
            raise ScraperRateLimitError(str(exc)) from exc

        items = self.tag_items(res["items"])
        for item in items:
            logo_path = item.get("brand_logo_path") or ""
            if logo_path.startswith("/Content/images/"):
                item["brand_logo_url"] = (
                    f"/api/source/{self.source_id}/proxy-image?path={quote(logo_path)}"
                )
            else:
                item["brand_logo_url"] = ""
        res["items"] = items
        return res

    def get_article_extra(self, article_id: str) -> dict[str, Any]:
        try:
            return self._get_client().get_article_extra(article_id)
        except LoginError as exc:
            raise ScraperAuthError(str(exc)) from exc
        except RateLimitError as exc:
            raise ScraperRateLimitError(str(exc)) from exc

    def get_rabat_price(self, product_id: str) -> dict[str, Any]:
        try:
            return self._get_client().get_rabat_price(product_id)
        except LoginError as exc:
            raise ScraperAuthError(str(exc)) from exc
        except RateLimitError as exc:
            raise ScraperRateLimitError(str(exc)) from exc

    def fetch_image(self, path: str) -> tuple[bytes, str]:
        try:
            return self._get_client().fetch_image(path)
        except LoginError as exc:
            raise ScraperAuthError(str(exc)) from exc
        except RateLimitError as exc:
            raise ScraperRateLimitError(str(exc)) from exc
