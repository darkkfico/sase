"""Reusable scraper for PartsShop v2 (ThemeRed) websites (LPR Mak, Nikosan, Unikomerc)."""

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


class PartsShopV2Scraper(BaseScraper):
    """Scraper for *.partsshop.mk sites running the ThemeRed /Search?filter= interface."""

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
        delay_seconds: float = 0.2,
        timeout: float = 25.0,
    ) -> None:
        self.source_id = source_id
        self.source_name = source_name
        self.source_url = source_url.rstrip("/")
        self.source_color = source_color
        self.username_env = username_env
        self.password_env = password_env
        self.delay_seconds = delay_seconds
        self.timeout = timeout
        self._lock = threading.RLock()
        self._last_ts = 0.0
        self._logged_in = False
        self._in_stock_cache: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}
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

    def _read_creds(self) -> tuple[str, str]:
        load_dotenv(ENV_PATH, override=True)
        return (
            os.getenv(self.username_env, "").strip(),
            os.getenv(self.password_env, "").strip(),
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
        return "/Account/Login" in resp.url or 'action="/Account/Login"' in resp.text

    def _login(self) -> None:
        user, pwd = self._read_creds()
        if not user or not pwd:
            raise ScraperAuthError(
                f"Недостасуваат {self.username_env} / {self.password_env} во .env."
            )

        self._session.cookies.clear()
        self._logged_in = False

        login_url = f"{self.source_url}/Account/Login"
        self._throttle()
        r0 = self._session.get(login_url, timeout=self.timeout)
        r0.raise_for_status()
        soup0 = BeautifulSoup(r0.text, "lxml")
        form = soup0.find("form", attrs={"action": re.compile(r"/Account/Login", re.I)}) or soup0.find("form")
        action = form.get("action") if form and form.get("action") else "/Account/Login"

        payload: dict[str, str] = {}
        if form:
            for hidden in form.find_all("input", attrs={"type": "hidden"}):
                if hidden.get("name"):
                    payload[hidden["name"]] = hidden.get("value", "")
        payload["UserName"] = user
        payload["Password"] = pwd

        self._throttle()
        resp = self._session.post(
            urljoin(self.source_url + "/", action),
            data=payload,
            headers={"Referer": login_url},
            allow_redirects=True,
            timeout=self.timeout,
        )
        if resp.status_code == 429:
            raise ScraperRateLimitError(f"Премногу барања кон {self.source_name}.")
        resp.raise_for_status()
        if self._looks_like_login(resp):
            raise ScraperAuthError(f"Најавата на {self.source_name} не успеа.")
        self._logged_in = True

    def _auth_request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        with self._lock:
            if not self._logged_in or ".ASPXAUTH" not in self._session.cookies:
                self._login()
            self._throttle()
            url = urljoin(self.source_url + "/", path)
            kwargs.setdefault("timeout", self.timeout)
            resp = self._session.request(method, url, **kwargs)
            if resp.status_code == 429:
                raise ScraperRateLimitError(f"Премногу барања кон {self.source_name}.")
            resp.raise_for_status()
            if self._looks_like_login(resp):
                self._login()
                self._throttle()
                resp = self._session.request(method, url, **kwargs)
                if resp.status_code == 429:
                    raise ScraperRateLimitError(f"Премногу барања кон {self.source_name}.")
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
            val = float(cleaned)
            return val if val > 0 else None
        except ValueError:
            return None

    def _parse_search_page(
        self,
        html: str,
        current_page: int,
        include_filters: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, list[dict[str, str]]] | None]:
        soup = BeautifulSoup(html, "lxml")
        items: list[dict[str, Any]] = []

        for card in soup.select(".products-list__item"):
            article_id = (card.get("art-id") or "").strip()

            name_a = card.select_one(".product-card__name a")
            title = name_a.get_text(" ", strip=True) if name_a else ""
            href = name_a.get("href", "") if name_a else ""
            source_url = urljoin(self.source_url + "/", href) if href else f"{self.source_url}/Search"

            # Extract brand from link query param `BrandName` or brand logo alt/src
            brand = ""
            if href:
                qs = parse_qs(urlparse(href).query)
                if "BrandName" in qs and qs["BrandName"]:
                    brand = qs["BrandName"][0].strip()

            # Brand logo & product image
            brand_logo_url = ""
            image_url = ""
            brand_img = card.select_one(".product-card__image img")
            if brand_img and brand_img.get("src"):
                src = brand_img["src"].strip()
                brand_logo_url = urljoin(self.source_url + "/", src)
                if not brand and "brandlogo" in src.lower():
                    fname = Path(urlparse(src).path).stem
                    brand = fname.replace("%20", " ").strip()

            prod_img = card.select_one(".product-gallery img")
            if prod_img and prod_img.get("src"):
                image_url = urljoin(self.source_url + "/", prod_img["src"].strip())

            # Manufacturer part number
            part_number = ""
            rating_p = card.select_one(".product-card__rating p")
            if rating_p:
                part_number = re.sub(r"^Фабрички\s*Број:\s*", "", rating_p.get_text(" ", strip=True), flags=re.I).strip()
            if not part_number and href:
                qs = parse_qs(urlparse(href).query)
                if "filter" in qs and qs["filter"]:
                    part_number = qs["filter"][0].strip()

            # Inline specs & OE numbers (cache immediately!)
            specs: list[dict[str, str]] = []
            for tr in card.select("table#product-detail-table-1 tr"):
                tds = tr.find_all("td")
                if len(tds) >= 2:
                    k = tds[0].get_text(" ", strip=True)
                    v = tds[1].get_text(" ", strip=True)
                    if k or v:
                        specs.append({"key": k or "Инфо", "value": v})

            oe_numbers: list[str] = []
            seen_oe: set[str] = set()
            for a in card.select("#article-oe a.oe-number, a.oe-number"):
                val = (a.get("value") or a.get_text(" ", strip=True)).rstrip("*").strip()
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

            # Product ID & Price
            product_id = ""
            pid_input = card.select_one('input[name="partId"]')
            if pid_input and pid_input.get("value"):
                product_id = pid_input["value"].strip()
            else:
                rabat_a = card.select_one(".art-rabat[part-id]")
                if rabat_a:
                    product_id = (rabat_a.get("part-id") or "").strip()

            price_input = card.select_one('input[name="CurrentPrice"]')
            price_el = card.select_one(".product__price--current")
            raw_price = (
                price_input.get("value")
                if price_input and price_input.get("value")
                else (price_el.get_text(" ", strip=True) if price_el else "")
            )
            price_val = self._parse_price(raw_price)
            price_display = f"{price_val:.2f} ден." if price_val is not None else "—"

            # Stock status
            info_body = card.select_one(".product__info-body")
            success_badge = info_body.select_one(".status-badge--style--success") if info_body else None
            failure_badge = info_body.select_one(".status-badge--style--failure") if info_body else None

            if success_badge is not None:
                in_stock = True
                stock_status = "in_stock"
                stock_label = "На залиха"
            elif price_val is None:
                in_stock = False
                stock_status = "unavailable"
                stock_label = "Нема залиха"
            else:
                in_stock = False
                stock_status = "out_of_stock"
                stock_label = (
                    failure_badge.get_text(" ", strip=True) if failure_badge else "Нема на залиха"
                )

            has_rabat = bool(card.select_one(".art-rabat") and product_id and price_val is not None)

            items.append(
                {
                    "article_id": article_id,
                    "product_id": product_id,
                    "brand": brand,
                    "part_number": part_number,
                    "title": title or f"{brand} {part_number}".strip(),
                    "price": price_val,
                    "price_display": price_display,
                    "in_stock": in_stock,
                    "stock_status": stock_status,
                    "stock_label": stock_label,
                    "has_rabat": has_rabat,
                    "image_url": image_url,
                    "brand_logo_url": brand_logo_url,
                    "source_url": source_url,
                }
            )

        # Pagination via pageIndex=
        page_nums = [current_page] if items else []
        for a in soup.select(".pagination a[href]"):
            qs = parse_qs(urlparse(a["href"]).query)
            for p_str in qs.get("pageIndex", []):
                if p_str.isdigit():
                    page_nums.append(int(p_str))

        total_pages = max(page_nums) if page_nums else (1 if items else 0)
        pagination = {
            "current_page": current_page,
            "total_pages": total_pages,
            "has_prev": current_page > 1,
            "has_next": current_page < total_pages,
        }

        filters: dict[str, list[dict[str, str]]] | None = None
        if include_filters:
            def parse_sel(sel: str) -> list[dict[str, str]]:
                out: list[dict[str, str]] = []
                for opt in soup.select(f"{sel} option"):
                    v = (opt.get("value") or "").strip()
                    txt = opt.get_text(" ", strip=True)
                    if v and v != "0":
                        out.append({"id": v, "name": txt})
                return out

            filters = {
                "suppliers": parse_sel("#ArticleBrand_SUP_ID"),
                "parts": parse_sel("#ArticleType_TEX_ID"),
            }

        return self.tag_items(items), pagination, filters

    def _fetch_page(
        self,
        cleaned: str,
        kind: str,
        page: int,
        supplier_id: str,
        part_id: str,
        include_filters: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, list[dict[str, str]]] | None]:
        # PartsShop v2 (ThemeRed) throws HTTP 500 if searchType != 0; always use searchType=0
        req_page = max(1, int(page))
        params: dict[str, str] = {"filter": cleaned}
        if req_page > 1 or supplier_id or part_id:
            params["searchType"] = "0"
            params["pageIndex"] = str(req_page)
        if supplier_id:
            params["sup_id"] = str(supplier_id)
        if part_id:
            params["tex_id"] = str(part_id)

        resp = self._auth_request("GET", "/Search", params=params)
        return self._parse_search_page(resp.text, current_page=req_page, include_filters=include_filters)

    def _collect_in_stock(
        self,
        cleaned: str,
        kind: str,
        supplier_id: str,
        part_id: str,
        max_scan_pages: int = 15,
        cache_ttl: float = 120.0,
    ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, str]]] | None]:
        cache_key = (cleaned.lower(), kind, supplier_id, part_id)
        now = time.monotonic()
        cached = self._in_stock_cache.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1], None

        in_stock_items: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        first_filters = None
        page_num = 1

        while page_num <= max_scan_pages:
            page_items, pg, flt = self._fetch_page(
                cleaned=cleaned,
                kind=kind,
                page=page_num,
                supplier_id=supplier_id,
                part_id=part_id,
                include_filters=(page_num == 1),
            )
            if page_num == 1:
                first_filters = flt
            if not page_items:
                break

            found_in_stock = 0
            hit_unavail = False
            for it in page_items:
                if it["in_stock"]:
                    dk = (it["article_id"], it["product_id"], it["part_number"])
                    if dk not in seen:
                        seen.add(dk)
                        in_stock_items.append(it)
                    found_in_stock += 1
                elif it["stock_status"] == "unavailable":
                    hit_unavail = True

            total_pages = pg.get("total_pages", 1) or 1
            if hit_unavail or found_in_stock == 0 or page_num >= total_pages:
                break
            page_num += 1

        self._in_stock_cache[cache_key] = (now, in_stock_items)
        return in_stock_items, first_filters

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

        # PartsShop v2 only supports searchType=0 (other values return HTTP 500)
        kind = "0"
        req_page = max(1, int(page))
        t0 = time.monotonic()

        total_items: int | None = None
        filters = None
        if in_stock_only:
            all_in_stock, flt = self._collect_in_stock(
                cleaned=cleaned,
                kind=kind,
                supplier_id=supplier_id,
                part_id=part_id,
            )
            if include_filters:
                filters = flt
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
            items, pagination, filters = self._fetch_page(
                cleaned=cleaned,
                kind=kind,
                page=req_page,
                supplier_id=supplier_id,
                part_id=part_id,
                include_filters=include_filters,
            )

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "query": cleaned,
            "article_kind": kind,
            "similar": similar,
            "in_stock_only": in_stock_only,
            "items": items,
            "count": len(items),
            "total_items": total_items,
            "pagination": pagination,
            "filters": filters,
            "elapsed_ms": elapsed_ms,
        }

    def get_article_extra(self, article_id: str) -> dict[str, Any]:
        cached = self._extra_cache.get(str(article_id))
        if cached:
            return cached
        return {
            "article_id": str(article_id),
            "specifications": [],
            "specifications_raw": "",
            "oe_numbers": [],
        }

    def get_rabat_price(self, product_id: str) -> dict[str, Any]:
        resp = self._auth_request(
            "GET",
            "/Integration/GetRabatPrice",
            params={"productId": str(product_id)},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"{self.source_url}/Search"},
        )
        data = resp.json()
        result = data.get("Result") or {}
        return {
            "product_id": str(product_id),
            "status": bool(data.get("Status")),
            "percent_rabat": result.get("PercentRabat"),
            "regular_price": result.get("Price"),
            "rabat_price": result.get("RabatPrice"),
            "rabat_price_display": (
                f"{float(result['RabatPrice']):.2f} ден."
                if result.get("RabatPrice") is not None
                else None
            ),
        }
