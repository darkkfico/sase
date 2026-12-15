"""Solid Auto Parts scraper (https://www.solid.com.mk/)."""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from scrapers.base import BaseScraper, ScraperAuthError, ScraperRateLimitError

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


class SolidScraper(BaseScraper):
    source_id = "solid"
    source_name = "Солид"
    source_url = "https://www.solid.com.mk"
    source_color = "#ef4444"
    supports_rabat = False
    supports_details = True
    supports_filters = False

    def __init__(self, timeout: float = 25.0) -> None:
        self.timeout = timeout
        self._lock = threading.RLock()
        self._logged_in = False
        self._search_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._specs_cache: dict[str, list[dict[str, str]]] = {}
        self._session = self._build_session()

    @staticmethod
    def _build_session() -> requests.Session:
        session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.8,
            status_forcelist=(500, 502, 503, 504),
            allowed_methods=("GET", "POST"),
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "mk,en-US;q=0.9,en;q=0.8",
            }
        )
        return session

    @staticmethod
    def _read_creds() -> tuple[str, str]:
        load_dotenv(ENV_PATH, override=True)
        return (
            os.getenv("SOLID_USERNAME", "").strip(),
            os.getenv("SOLID_PASSWORD", "").strip(),
        )

    def is_configured(self) -> bool:
        user, pwd = self._read_creds()
        return bool(user and pwd)

    @staticmethod
    def _looks_like_login(resp: requests.Response) -> bool:
        return "/Account/LogOn" in resp.url or 'action="/Account/LogOn"' in resp.text

    def _login(self) -> None:
        user, pwd = self._read_creds()
        if not user or not pwd:
            raise ScraperAuthError("Недостасуваат SOLID_USERNAME / SOLID_PASSWORD во .env.")

        self._session.cookies.clear()
        self._logged_in = False

        login_url = f"{self.source_url}/Account/LogOn"
        self._session.get(login_url + "/", timeout=self.timeout)
        resp = self._session.post(
            login_url,
            data={"UserName": user, "Password": pwd},
            headers={"Referer": login_url + "/"},
            allow_redirects=True,
            timeout=self.timeout,
        )
        if resp.status_code == 429:
            raise ScraperRateLimitError("Премногу барања кон solid.com.mk.")
        resp.raise_for_status()
        if self._looks_like_login(resp):
            raise ScraperAuthError("Најавата на solid.com.mk не успеа.")
        self._logged_in = True

    def _auth_get(self, path: str, **kwargs: Any) -> requests.Response:
        with self._lock:
            if not self._logged_in or ".ASPXAUTH" not in self._session.cookies:
                self._login()
            url = urljoin(self.source_url + "/", path)
            kwargs.setdefault("timeout", self.timeout)
            resp = self._session.get(url, **kwargs)
            if resp.status_code == 429:
                raise ScraperRateLimitError("Премногу барања кон solid.com.mk.")
            resp.raise_for_status()
            if self._looks_like_login(resp):
                self._login()
                resp = self._session.get(url, **kwargs)
                resp.raise_for_status()
            return resp

    @staticmethod
    def _parse_price(raw: str | None) -> float | None:
        if not raw:
            return None
        cleaned = re.sub(r"[^\d.,]", "", raw).replace(",", ".")
        if cleaned.count(".") > 1:
            parts = cleaned.split(".")
            cleaned = "".join(parts[:-1]) + "." + parts[-1]
        try:
            return float(cleaned)
        except ValueError:
            return None

    @staticmethod
    def _parse_specs(raw: str) -> list[dict[str, str]]:
        specs: list[dict[str, str]] = []
        for chunk in [c.strip() for c in raw.split(",") if c.strip()]:
            if ":" in chunk:
                k, v = chunk.split(":", 1)
                k = k.strip()
                v = v.strip()
                if v:
                    specs.append({"key": k or "Инфо", "value": v})
            else:
                specs.append({"key": "Инфо", "value": chunk})
        return specs

    def _parse_results(self, html: str, query_criteria: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        items: list[dict[str, Any]] = []
        search_url = f"{self.source_url}/Catalog/DirectSearchNoTecDoc?Criteria={quote(query_criteria)}"

        for row in soup.select("tr.item_info"):
            inner_td = row.select_one("td.inner_table")
            article_id = (
                (inner_td.get("data-articleid") or inner_td.get("data-monetaid") or "").strip()
                if inner_td
                else ""
            )

            brand_el = row.select_one("td.brand .brand_name")
            brand = brand_el.get_text(" ", strip=True) if brand_el else ""

            brand_logo_el = row.select_one("td.brand > img")
            brand_logo_url = ""
            if brand_logo_el and brand_logo_el.get("src"):
                src = brand_logo_el["src"].strip()
                brand_logo_url = src if src.startswith(("http", "data:")) else urljoin(self.source_url + "/", src)

            code_td = row.select_one("td.code")
            part_number = article_id
            if code_td:
                # Extract direct text before any child <a> ("Заменливи")
                first_text = "".join(
                    t.strip() for t in code_td.find_all(string=True, recursive=False) if t.strip()
                )
                if first_text:
                    part_number = first_text

            name_el = row.select_one("td.name span")
            short_name = name_el.get_text(" ", strip=True) if name_el else ""
            buy_btn = row.select_one("button.basket")
            btn_name = (buy_btn.get("data-name") or "").strip() if buy_btn else ""
            if short_name and btn_name and short_name.lower() != btn_name.lower():
                title = f"{short_name} — {btn_name}"
            else:
                title = short_name or btn_name or f"{brand} {part_number}".strip()

            img_el = row.select_one("td.img img")
            image_url = ""
            if img_el and img_el.get("src"):
                src = img_el["src"].strip()
                image_url = src if src.startswith(("http", "data:")) else urljoin(self.source_url + "/", src)

            # Stock status (Note: Solid's unavailable.png has alt="available", so check exact filename!)
            qty_img = row.select_one("td.freeqty img")
            qty_src = (qty_img.get("src") or "").strip().lower() if qty_img else ""
            qty_filename = qty_src.rsplit("/", 1)[-1].split("?", 1)[0]
            if qty_filename == "available.png":
                in_stock = True
                stock_status = "in_stock"
                stock_label = "На залиха"
            else:
                in_stock = False
                stock_status = "out_of_stock"
                stock_label = "Нема на залиха"

            # Price
            raw_price = (buy_btn.get("data-unit-price") or "").strip() if buy_btn else ""
            if not raw_price:
                price_td = row.select_one("td.price span")
                if price_td:
                    raw_price = price_td.get_text(" ", strip=True).split(" ")[0]
            price_val = self._parse_price(raw_price)
            price_display = f"{price_val:.2f} ден." if price_val is not None else "—"

            # Inline specifications
            desc_td = row.select_one("td.description")
            if desc_td and article_id:
                desc_text = desc_td.get_text(" ", strip=True)
                if desc_text:
                    self._specs_cache[article_id] = self._parse_specs(desc_text)

            items.append(
                {
                    "article_id": article_id,
                    "product_id": article_id,
                    "brand": brand,
                    "part_number": part_number,
                    "title": title,
                    "price": price_val,
                    "price_display": price_display,
                    "in_stock": in_stock,
                    "stock_status": stock_status,
                    "stock_label": stock_label,
                    "has_rabat": False,
                    "image_url": image_url,
                    "brand_logo_url": brand_logo_url,
                    "source_url": search_url,
                }
            )

        # Sort in-stock first, then by lowest price
        items.sort(
            key=lambda it: (
                0 if it["in_stock"] else 1,
                it["price"] if it["price"] is not None else float("inf"),
            )
        )
        return self.tag_items(items)

    def _fetch_all_items(self, number: str, cache_ttl: float = 120.0) -> list[dict[str, Any]]:
        compact = re.sub(r"\s+", "", number.strip())
        cache_key = compact.lower()
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]

        resp = self._auth_get("/Catalog/DirectSearchNoTecDoc", params={"Criteria": compact})
        items = self._parse_results(resp.text, compact)
        if not items and compact != number.strip():
            resp2 = self._auth_get("/Catalog/DirectSearchNoTecDoc", params={"Criteria": number.strip()})
            items = self._parse_results(resp2.text, number.strip())

        self._search_cache[cache_key] = (now, items)
        return items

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
        cleaned = number.strip()
        if not cleaned:
            raise ValueError("Бројот за пребарување не може да биде празен.")

        t0 = time.monotonic()
        all_items = self._fetch_all_items(cleaned)
        filtered = [it for it in all_items if it["in_stock"]] if in_stock_only else all_items

        total_items = len(filtered)
        total_pages = (total_items + page_size - 1) // page_size if total_items else 0
        req_page = max(1, int(page))
        current_page = min(req_page, total_pages) if total_pages else 1
        start = (current_page - 1) * page_size
        page_items = [dict(it) for it in filtered[start : start + page_size]]

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "query": cleaned,
            "article_kind": article_kind,
            "similar": similar,
            "in_stock_only": in_stock_only,
            "items": page_items,
            "count": len(page_items),
            "total_items": total_items,
            "pagination": {
                "current_page": current_page,
                "total_pages": total_pages,
                "has_prev": current_page > 1,
                "has_next": current_page < total_pages,
            },
            "filters": None,
            "elapsed_ms": elapsed_ms,
        }

    def get_article_extra(self, article_id: str) -> dict[str, Any]:
        specs = self._specs_cache.get(str(article_id), [])
        return {
            "article_id": str(article_id),
            "specifications": specs,
            "specifications_raw": "; ".join(f"{s['key']}: {s['value']}" for s in specs),
            "oe_numbers": [],
        }
