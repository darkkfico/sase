"""AutoBlic Catalog scraper (https://katalog.autoblic.mk/ — Laravel)."""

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


class AutoBlicScraper(BaseScraper):
    source_id = "autoblic"
    source_name = "АутоБлиц"
    source_url = "https://katalog.autoblic.mk"
    source_color = "#f97316"
    supports_rabat = True
    supports_details = True
    supports_filters = False

    def __init__(self, delay_seconds: float = 0.2, timeout: float = 25.0) -> None:
        self.delay_seconds = delay_seconds
        self.timeout = timeout
        self._lock = threading.RLock()
        self._last_ts = 0.0
        self._logged_in = False
        self._search_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._rabat_cache: dict[str, dict[str, Any]] = {}
        self._extra_cache: dict[str, dict[str, Any]] = {}
        self._session = self._build_session()

    @staticmethod
    def _build_session() -> requests.Session:
        session = requests.Session()
        retry = Retry(
            total=2,
            backoff_factor=0.6,
            status_forcelist=(502, 503, 504),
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
        if ENV_PATH.exists():
            load_dotenv(ENV_PATH, override=True)
        user = os.getenv("AUTOBLIC_USERNAME", "").strip().strip("'\"")
        pwd = os.getenv("AUTOBLIC_PASSWORD", "").strip().strip("'\"")
        return user, pwd

    def is_configured(self) -> bool:
        user, pwd = self._read_creds()
        return bool(user and pwd)

    def _throttle(self) -> None:
        if self.delay_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_ts
        if elapsed < self.delay_seconds:
            time.sleep(self.delay_seconds - elapsed)
        self._last_ts = time.monotonic()

    @staticmethod
    def _looks_like_login(resp: requests.Response) -> bool:
        return "/login" in resp.url or 'action="https://katalog.autoblic.mk/login"' in resp.text

    def _login(self) -> None:
        user, pwd = self._read_creds()
        if not user or not pwd:
            raise ScraperAuthError("Недостасуваат AUTOBLIC_USERNAME / AUTOBLIC_PASSWORD во .env.")

        self._session.cookies.clear()
        self._logged_in = False

        login_url = f"{self.source_url}/login"
        self._throttle()
        r0 = self._session.get(login_url, timeout=self.timeout)
        r0.raise_for_status()

        soup0 = BeautifulSoup(r0.text, "lxml")
        token_el = soup0.find("input", {"name": "_token"})
        if not token_el or not token_el.get("value"):
            meta_csrf = soup0.find("meta", {"name": "csrf-token"})
            csrf_token = meta_csrf.get("content", "") if meta_csrf else ""
        else:
            csrf_token = token_el["value"]

        self._throttle()
        resp = self._session.post(
            login_url,
            data={
                "_token": csrf_token,
                "username": user,
                "password": pwd,
                "remember": "1",
            },
            headers={
                "Referer": login_url,
                "Origin": self.source_url,
            },
            allow_redirects=True,
            timeout=self.timeout,
        )
        if resp.status_code == 429:
            raise ScraperRateLimitError("Премногу барања кон katalog.autoblic.mk.")
        if resp.status_code == 419:
            raise ScraperAuthError("Истечен CSRF токен (419) на katalog.autoblic.mk.")
        resp.raise_for_status()
        if self._looks_like_login(resp):
            err_soup = BeautifulSoup(resp.text, "lxml")
            errs = [
                el.get_text(" ", strip=True)
                for el in err_soup.select(".alert, .error, .invalid-feedback, [role='alert']")
                if el.get_text(strip=True)
            ]
            detail = f" ({'; '.join(errs)})" if errs else ""
            raise ScraperAuthError(f"Најавата на katalog.autoblic.mk не успеа{detail}.")
        self._logged_in = True

    def _auth_get(self, path: str, **kwargs: Any) -> requests.Response:
        with self._lock:
            if not self._logged_in or "autoblic-session" not in self._session.cookies:
                self._login()
            self._throttle()
            url = urljoin(self.source_url + "/", path)
            kwargs.setdefault("timeout", self.timeout)
            resp = self._session.get(url, **kwargs)
            if resp.status_code == 429:
                raise ScraperRateLimitError("Премногу барања кон katalog.autoblic.mk.")
            resp.raise_for_status()
            if self._looks_like_login(resp):
                self._login()
                self._throttle()
                resp = self._session.get(url, **kwargs)
                resp.raise_for_status()
            return resp

    @staticmethod
    def _parse_price(raw: str | None) -> float | None:
        if not raw:
            return None
        cleaned = re.sub(r"[^\d.,]", "", raw).strip(".,")
        if not cleaned:
            return None
        # Handle Macedonian/European formatting: "1.230,50" -> "1230.50"
        if "," in cleaned and "." in cleaned:
            if cleaned.rfind(",") > cleaned.rfind("."):
                cleaned = cleaned.replace(".", "").replace(",", ".")
            else:
                cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            cleaned = cleaned.replace(",", ".")
        try:
            val = float(cleaned)
            return val if val > 0 else None
        except ValueError:
            return None

    def _parse_results(self, html: str, query: str) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        items: list[dict[str, Any]] = []
        search_url = f"{self.source_url}?q={quote(query)}"

        for card in soup.select("ul[data-results] li.card, li.card[data-brand]"):
            brand = (card.get("data-brand") or "").strip()
            if not brand:
                b_el = card.select_one(".card__brand")
                brand = b_el.get_text(" ", strip=True) if b_el else ""

            erp_input = card.select_one('input[name="erp_code"]')
            erp_code = (erp_input.get("value") or "").strip() if erp_input else ""

            num_el = card.select_one(".card__number .mono")
            part_number = num_el.get_text(" ", strip=True) if num_el else erp_code
            article_id = erp_code or re.sub(r"[^A-Za-z0-9_-]+", "", f"{brand}_{part_number}")

            title_el = card.select_one(".card__title")
            title = title_el.get_text(" ", strip=True) if title_el else f"{brand} {part_number}".strip()

            img_el = card.select_one(".card__img img")
            image_url = ""
            if img_el and img_el.get("src"):
                image_url = urljoin(self.source_url + "/", img_el["src"].strip())

            # Stock status: data-stock="1" / class "is-in-stock" / .stock--ok
            data_stock = (card.get("data-stock") or "").strip()
            card_classes = set(card.get("class") or [])
            stock_ok_el = card.select_one(".stock--ok")
            stock_el = card.select_one(".stock")
            stock_text = stock_el.get_text(" ", strip=True) if stock_el else ""

            if data_stock == "1" or "is-in-stock" in card_classes or stock_ok_el is not None:
                in_stock = True
                stock_status = "in_stock"
                stock_label = stock_text or "На залиха"
            else:
                in_stock = False
                stock_status = "out_of_stock"
                stock_label = stock_text or "Нема на залиха"

            # Prices: retail (regular) + net (customer rabat price)
            retail_el = card.select_one(".price-pair__row--retail .price-pair__value")
            net_el = card.select_one(".price-pair__row--net .price-pair__value")
            off_el = card.select_one(".price-pair__off")

            retail_price = self._parse_price(retail_el.get_text(" ", strip=True) if retail_el else "")
            net_price = self._parse_price(net_el.get_text(" ", strip=True) if net_el else card.get("data-price"))
            regular_price = retail_price or net_price

            has_rabat = bool(
                article_id
                and regular_price is not None
                and net_price is not None
                and net_price < regular_price
            )
            if has_rabat and regular_price and net_price:
                pct: int | None = None
                if off_el:
                    m = re.search(r"(\d+)", off_el.get_text(" ", strip=True))
                    if m:
                        pct = int(m.group(1))
                if pct is None:
                    pct = round((1.0 - (net_price / regular_price)) * 100)
                self._rabat_cache[article_id] = {
                    "product_id": article_id,
                    "status": True,
                    "percent_rabat": pct,
                    "regular_price": regular_price,
                    "rabat_price": net_price,
                    "rabat_price_display": f"{net_price:.2f} ден.",
                }

            # Inline specifications & OE numbers
            specs: list[dict[str, str]] = []
            for li in card.select("ul.card__criteria li"):
                k_el = li.find("span")
                if k_el:
                    k = k_el.get_text(" ", strip=True).rstrip(":").strip()
                    full_txt = li.get_text(" ", strip=True)
                    v = full_txt[len(k_el.get_text(" ", strip=True)) :].strip()
                    if k or v:
                        specs.append({"key": k or "Инфо", "value": v})
                else:
                    txt = li.get_text(" ", strip=True)
                    if txt:
                        specs.append({"key": "Инфо", "value": txt})

            oe_numbers: list[str] = []
            seen_oe: set[str] = set()
            for a in card.select(".card__oe a.oe-chip"):
                mono = a.select_one(".mono")
                val = (mono.get_text(" ", strip=True) if mono else a.get_text(" ", strip=True)).strip()
                if val and any(ch.isdigit() for ch in val) and val not in seen_oe:
                    seen_oe.add(val)
                    oe_numbers.append(val)

            if article_id:
                self._extra_cache[article_id] = {
                    "article_id": article_id,
                    "specifications": specs,
                    "specifications_raw": "; ".join(f"{s['key']}: {s['value']}" for s in specs),
                    "oe_numbers": oe_numbers,
                }

            items.append(
                {
                    "article_id": article_id,
                    "product_id": article_id,
                    "brand": brand,
                    "part_number": part_number,
                    "title": title,
                    "price": regular_price,
                    "price_display": f"{regular_price:.2f} ден." if regular_price is not None else "—",
                    "in_stock": in_stock,
                    "stock_status": stock_status,
                    "stock_label": stock_label,
                    "has_rabat": has_rabat,
                    "image_url": image_url,
                    "brand_logo_url": "",
                    "source_url": search_url,
                }
            )

        items.sort(
            key=lambda it: (
                0 if it["in_stock"] else 1,
                it["price"] if it["price"] is not None else float("inf"),
            )
        )
        return self.tag_items(items)

    def _fetch_all_items(self, number: str, cache_ttl: float = 120.0) -> list[dict[str, Any]]:
        cleaned = number.strip()
        compact = re.sub(r"\s+", "", cleaned)
        cache_key = compact.lower()
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]

        resp = self._auth_get("/", params={"q": compact})
        items = self._parse_results(resp.text, compact)
        if not items and compact != cleaned:
            resp2 = self._auth_get("/", params={"q": cleaned})
            items = self._parse_results(resp2.text, cleaned)

        self._search_cache[cache_key] = (now, items)
        return items

    def search_by_number(
        self,
        number: str,
        article_kind: str = "0",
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
        return self._extra_cache.get(
            str(article_id),
            {
                "article_id": str(article_id),
                "specifications": [],
                "specifications_raw": "",
                "oe_numbers": [],
            },
        )

    def get_rabat_price(self, product_id: str) -> dict[str, Any]:
        cached = self._rabat_cache.get(str(product_id))
        if cached:
            return cached
        return {
            "product_id": str(product_id),
            "status": False,
            "percent_rabat": None,
            "regular_price": None,
            "rabat_price": None,
            "rabat_price_display": None,
        }
