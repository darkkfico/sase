"""AutoBlic Shop scraper (http://autoblicshop.mk/ — WordPress + TecDoc Module)."""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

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
    source_url = "http://autoblicshop.mk"
    source_color = "#f97316"
    supports_rabat = False
    supports_details = False
    supports_filters = False

    def __init__(self, delay_seconds: float = 0.2, timeout: float = 25.0) -> None:
        self.delay_seconds = delay_seconds
        self.timeout = timeout
        self._lock = threading.RLock()
        self._last_ts = 0.0
        self._logged_in = False
        self._in_stock_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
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
        session.mount("http://", adapter)
        session.mount("https://", adapter)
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
            os.getenv("AUTOBLIC_USERNAME", "").strip(),
            os.getenv("AUTOBLIC_PASSWORD", "").strip(),
        )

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
        return "wp-login.php" in resp.url or 'id="loginform"' in resp.text

    def _login(self) -> None:
        user, pwd = self._read_creds()
        if not user or not pwd:
            raise ScraperAuthError("Недостасуваат AUTOBLIC_USERNAME / AUTOBLIC_PASSWORD во .env.")

        self._session.cookies.clear()
        self._logged_in = False

        login_url = f"{self.source_url}/wp-login.php"
        self._throttle()
        self._session.get(login_url, timeout=self.timeout)

        self._throttle()
        resp = self._session.post(
            login_url,
            data={
                "log": user,
                "pwd": pwd,
                "wp-submit": "Најави се",
                "redirect_to": f"{self.source_url}/",
                "testcookie": "1",
            },
            headers={"Referer": login_url},
            allow_redirects=True,
            timeout=self.timeout,
        )
        if resp.status_code == 429:
            raise ScraperRateLimitError("Премногу барања кон autoblicshop.mk.")
        resp.raise_for_status()
        if self._looks_like_login(resp):
            raise ScraperAuthError("Најавата на autoblicshop.mk не успеа.")
        self._logged_in = True

    def _auth_get(self, path: str) -> requests.Response:
        with self._lock:
            has_wp_cookie = any("wordpress_logged_in" in k for k in self._session.cookies.keys())
            if not self._logged_in or not has_wp_cookie:
                self._login()
            self._throttle()
            url = urljoin(self.source_url + "/", path)
            resp = self._session.get(url, timeout=self.timeout)
            if resp.status_code == 429:
                raise ScraperRateLimitError("Премногу барања кон autoblicshop.mk.")
            resp.raise_for_status()
            if self._looks_like_login(resp):
                self._login()
                self._throttle()
                resp = self._session.get(url, timeout=self.timeout)
                resp.raise_for_status()
            return resp

    @staticmethod
    def _clean_art(number: str) -> str:
        cleaned = number.strip().replace("-", "")
        return re.sub(r"[^a-zA-Z0-9.]+", "", cleaned)

    @staticmethod
    def _parse_price(raw: str | None) -> float | None:
        if not raw:
            return None
        cleaned = re.sub(r"[^\d.,]", "", raw).replace(",", ".")
        if cleaned.count(".") > 1:
            parts = cleaned.split(".")
            cleaned = "".join(parts[:-1]) + "." + parts[-1]
        try:
            val = float(cleaned)
            return val if val > 0 else None
        except ValueError:
            return None

    def _parse_page(self, html: str, art_clean: str, current_page: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        items: list[dict[str, Any]] = []
        search_url = f"{self.source_url}/autoparts/search/{art_clean}"

        for row in soup.select("table.tdlist tr.cols"):
            tds = row.find_all("td", recursive=False)
            if len(tds) < 4:
                continue

            brand_td = tds[0]
            brand_el = brand_td.select_one("a.b")
            brand = brand_el.get_text(" ", strip=True) if brand_el else ""

            part_div = brand_td.find("div")
            part_number = part_div.get_text(" ", strip=True) if part_div else ""

            img_el = tds[1].select_one("img")
            image_url = ""
            if img_el and img_el.get("src"):
                src = img_el["src"].strip()
                if "no-photo" not in src.lower():
                    image_url = urljoin(self.source_url + "/", src)

            title_el = tds[2].select_one("b")
            title = title_el.get_text(" ", strip=True) if title_el else f"{brand} {part_number}".strip()

            article_id = ""
            props_a = row.select_one('a.popup[href*="props.php?of="]')
            if props_a and props_a.get("href"):
                qs = parse_qs(urlparse(props_a["href"]).query)
                if "of" in qs and qs["of"]:
                    article_id = qs["of"][0].strip()

            price_td = tds[-1]
            trow = price_td.select_one("table.listprice tr.trow")
            price_val = None
            in_stock = False
            stock_status = "unavailable"
            stock_label = "Нема залиха"

            if trow is not None:
                cost_el = trow.select_one("td.cost")
                price_val = self._parse_price(cost_el.get_text(" ", strip=True) if cost_el else "")
                avail_img = trow.select_one("td.avail img")
                avail_src = (avail_img.get("src") or "").strip().lower() if avail_img else ""
                avail_filename = avail_src.rsplit("/", 1)[-1].split("?", 1)[0]
                qty_input = trow.select_one("input.qty-input")
                max_qty = (qty_input.get("max") or "").strip() if qty_input else ""

                # AutoBlic uses avail.png (tick) for in-stock and noavail.png (cross) for out-of-stock
                # Note: both rows have class "trow tgreen", so NEVER rely on "tgreen"!
                if avail_filename == "avail.png":
                    in_stock = True
                    stock_status = "in_stock"
                    stock_label = f"На залиха ({max_qty})" if max_qty.isdigit() else "На залиха"
                else:
                    in_stock = False
                    stock_status = "out_of_stock"
                    stock_label = "Нема на залиха"

            items.append(
                {
                    "article_id": article_id,
                    "product_id": article_id,
                    "brand": brand,
                    "part_number": part_number,
                    "title": title,
                    "price": price_val,
                    "price_display": f"{price_val:.2f} ден." if price_val is not None else "—",
                    "in_stock": in_stock,
                    "stock_status": stock_status,
                    "stock_label": stock_label,
                    "has_rabat": False,
                    "image_url": image_url,
                    "brand_logo_url": "",
                    "source_url": search_url,
                }
            )

        # Pagination links: /autoparts/search/<ART>&page=<N>
        page_nums = [current_page] if items else []
        for a in soup.select('a[href*="&page="]'):
            m = re.search(r"[&?]page=(\d+)", a.get("href", ""))
            if m:
                page_nums.append(int(m.group(1)))

        total_pages = max(page_nums) if page_nums else (1 if items else 0)
        pagination = {
            "current_page": current_page,
            "total_pages": total_pages,
            "has_prev": current_page > 1,
            "has_next": current_page < total_pages,
        }
        return self.tag_items(items), pagination

    def _fetch_page(self, art_clean: str, page: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        path = f"/autoparts/search/{art_clean}" if page <= 1 else f"/autoparts/search/{art_clean}&page={page}"
        resp = self._auth_get(path)
        return self._parse_page(resp.text, art_clean=art_clean, current_page=max(1, page))

    def _collect_in_stock(self, art_clean: str, max_scan_pages: int = 8, cache_ttl: float = 120.0) -> list[dict[str, Any]]:
        cache_key = art_clean.lower()
        now = time.monotonic()
        cached = self._in_stock_cache.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]

        in_stock: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        page_num = 1

        while page_num <= max_scan_pages:
            page_items, pg = self._fetch_page(art_clean, page_num)
            if not page_items:
                break

            found_on_page = 0
            hit_unavail = False
            for it in page_items:
                if it["in_stock"]:
                    dk = (it["brand"], it["part_number"])
                    if dk not in seen:
                        seen.add(dk)
                        in_stock.append(it)
                    found_on_page += 1
                elif it["stock_status"] == "unavailable":
                    hit_unavail = True

            total_pages = pg.get("total_pages", 1) or 1
            if hit_unavail or found_on_page == 0 or page_num >= total_pages:
                break
            page_num += 1

        self._in_stock_cache[cache_key] = (now, in_stock)
        return in_stock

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
        art_clean = self._clean_art(number)
        if not art_clean:
            raise ValueError("Бројот за пребарување не може да биде празен.")

        req_page = max(1, int(page))
        t0 = time.monotonic()
        total_items: int | None = None

        if in_stock_only:
            all_in_stock = self._collect_in_stock(art_clean)
            total_items = len(all_in_stock)
            total_pages = (total_items + page_size - 1) // page_size if total_items else 0
            current_page = min(req_page, total_pages) if total_pages else 1
            start = (current_page - 1) * page_size
            items = [dict(it) for it in all_in_stock[start : start + page_size]]
            pagination = {
                "current_page": current_page,
                "total_pages": total_pages,
                "has_prev": current_page > 1,
                "has_next": current_page < total_pages,
            }
        else:
            items, pagination = self._fetch_page(art_clean, req_page)

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "query": number.strip(),
            "article_kind": article_kind,
            "similar": similar,
            "in_stock_only": in_stock_only,
            "items": items,
            "count": len(items),
            "total_items": total_items,
            "pagination": pagination,
            "filters": None,
            "elapsed_ms": elapsed_ms,
        }
