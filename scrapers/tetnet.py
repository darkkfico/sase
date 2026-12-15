"""Reusable scraper for TetNet Pro B2B sites (AutoStar, Benfiko)."""

from __future__ import annotations

import base64
import os
import re
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from scrapers.base import BaseScraper, ScraperAuthError, ScraperRateLimitError

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


class TetNetScraper(BaseScraper):
    """JSON REST API scraper for TetNet Pro B2B portals (autostar.mk, benfiko.mk)."""

    supports_rabat = True
    supports_details = True
    supports_filters = False

    def __init__(
        self,
        *,
        source_id: str,
        source_name: str,
        source_url: str,
        api_base: str,
        source_color: str,
        username_env: str,
        password_env: str,
        timeout: float = 20.0,
    ) -> None:
        self.source_id = source_id
        self.source_name = source_name
        self.source_url = source_url.rstrip("/")
        self.api_base = api_base.rstrip("/")
        self.source_color = source_color
        self.username_env = username_env
        self.password_env = password_env
        self.timeout = timeout
        self._lock = threading.RLock()
        self._token: str | None = None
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
                "Accept": "application/json",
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

    def _login(self) -> str:
        user, pwd = self._read_creds()
        if not user or not pwd:
            raise ScraperAuthError(
                f"Недостасуваат {self.username_env} / {self.password_env} во .env."
            )

        payload = {
            "username": base64.b64encode(user.encode("utf-8")).decode("ascii"),
            "pass": base64.b64encode(pwd.encode("utf-8")).decode("ascii"),
        }
        resp = self._session.post(
            f"{self.api_base}/customers/login/",
            json=payload,
            timeout=self.timeout,
        )
        if resp.status_code == 429:
            raise ScraperRateLimitError(f"Премногу барања кон {self.source_name}.")
        if resp.status_code in (401, 403):
            raise ScraperAuthError(f"Најавата на {self.source_name} не успеа.")
        resp.raise_for_status()
        data = resp.json()
        token = data.get("token")
        if not token:
            raise ScraperAuthError(f"Нема токен при најава на {self.source_name}.")
        self._token = str(token)
        return self._token

    def _auth_get(self, path: str) -> requests.Response:
        with self._lock:
            if not self._token:
                self._login()
            url = f"{self.api_base}{path}"
            resp = self._session.get(
                url,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=self.timeout,
            )
            if resp.status_code in (401, 403):
                self._login()
                resp = self._session.get(
                    url,
                    headers={"Authorization": f"Bearer {self._token}"},
                    timeout=self.timeout,
                )
            if resp.status_code == 429:
                raise ScraperRateLimitError(f"Премногу барања кон {self.source_name}.")
            resp.raise_for_status()
            return resp

    @staticmethod
    def _to_float(val: Any) -> float | None:
        if val is None or val == "":
            return None
        try:
            f = float(val)
            return f if f > 0 else None
        except (TypeError, ValueError):
            return None

    def _fetch_all_items(self, number: str, cache_ttl: float = 120.0) -> list[dict[str, Any]]:
        compact = re.sub(r"\s+", "", number.strip())
        cache_key = compact.lower()
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]

        resp = self._auth_get(f"/products/mytecdoc/{quote(compact, safe='')}")
        raw_list = resp.json()
        if (not isinstance(raw_list, list) or not raw_list) and compact != number.strip():
            resp2 = self._auth_get(f"/products/mytecdoc/{quote(number.strip(), safe='')}")
            raw_list = resp2.json()

        items: list[dict[str, Any]] = []
        if isinstance(raw_list, list):
            for row in raw_list:
                if not isinstance(row, dict):
                    continue
                item_id = str(row.get("id") or "")
                brand = str(row.get("brand") or "").strip()
                vend_nr = str(row.get("vend_nr") or "").strip()
                oem_nr = str(row.get("oem_nr") or "").strip()
                part_number = vend_nr or oem_nr
                prod_name = str(row.get("produkt_name") or "").strip()
                desc = str(row.get("pershkrimi") or "").strip()
                if prod_name and desc:
                    title = f"{prod_name} — {desc}"
                else:
                    title = prod_name or desc or f"{brand} {part_number}".strip()

                retail = self._to_float(row.get("cmimi_pakice"))
                wholesale = self._to_float(row.get("cmimi_shumice"))
                campaign = self._to_float(row.get("cmimi_kampanje"))
                net_price = campaign or wholesale
                regular_price = retail or net_price

                qty_raw = row.get("sasia")
                try:
                    qty = float(qty_raw) if qty_raw is not None else 0.0
                except (TypeError, ValueError):
                    qty = 0.0

                in_stock = qty > 0
                stock_status = "in_stock" if in_stock else "out_of_stock"
                stock_label = f"На залиха ({int(qty)})" if in_stock else "Нема на залиха"

                has_rabat = bool(
                    item_id
                    and regular_price is not None
                    and net_price is not None
                    and net_price < regular_price
                )
                if has_rabat and regular_price and net_price:
                    pct = round((1.0 - (net_price / regular_price)) * 100)
                    self._rabat_cache[item_id] = {
                        "product_id": item_id,
                        "status": True,
                        "percent_rabat": pct,
                        "regular_price": regular_price,
                        "rabat_price": net_price,
                        "rabat_price_display": f"{net_price:.2f} ден.",
                    }

                specs: list[dict[str, str]] = []
                if desc:
                    specs.append({"key": "Опис / Возило", "value": desc})
                if vend_nr:
                    specs.append({"key": "Фабрички број", "value": vend_nr})
                if row.get("barcode"):
                    specs.append({"key": "Баркод", "value": str(row["barcode"])})
                if qty > 0:
                    specs.append({"key": "Залиха", "value": f"{int(qty)} ком."})

                oe_list = [x.strip() for x in re.split(r"[,;/]+", oem_nr) if x.strip()] if oem_nr else []
                if item_id:
                    self._extra_cache[item_id] = {
                        "article_id": item_id,
                        "specifications": specs,
                        "specifications_raw": "; ".join(f"{s['key']}: {s['value']}" for s in specs),
                        "oe_numbers": oe_list,
                    }

                items.append(
                    {
                        "article_id": item_id,
                        "product_id": item_id,
                        "brand": brand,
                        "part_number": part_number,
                        "title": title,
                        "price": regular_price,
                        "price_display": f"{regular_price:.2f} ден." if regular_price is not None else "—",
                        "in_stock": in_stock,
                        "stock_status": stock_status,
                        "stock_label": stock_label,
                        "has_rabat": has_rabat,
                        "image_url": "",
                        "brand_logo_url": "",
                        "source_url": self.source_url,
                    }
                )

        items.sort(
            key=lambda it: (
                0 if it["in_stock"] else 1,
                it["price"] if it["price"] is not None else float("inf"),
            )
        )
        tagged = self.tag_items(items)
        self._search_cache[cache_key] = (now, tagged)
        return tagged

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
