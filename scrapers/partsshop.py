"""Reusable scraper for all *.partsshop.mk (Maksima Soft ASP.NET MVC) websites."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

from dotenv import load_dotenv

from scrapers.base import BaseScraper, ScraperAuthError, ScraperRateLimitError
from script import LoginError, PartsShopClient, RateLimitError

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


class PartsShopSiteScraper(BaseScraper):
    """Generic adapter for any supplier hosted on *.partsshop.mk."""

    supports_rabat = True
    supports_details = True
    supports_filters = True

    def __init__(
        self,
        *,
        source_id: str,
        source_name: str,
        source_url: str,
        source_color: str,
        username_env: str,
        password_env: str,
    ) -> None:
        self.source_id = source_id
        self.source_name = source_name
        self.source_url = source_url.rstrip("/")
        self.source_color = source_color
        self.username_env = username_env
        self.password_env = password_env
        self._client: PartsShopClient | None = None

    def _read_creds(self) -> tuple[str, str]:
        load_dotenv(ENV_PATH, override=True)
        user = os.getenv(self.username_env, "").strip()
        pwd = os.getenv(self.password_env, "").strip()
        return user, pwd

    def is_configured(self) -> bool:
        user, pwd = self._read_creds()
        return bool(user and pwd)

    def _get_client(self) -> PartsShopClient:
        if self._client is None:
            user, pwd = self._read_creds()
            if not user or not pwd:
                raise ScraperAuthError(
                    f"Недостасуваат {self.username_env} / {self.password_env} во .env."
                )
            self._client = PartsShopClient(
                username=user,
                password=pwd,
                base_url=self.source_url,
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
