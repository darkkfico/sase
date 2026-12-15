"""Base interface and shared models for auto-parts website scrapers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class ScraperError(RuntimeError):
    """Base error for scraper failures."""


class ScraperAuthError(ScraperError):
    """Raised when login/authentication fails for a source website."""


class ScraperRateLimitError(ScraperError):
    """Raised when a source website returns HTTP 429."""


class BaseScraper(ABC):
    """Abstract base class that every website scraper implements."""

    source_id: str = ""
    source_name: str = ""
    source_url: str = ""
    source_color: str = "#3b82f6"
    supports_rabat: bool = False
    supports_details: bool = False
    supports_filters: bool = False

    def metadata(self) -> dict[str, Any]:
        return {
            "id": self.source_id,
            "name": self.source_name,
            "url": self.source_url,
            "color": self.source_color,
            "configured": self.is_configured(),
            "supports_rabat": self.supports_rabat,
            "supports_details": self.supports_details,
            "supports_filters": self.supports_filters,
        }

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if this scraper has the credentials/config needed to run."""

    @abstractmethod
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
        """Search parts by OE or any part number and return standardized dict."""

    def get_article_extra(self, article_id: str) -> dict[str, Any]:
        """Optional: fetch technical specs & cross-reference OE numbers."""
        return {
            "article_id": str(article_id),
            "specifications": [],
            "specifications_raw": "",
            "oe_numbers": [],
        }

    def get_rabat_price(self, product_id: str) -> dict[str, Any]:
        """Optional: fetch discounted customer price."""
        return {
            "product_id": str(product_id),
            "status": False,
            "percent_rabat": None,
            "regular_price": None,
            "rabat_price": None,
            "rabat_price_display": None,
        }

    def fetch_image(self, path: str) -> tuple[bytes, str]:
        """Optional: proxy an authenticated image asset."""
        raise NotImplementedError(f"{self.source_id} does not support image proxying.")

    def tag_items(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Attach standard source metadata to every scraped item."""
        tagged: list[dict[str, Any]] = []
        for item in items:
            copy = dict(item)
            copy["source_id"] = self.source_id
            copy["source_name"] = self.source_name
            copy["source_color"] = self.source_color
            tagged.append(copy)
        return tagged
