"""Template for adding a new auto-parts website scraper.

Steps to add a new website:
1. Copy this file to `scrapers/<site_name>.py` and rename the class.
2. Add credentials (if needed) to `.env` and `.env.example`.
3. Implement `is_configured()` and `search_by_number()` returning items with:
   - article_id, product_id, brand, part_number, title
   - price (float | None), price_display (str)
   - in_stock (bool), stock_status ("in_stock"|"out_of_stock"|"unavailable"), stock_label (str)
   - has_rabat (bool), image_url (str), brand_logo_url (str), source_url (str)
4. Register an instance in `scrapers/__init__.py` inside `_build_registry()`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from scrapers.base import BaseScraper

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


class ExampleSupplierScraper(BaseScraper):
    source_id = "example_supplier"
    source_name = "Пример Добавувач"
    source_url = "https://example.com"
    source_color = "#10b981"
    supports_rabat = False
    supports_details = False
    supports_filters = False

    def is_configured(self) -> bool:
        load_dotenv(ENV_PATH)
        return bool(os.getenv("EXAMPLE_USERNAME") and os.getenv("EXAMPLE_PASSWORD"))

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
        # Implement HTTP login + search + HTML/JSON parsing here, then call self.tag_items(items)
        items: list[dict[str, Any]] = []
        return {
            "query": number.strip(),
            "article_kind": article_kind,
            "similar": similar,
            "in_stock_only": in_stock_only,
            "items": self.tag_items(items),
            "count": len(items),
            "total_items": len(items),
            "pagination": {
                "current_page": page,
                "total_pages": 1 if items else 0,
                "has_prev": False,
                "has_next": False,
            },
            "filters": {"suppliers": [], "parts": []} if include_filters else None,
            "elapsed_ms": 0,
        }
