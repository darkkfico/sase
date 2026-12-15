"""Scraper & client library for https://proleter.partsshop.mk/ (ASP.NET MVC 5.2)."""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE_URL = "https://proleter.partsshop.mk"
LOGIN_URL = f"{BASE_URL}/Account/Login"
SEARCH_PAGE_URL = f"{BASE_URL}/Search"
DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parent / "output"
DEBUG_HTML_DIR = Path(__file__).resolve().parent / "debug_html"

ARTICLE_KINDS = {
    "0": "Any Number",
    "1": "Article Number",
    "2": "Replacement Number",
    "3": "OE Number",
    "4": "Comparison Number",
    "5": "EAN Number",
}


class LoginError(RuntimeError):
    """Raised when authentication against proleter.partsshop.mk fails."""


class RateLimitError(RuntimeError):
    """Raised when proleter.partsshop.mk returns HTTP 429."""


class PartsShopClient:
    """Thread-safe authenticated HTTP client and scraper for proleter.partsshop.mk."""

    def __init__(
        self,
        username: str | None = None,
        password: str | None = None,
        base_url: str = BASE_URL,
        delay_seconds: float = 0.25,
        timeout: float = 25.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.login_url = f"{self.base_url}/Account/Login"
        self.search_page_url = f"{self.base_url}/Search"
        self.username = username
        self.password = password
        self.delay_seconds = delay_seconds
        self.timeout = timeout
        self._last_request_ts = 0.0
        self._lock = threading.RLock()
        self._userid: str | None = None
        self._logged_in = False
        self._in_stock_cache: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}
        self.session = self._build_session()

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
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,"
                    "image/webp,*/*;q=0.8"
                ),
                "Accept-Language": "mk,en-US;q=0.9,en;q=0.8",
            }
        )
        return session

    def _throttle(self) -> None:
        if self.delay_seconds <= 0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self.delay_seconds:
            time.sleep(self.delay_seconds - elapsed)
        self._last_request_ts = time.monotonic()

    def _raw_request(self, method: str, path_or_url: str, **kwargs: Any) -> requests.Response:
        self._throttle()
        url = urljoin(self.base_url + "/", path_or_url)
        kwargs.setdefault("timeout", self.timeout)
        response = self.session.request(method, url, **kwargs)
        if response.status_code == 429:
            raise RateLimitError(
                response.text.strip() or "Too many requests to proleter.partsshop.mk. Please wait a moment."
            )
        response.raise_for_status()
        return response

    def _looks_like_login_page(self, response: requests.Response) -> bool:
        return "/Account/Login" in response.url or 'action="/Account/Login"' in response.text

    def get(self, path_or_url: str, **kwargs: Any) -> requests.Response:
        with self._lock:
            return self._raw_request("GET", path_or_url, **kwargs)

    def post(self, path_or_url: str, **kwargs: Any) -> requests.Response:
        with self._lock:
            return self._raw_request("POST", path_or_url, **kwargs)

    def login(self, username: str | None = None, password: str | None = None) -> requests.Response:
        """Authenticate using the ASP.NET MVC login form at /Account/Login."""
        with self._lock:
            user = username or self.username
            pwd = password or self.password
            if not user or not pwd:
                raise LoginError("Missing username or password.")

            self.username = user
            self.password = pwd
            self.session.cookies.clear()
            self._logged_in = False
            self._userid = None

            login_page = self._raw_request("GET", self.login_url)
            soup = BeautifulSoup(login_page.text, "lxml")

            form = soup.find("form", attrs={"action": re.compile(r"/Account/Login", re.I)})
            action = form.get("action") if form and form.get("action") else "/Account/Login"

            payload: dict[str, str] = {}
            if form:
                for hidden in form.find_all("input", attrs={"type": "hidden"}):
                    name = hidden.get("name")
                    if name:
                        payload[name] = hidden.get("value", "")

            payload["UserName"] = user
            payload["Password"] = pwd

            response = self._raw_request(
                "POST",
                action,
                data=payload,
                headers={"Referer": self.login_url},
                allow_redirects=True,
            )

            if self._looks_like_login_page(response):
                err_soup = BeautifulSoup(response.text, "lxml")
                errors = [
                    el.get_text(" ", strip=True)
                    for el in err_soup.select(
                        ".validation-summary-errors, .field-validation-error, .alert-danger, .text-danger"
                    )
                    if el.get_text(strip=True)
                ]
                detail = "; ".join(errors) if errors else "Invalid credentials or session rejected"
                raise LoginError(f"Login failed: {detail}")

            self._logged_in = True
            return response

    def ensure_authenticated(self) -> None:
        """Ensure session is logged in and userid is cached."""
        with self._lock:
            if not self._logged_in or ".ASPXAUTH" not in self.session.cookies:
                self.login()
            if not self._userid:
                self._refresh_userid()

    def _refresh_userid(self) -> str:
        resp = self._raw_request("GET", self.search_page_url)
        if self._looks_like_login_page(resp):
            self.login()
            resp = self._raw_request("GET", self.search_page_url)
        soup = BeautifulSoup(resp.text, "lxml")
        userid_el = soup.find("input", {"id": "userid"})
        self._userid = userid_el.get("value", "") if userid_el else ""
        return self._userid

    def _auth_request(self, method: str, path_or_url: str, **kwargs: Any) -> requests.Response:
        """Run a request and automatically re-authenticate once if session expired."""
        with self._lock:
            self.ensure_authenticated()
            resp = self._raw_request(method, path_or_url, **kwargs)
            if self._looks_like_login_page(resp):
                self.login()
                self._refresh_userid()
                if "data" in kwargs and isinstance(kwargs["data"], dict) and "userid" in kwargs["data"]:
                    kwargs["data"]["userid"] = self._userid or ""
                resp = self._raw_request(method, path_or_url, **kwargs)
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

    def _parse_search_results(self, html: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")
        items: list[dict[str, Any]] = []

        for panel in soup.select(".panel"):
            art_panel = panel.select_one(".article-panel")
            if not art_panel:
                continue

            article_id = (art_panel.get("art-id") or "").strip()
            heading = panel.select_one(".panel-heading")
            brand_el = heading.select_one("strong") if heading else None
            brand = brand_el.get_text(" ", strip=True) if brand_el else ""

            heading_text = heading.get_text(" ", strip=True) if heading else ""
            heading_part_no = ""
            if " - " in heading_text:
                heading_part_no = heading_text.split(" - ", 1)[1].strip()

            title_el = art_panel.select_one("h4.list-group-item-heading")
            title = title_el.get_text(" ", strip=True) if title_el else ""

            mfr_no_el = art_panel.select_one(".list-group-item-text strong")
            part_number = heading_part_no
            if mfr_no_el:
                mfr_text = mfr_no_el.get_text(" ", strip=True)
                part_number = re.sub(r"^Фабрички број:\s*", "", mfr_text, flags=re.I).strip() or part_number

            # Images
            article_img_el = art_panel.select_one(".article-image img")
            image_url = ""
            if article_img_el and article_img_el.get("src"):
                src = article_img_el["src"].strip().replace("\\", "/")
                image_url = urljoin(self.base_url + "/", src)

            brand_logo_el = art_panel.select_one(".brand-image img")
            brand_logo_path = ""
            if brand_logo_el and brand_logo_el.get("src"):
                brand_logo_path = brand_logo_el["src"].strip().replace("\\", "/")

            # Product ID & Price
            product_id = ""
            hidden_pid = art_panel.select_one('input[name="ProductId"]')
            if hidden_pid and hidden_pid.get("value"):
                product_id = hidden_pid["value"].strip()
            else:
                rabat_el = art_panel.select_one(".rabat-info[product-id], .art-rabat[part-id]")
                if rabat_el:
                    product_id = (rabat_el.get("product-id") or rabat_el.get("part-id") or "").strip()

            price_el = art_panel.select_one(".actual_price")
            price_display = price_el.get_text(" ", strip=True) if price_el else ""
            hidden_price = art_panel.select_one('input[name="Price"]')
            price_val = self._parse_price(hidden_price["value"] if hidden_price and hidden_price.get("value") else price_display)

            # Stock status (case-insensitive check for both onstock.png and onStock25x25.png)
            col3 = art_panel.select_one(".col-3") or art_panel
            col3_img_srcs = [
                (img.get("src") or "").strip().lower()
                for img in col3.select("img")
            ]
            has_on_stock_img = any(
                "onstock" in src and "outof" not in src and "outoff" not in src
                for src in col3_img_srcs
            )
            has_out_of_stock_img = any(
                "outofstock" in src or "outoffstock" in src
                for src in col3_img_srcs
            )
            delivery_el = col3.select_one(".delivery")
            delivery_text = delivery_el.get_text(" ", strip=True) if delivery_el else ""

            if has_on_stock_img:
                in_stock = True
                stock_status = "in_stock"
                stock_label = "На залиха"
            elif has_out_of_stock_img or "нема на залиха" in delivery_text.lower():
                in_stock = False
                stock_status = "out_of_stock"
                stock_label = "Нема на залиха"
            elif price_val is None:
                in_stock = False
                stock_status = "unavailable"
                stock_label = "Недостапно"
            else:
                in_stock = False
                stock_status = "out_of_stock"
                stock_label = delivery_text or "Нема на залиха"

            has_rabat = art_panel.select_one(".art-rabat") is not None

            items.append(
                {
                    "article_id": article_id,
                    "product_id": product_id,
                    "brand": brand,
                    "part_number": part_number,
                    "title": title,
                    "price": price_val,
                    "price_display": price_display or (f"{price_val:.2f} ден." if price_val is not None else "—"),
                    "in_stock": in_stock,
                    "stock_status": stock_status,
                    "stock_label": stock_label,
                    "has_rabat": has_rabat,
                    "image_url": image_url,
                    "brand_logo_path": brand_logo_path,
                    "source_url": f"{self.base_url}/Search?number={part_number}" if part_number else self.search_page_url,
                }
            )

        # Parse pagination
        current_page = 1
        cur_input = soup.select_one('input#CurrentPage, input[name="CurrentPage"]')
        if cur_input and cur_input.get("value", "").isdigit():
            current_page = int(cur_input["value"])

        page_nums: list[int] = [current_page]
        for a in soup.select(".pagination a[page]"):
            p = (a.get("page") or "").strip()
            if p.isdigit():
                page_nums.append(int(p))

        total_pages = max(page_nums) if page_nums else (1 if items else 0)
        pagination = {
            "current_page": current_page,
            "total_pages": total_pages,
            "has_prev": current_page > 1,
            "has_next": current_page < total_pages,
        }
        return items, pagination

    def _fetch_search_page(
        self,
        cleaned: str,
        kind: str,
        page: int,
        supplier_id: str,
        part_id: str,
        similar: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        payload: dict[str, str] = {
            "userid": self._userid or "",
            "number": cleaned,
            "similarsearch": "true" if similar else "false",
            "articlekind": kind,
            "CurrentPage": str(max(1, int(page))),
        }
        if supplier_id:
            payload["supplierid"] = str(supplier_id)
        if part_id:
            payload["partid"] = str(part_id)

        headers = {
            "X-Requested-With": "XMLHttpRequest",
            "Referer": self.search_page_url,
        }
        resp = self._auth_request(
            "POST",
            "/Search/SearchByNumber",
            data=payload,
            headers=headers,
        )
        return self._parse_search_results(resp.text)

    def _collect_in_stock_items(
        self,
        cleaned: str,
        kind: str,
        supplier_id: str,
        part_id: str,
        similar: bool,
        max_scan_pages: int = 15,
        cache_ttl: float = 120.0,
    ) -> list[dict[str, Any]]:
        cache_key = (cleaned.lower(), kind, supplier_id, part_id, similar)
        now = time.monotonic()
        cached = self._in_stock_cache.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]

        in_stock_items: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str, str]] = set()
        page_num = 1

        while page_num <= max_scan_pages:
            page_items, page_meta = self._fetch_search_page(
                cleaned=cleaned,
                kind=kind,
                page=page_num,
                supplier_id=supplier_id,
                part_id=part_id,
                similar=similar,
            )
            if not page_items:
                break

            found_in_stock_on_page = 0
            hit_unavailable = False
            for item in page_items:
                if item["in_stock"]:
                    dedup_key = (item["article_id"], item["product_id"], item["part_number"])
                    if dedup_key not in seen_keys:
                        seen_keys.add(dedup_key)
                        in_stock_items.append(item)
                    found_in_stock_on_page += 1
                elif item["stock_status"] == "unavailable":
                    hit_unavailable = True

            total_pages = page_meta.get("total_pages", 1) or 1
            if hit_unavailable or found_in_stock_on_page == 0 or page_num >= total_pages:
                break
            page_num += 1

        self._in_stock_cache[cache_key] = (now, in_stock_items)
        return in_stock_items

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
        """Search parts on proleter.partsshop.mk by OE number or any part number."""
        cleaned = number.strip()
        if not cleaned:
            raise ValueError("Part / OE number cannot be empty.")

        kind = str(article_kind) if str(article_kind) in ARTICLE_KINDS else "3"
        req_page = max(1, int(page))
        t0 = time.monotonic()

        with self._lock:
            self.ensure_authenticated()
            total_items: int | None = None

            if in_stock_only:
                all_in_stock = self._collect_in_stock_items(
                    cleaned=cleaned,
                    kind=kind,
                    supplier_id=supplier_id,
                    part_id=part_id,
                    similar=similar,
                )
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
                items, pagination = self._fetch_search_page(
                    cleaned=cleaned,
                    kind=kind,
                    page=req_page,
                    supplier_id=supplier_id,
                    part_id=part_id,
                    similar=similar,
                )

            filters: dict[str, list[dict[str, str]]] | None = None
            if include_filters:
                filters = self.get_search_filters(cleaned, article_kind=kind, similar=similar)

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return {
            "query": cleaned,
            "article_kind": kind,
            "article_kind_label": ARTICLE_KINDS.get(kind, "OE Number"),
            "similar": similar,
            "in_stock_only": in_stock_only,
            "items": items,
            "count": len(items),
            "total_items": total_items,
            "pagination": pagination,
            "filters": filters,
            "elapsed_ms": elapsed_ms,
        }

    def get_search_filters(
        self,
        number: str,
        article_kind: str = "3",
        similar: bool = False,
    ) -> dict[str, list[dict[str, str]]]:
        """Fetch available supplier & part category filters for a search number."""
        with self._lock:
            self.ensure_authenticated()
            resp = self._auth_request(
                "POST",
                "/Search/SearchByNumberFilters",
                data={
                    "userid": self._userid or "",
                    "number": number.strip(),
                    "similarsearch": "true" if similar else "false",
                    "articlekind": str(article_kind),
                },
                headers={"X-Requested-With": "XMLHttpRequest", "Referer": self.search_page_url},
            )

        soup = BeautifulSoup(resp.text, "lxml")

        def parse_select(selector: str) -> list[dict[str, str]]:
            opts: list[dict[str, str]] = []
            for opt in soup.select(f"{selector} option"):
                val = (opt.get("value") or "").strip()
                label = opt.get_text(" ", strip=True)
                if val:
                    opts.append({"id": val, "name": label})
            return opts

        return {
            "suppliers": parse_select("#supplierid"),
            "parts": parse_select("#partid"),
        }

    def get_article_extra(self, article_id: str) -> dict[str, Any]:
        """Fetch technical specifications and cross-reference OE numbers for an article."""
        headers = {"X-Requested-With": "XMLHttpRequest", "Referer": self.search_page_url}
        spec_resp = self._auth_request(
            "POST",
            "/Search/ArticleSpecification",
            data={"articleid": str(article_id)},
            headers=headers,
        )
        oe_resp = self._auth_request(
            "POST",
            "/Search/ArticleOeNumbers",
            data={"articleid": str(article_id)},
            headers=headers,
        )

        # Parse specs (semicolon-separated "Key: Value ; Key2: Value2")
        spec_text = BeautifulSoup(spec_resp.text, "lxml").get_text(" ", strip=True)
        specs: list[dict[str, str]] = []
        for chunk in [c.strip() for c in spec_text.split(";") if c.strip()]:
            if ":" in chunk:
                k, v = chunk.split(":", 1)
                specs.append({"key": k.strip(), "value": v.strip()})
            else:
                specs.append({"key": "Info", "value": chunk})

        # Parse OE numbers
        oe_soup = BeautifulSoup(oe_resp.text, "lxml")
        oe_numbers: list[str] = []
        seen: set[str] = set()
        for el in oe_soup.select(".oe-number"):
            val = (el.get("value") or el.get_text(" ", strip=True)).strip()
            val = val.rstrip("*").strip()
            if val and any(ch.isdigit() for ch in val) and val not in seen:
                seen.add(val)
                oe_numbers.append(val)

        return {
            "article_id": str(article_id),
            "specifications": specs,
            "specifications_raw": spec_text,
            "oe_numbers": oe_numbers,
        }

    def get_rabat_price(self, product_id: str) -> dict[str, Any]:
        """Fetch the account's discounted (rabat) price for a product."""
        resp = self._auth_request(
            "GET",
            "/Integration/GetRabatPrice",
            params={"productId": str(product_id)},
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": SEARCH_PAGE_URL},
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

    def fetch_image(self, path: str) -> tuple[bytes, str]:
        """Fetch an image asset from proleter.partsshop.mk using the authenticated session."""
        normalized = path.replace("\\", "/")
        if not normalized.startswith("/"):
            normalized = "/" + normalized
        resp = self._auth_request("GET", normalized)
        content_type = resp.headers.get("Content-Type", "image/jpeg")
        return resp.content, content_type

    def inspect_authenticated_site(self, landing_response: requests.Response) -> dict[str, Any]:
        """Inspect links, forms, scripts, and AJAX endpoints on the authenticated landing page."""
        DEBUG_HTML_DIR.mkdir(parents=True, exist_ok=True)
        (DEBUG_HTML_DIR / "home.html").write_text(landing_response.text, encoding="utf-8")

        soup = BeautifulSoup(landing_response.text, "lxml")
        title = soup.title.get_text(strip=True) if soup.title else ""

        links: list[dict[str, str]] = []
        seen_hrefs: set[str] = set()
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith("#") or href.lower().startswith("javascript:"):
                continue
            key = f"{href}|{a.get_text(' ', strip=True)}"
            if key not in seen_hrefs:
                seen_hrefs.add(key)
                links.append({"text": a.get_text(" ", strip=True), "href": href})

        forms: list[dict[str, Any]] = []
        for form in soup.find_all("form"):
            inputs = [
                {
                    "tag": inp.name,
                    "name": inp.get("name", ""),
                    "id": inp.get("id", ""),
                    "type": inp.get("type", ""),
                }
                for inp in form.find_all(["input", "select", "textarea"])
            ]
            forms.append(
                {
                    "action": form.get("action", ""),
                    "method": form.get("method", "get"),
                    "id": form.get("id", ""),
                    "inputs": inputs,
                }
            )

        scripts = [s["src"] for s in soup.find_all("script", src=True)]
        inline_js = "\n".join(s.get_text() for s in soup.find_all("script") if not s.get("src"))
        ajax_urls = sorted(
            set(
                re.findall(
                    r"""(?:url|path)\s*[:=]\s*['"]([^'"]+)['"]""",
                    inline_js,
                )
            )
        )

        summary = {
            "final_url": landing_response.url,
            "title": title,
            "cookies": list(self.session.cookies.keys()),
            "links_count": len(links),
            "links": links[:80],
            "forms": forms,
            "scripts": scripts,
            "inline_ajax_urls": ajax_urls,
        }
        (DEBUG_HTML_DIR / "inspect_summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return summary


def save_records(records: list[dict[str, Any]], output_path: Path) -> None:
    """Save scraped records to CSV or JSON based on file suffix."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.suffix.lower() == ".json":
        output_path.write_text(
            json.dumps(records, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return

    if not records:
        output_path.write_text("", encoding="utf-8")
        return

    fieldnames: list[str] = []
    for row in records:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)

    with output_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)


def load_credentials(allow_prompt: bool = True) -> tuple[str, str]:
    """Load credentials from .env / environment variables, or prompt interactively."""
    load_dotenv(Path(__file__).resolve().parent / ".env")
    username = os.getenv("PARTSSHOP_USERNAME", "").strip()
    password = os.getenv("PARTSSHOP_PASSWORD", "").strip()

    if (not username or not password) and allow_prompt and sys.stdin.isatty():
        if not username:
            username = input("Username (Корисничко Име): ").strip()
        if not password:
            password = getpass.getpass("Password (Лозинка): ").strip()

    if not username or not password:
        raise LoginError(
            "Missing credentials. Set PARTSSHOP_USERNAME and PARTSSHOP_PASSWORD in .env."
        )
    return username, password


def main() -> int:
    parser = argparse.ArgumentParser(
        description="CLI scraper for https://proleter.partsshop.mk/"
    )
    parser.add_argument(
        "--oe",
        type=str,
        help="OE / part number to search (e.g. '1J0 422 804 A')",
    )
    parser.add_argument(
        "--kind",
        type=str,
        default="3",
        choices=list(ARTICLE_KINDS.keys()),
        help="Search kind: 3=OE Number (default), 0=Any Number, 1=Article, 2=Replacement, 4=Comparison, 5=EAN",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=1,
        help="Number of result pages to scrape (default: 1)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="Output file path (.csv or .json). Defaults to stdout summary if omitted.",
    )
    parser.add_argument(
        "--inspect",
        action="store_true",
        help="Log in and save authenticated site structure to debug_html/inspect_summary.json",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.35,
        help="Delay between HTTP requests in seconds (default: 0.35)",
    )
    parser.add_argument(
        "--no-prompt",
        action="store_true",
        help="Do not interactively prompt for credentials if missing from .env",
    )
    args = parser.parse_args()

    try:
        username, password = load_credentials(allow_prompt=not args.no_prompt)
    except LoginError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    client = PartsShopClient(username=username, password=password, delay_seconds=args.delay)
    print(f"Logging in to {LOGIN_URL}...")
    try:
        landing = client.login()
    except (LoginError, requests.RequestException) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(f"Logged in successfully! Landed on: {landing.url}")

    if args.inspect:
        summary = client.inspect_authenticated_site(landing)
        print(f"Title: {summary['title']} | Links: {summary['links_count']}")
        print(f"Saved inspection to {DEBUG_HTML_DIR / 'inspect_summary.json'}")
        return 0

    if not args.oe:
        print("Pass --oe <OE_NUMBER> to search, or run `uvicorn app:app --reload` for the web UI.")
        return 0

    all_items: list[dict[str, Any]] = []
    max_pages = max(1, args.pages)
    for p in range(1, max_pages + 1):
        res = client.search_by_number(args.oe, article_kind=args.kind, page=p)
        all_items.extend(res["items"])
        total_pages = res["pagination"]["total_pages"]
        print(f"Page {p}/{total_pages}: {len(res['items'])} parts ({res['elapsed_ms']} ms)")
        if p >= total_pages:
            break

    if args.out:
        save_records(all_items, args.out)
        print(f"Saved {len(all_items)} parts to {args.out}")
    else:
        for idx, item in enumerate(all_items, 1):
            print(
                f"{idx:2d}. [{item['stock_label']}] {item['brand']} {item['part_number']} — "
                f"{item['title']} | {item['price_display']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
