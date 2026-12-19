"""Reusable scraper for TopMotive / carparts-cat.com portals (MegaAutoParts, C.I.A.K)."""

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


class TopMotiveScraper(BaseScraper):
    """Scraper for web1.carparts-cat.com tenants differentiated by login query params."""

    supports_rabat = True
    supports_details = False
    supports_filters = False

    def __init__(
        self,
        *,
        source_id: str,
        source_name: str,
        default_login_url: str,
        source_color: str,
        login_url_env: str,
        username_env: str,
        password_env: str,
        erp_batch_size: int = 5,
        max_erp_items: int = 25,
        timeout: float = 25.0,
    ) -> None:
        self.source_id = source_id
        self.source_name = source_name
        self.default_login_url = default_login_url
        self.source_url = default_login_url
        self.source_color = source_color
        self.login_url_env = login_url_env
        self.username_env = username_env
        self.password_env = password_env
        self.erp_batch_size = erp_batch_size
        self.max_erp_items = max_erp_items
        self.timeout = timeout

        self._lock = threading.RLock()
        self._logged_in = False
        self._catalog_url: str = ""
        self._catalog_html: str = ""
        self._search_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._rabat_cache: dict[str, dict[str, Any]] = {}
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
                "Accept-Language": "mk,sr,en-US;q=0.9,en;q=0.8",
            }
        )
        return session

    def _read_config(self) -> tuple[str, str, str]:
        if ENV_PATH.exists():
            load_dotenv(ENV_PATH, override=True)
        login_url = os.getenv(self.login_url_env, "").strip().strip("'\"") or self.default_login_url
        user = os.getenv(self.username_env, "").strip().strip("'\"")
        pwd = os.getenv(self.password_env, "").strip().strip("'\"")
        return login_url, user, pwd

    def is_configured(self) -> bool:
        login_url, user, pwd = self._read_config()
        return bool(login_url and user and pwd)

    @staticmethod
    def _hidden_fields(soup: BeautifulSoup) -> dict[str, str]:
        return {
            inp["name"]: inp.get("value", "")
            for inp in soup.find_all("input", {"type": "hidden"})
            if inp.get("name")
        }

    @staticmethod
    def _extract_postback_url(soup: BeautifulSoup, btn_id: str, fallback_url: str) -> str:
        btn = soup.find("input", {"id": btn_id})
        onclick = btn.get("onclick", "") if btn else ""
        m = re.search(r'"(/[^"]+)"', onclick)
        return urljoin(fallback_url, m.group(1)) if m else fallback_url

    def _login(self) -> None:
        login_url, user, pwd = self._read_config()
        if not user or not pwd:
            raise ScraperAuthError(
                f"Недостасуваат {self.username_env} / {self.password_env} во .env."
            )

        self._session.cookies.clear()
        self._logged_in = False
        self._catalog_url = ""
        self._catalog_html = ""

        r0 = self._session.get(login_url, timeout=self.timeout)
        if r0.status_code == 429:
            raise ScraperRateLimitError(f"Премногу барања кон {self.source_name}.")
        r0.raise_for_status()
        soup0 = BeautifulSoup(r0.text, "lxml")

        payload = self._hidden_fields(soup0)
        payload.update(
            {
                "username": user,
                "password": pwd,
                "login": "Prijava",
                "clientScreenWidth": "1920",
                "clientScreenHeight": "1080",
            }
        )
        post1 = self._extract_postback_url(soup0, "login", r0.url)
        r1 = self._session.post(
            post1,
            data=payload,
            headers={"Referer": r0.url},
            allow_redirects=True,
            timeout=self.timeout,
        )
        r1.raise_for_status()
        soup1 = BeautifulSoup(r1.text, "lxml")

        # Handle TopMotive "exceeded maximum simultaneous sessions" confirmation dialog
        if soup1.find("input", {"id": "ok"}):
            pl2 = self._hidden_fields(soup1)
            pl2["ok"] = "OK"
            post2 = self._extract_postback_url(soup1, "ok", r1.url)
            r2 = self._session.post(
                post2,
                data=pl2,
                headers={"Referer": r1.url},
                allow_redirects=True,
                timeout=self.timeout,
            )
            r2.raise_for_status()
        else:
            r2 = r1

        if "Login.aspx" in r2.url:
            raise ScraperAuthError(f"Најавата на {self.source_name} не успеа.")

        self._logged_in = True
        self._catalog_url = r2.url
        self._catalog_html = r2.text

    @staticmethod
    def _parse_price(raw: str | None) -> float | None:
        if not raw:
            return None
        cleaned = re.sub(r"[^\d.,]", "", raw).strip(".,")
        if not cleaned:
            return None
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

    @staticmethod
    def _classify_stock(avail_url: str, avail_text: str) -> tuple[bool, str, str]:
        fname = (avail_url or "").strip().lower().rsplit("/", 1)[-1].split("?", 1)[0]
        txt = (avail_text or "").strip()
        low = txt.lower()

        # Explicit negative / on-order states
        if (
            fname in ("2.gif", "5.gif", "0.gif")
            or "not available" in low
            or "nedefinirano" in low
            or "nema" in low
            or "ne e dostapno" in low
        ):
            return False, "out_of_stock", "Нема на залиха"

        if "days" in low or "дена" in low or "dana" in low or fname == "11.png":
            return False, "out_of_stock", f"По нарачка ({txt})" if txt else "По нарачка"

        # Explicit positive in-stock states
        if fname in ("1.gif", "13.gif") or "dostapno vo maticniot" in low or low == "available":
            return True, "in_stock", "На залиха"

        if fname == "7.gif" or "24 casa" in low or "24 часа" in low:
            return True, "in_stock", "На залиха (24ч)"

        if "available" in low or "dostapno" in low or "dostapna" in low or "zaliha" in low:
            return True, "in_stock", "На залиха"

        return False, "out_of_stock", txt or "Нема на залиха"

    def _parse_and_enrich(
        self,
        html: str,
        page_url: str,
        session_id: str,
        erp_records: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        soup = BeautifulSoup(html, "lxml")

        # Index ERP records by (EinspNr, EArtNr, KArtNr) and fallback (EinspNr, EArtNr)
        erp_by_full: dict[tuple[str, str, str], dict[str, Any]] = {}
        erp_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
        for rec in erp_records:
            e_nr = str(rec.get("EinspNr") or "").strip()
            e_art = str(rec.get("EArtNr") or "").strip()
            k_art = str(rec.get("KArtNr") or "").strip()
            erp_by_full[(e_nr, e_art, k_art)] = rec
            erp_by_pair[(e_nr, e_art)] = rec

        table = soup.find("table", {"id": "main_artikel_panel_maintable"})
        if not table:
            return []

        items: list[dict[str, Any]] = []
        current_genart = ""
        current_brand = ""

        for tr in table.select("tr[row_type]"):
            rtype = (tr.get("row_type") or "").strip().lower()
            if rtype == "genart":
                tds = tr.find_all("td", recursive=False)
                if tds:
                    current_genart = tds[-1].get_text(" ", strip=True)
                continue
            if rtype == "einspeiser":
                tds = tr.find_all("td", recursive=False)
                if tds:
                    current_brand = tds[-1].get_text(" ", strip=True)
                continue
            if rtype != "artikel1":
                continue

            erp_el = tr.find(attrs={"eartnr": True}) or tr.find(attrs={"EArtNr": True})
            einsp_nr = (erp_el.get("einspnr") or erp_el.get("EinspNr") or "").strip() if erp_el else ""
            e_art_nr = (erp_el.get("eartnr") or erp_el.get("EArtNr") or "").strip() if erp_el else ""
            k_art_nr = (erp_el.get("kartnr") or erp_el.get("KArtNr") or "").strip() if erp_el else ""

            if not e_art_nr:
                e_link = tr.select_one(".pnl_link_eartnr a")
                if e_link:
                    e_art_nr = e_link.get_text(" ", strip=True)
            if not k_art_nr:
                h_link = tr.select_one(".pnl_link_haendlernr a")
                if h_link:
                    k_art_nr = h_link.get_text(" ", strip=True)

            brand = current_brand or "—"
            part_number = e_art_nr or k_art_nr
            article_id = re.sub(r"[^A-Za-z0-9_-]+", "", f"{einsp_nr}_{part_number}")
            title = f"{brand} {current_genart}".strip() if current_genart else f"{brand} {part_number}".strip()

            # Match ERP pricing & stock
            erp = erp_by_full.get((einsp_nr, e_art_nr, k_art_nr)) or erp_by_pair.get((einsp_nr, e_art_nr))

            retail_price: float | None = None
            net_price: float | None = None
            in_stock = False
            stock_status = "unavailable"
            stock_label = "Нема на залиха"

            if erp:
                in_stock, stock_status, stock_label = self._classify_stock(
                    str(erp.get("AvailStateUrl") or ""),
                    str(erp.get("AvailStateText") or ""),
                )
                preise = (erp.get("Preisdaten") or {}).get("Preise") or []
                for pr in preise:
                    ptype = pr.get("PriceType")
                    pval = self._parse_price(str(pr.get("Value") or ""))
                    if pval is None:
                        continue
                    if ptype == 5 and retail_price is None:
                        retail_price = pval
                    elif ptype == 4 and net_price is None:
                        net_price = pval
                    elif retail_price is None:
                        retail_price = pval

            regular_price = retail_price or net_price
            has_rabat = bool(
                article_id
                and regular_price is not None
                and net_price is not None
                and net_price < regular_price
            )
            if has_rabat and regular_price and net_price:
                pct = round((1.0 - (net_price / regular_price)) * 100)
                self._rabat_cache[article_id] = {
                    "product_id": article_id,
                    "status": True,
                    "percent_rabat": pct,
                    "regular_price": regular_price,
                    "rabat_price": net_price,
                    "rabat_price_display": f"{net_price:.2f} ден.",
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
                    "image_url": "",
                    "brand_logo_url": "",
                    "source_url": self.default_login_url,
                }
            )

        items.sort(
            key=lambda it: (
                0 if it["in_stock"] else (1 if it["price"] is not None else 2),
                it["price"] if it["price"] is not None else float("inf"),
            )
        )
        return self.tag_items(items)

    def _fetch_erp_infos(self, sp: BeautifulSoup, page_url: str) -> tuple[str, list[dict[str, Any]]]:
        qs = parse_qs(urlparse(page_url).query)
        sid = (qs.get("10") or [""])[0]
        verf_el = sp.find("input", {"id": "al_anzeigeart_async_verfids"})
        verf_ids = [
            x for x in (verf_el.get("value", "").split("|") if verf_el else []) if x
        ][: self.max_erp_items]

        if not sid or not verf_ids:
            return sid, []

        req_items: list[dict[str, Any]] = []
        for vid in verf_ids:
            el = sp.find(id=vid)
            if not el:
                continue
            req_items.append(
                {
                    "EinspNr": el.get("einspnr") or el.get("EinspNr") or "",
                    "EArtNr": el.get("eartnr") or el.get("EArtNr") or "",
                    "KArtNr": el.get("kartnr") or el.get("KArtNr") or "",
                    "GenArtNr": el.get("genartnr") or el.get("GenArtNr") or "",
                    "Menge": el.get("menge") or el.get("Menge") or "1",
                    "ExtSysID": el.get("extsysid") or el.get("ExtSysID") or "",
                    "KArtPrio": el.get("kartprio") or el.get("KArtPrio") or "",
                    "AdditionalArticleInfo": "4:1",
                    "Position": "",
                    "Description": "",
                }
            )

        all_erp: list[dict[str, Any]] = []
        erp_url = "https://web1.carparts-cat.com/WSVC/ERP/ErpAppWSVC.asmx/GetErpInfosAL"
        for i in range(0, len(req_items), self.erp_batch_size):
            chunk = req_items[i : i + self.erp_batch_size]
            try:
                resp = self._session.post(
                    erp_url,
                    json={"_sessionID": sid, "_requestErpData": chunk, "sprachNr": 25},
                    headers={
                        "Content-Type": "application/json; charset=utf-8",
                        "Referer": page_url,
                    },
                    timeout=self.timeout,
                )
                if resp.status_code == 200:
                    d = resp.json().get("d")
                    if isinstance(d, list):
                        all_erp.extend(d)
            except requests.RequestException:
                continue

        return sid, all_erp

    def _run_search(self, number: str, cache_ttl: float = 120.0) -> list[dict[str, Any]]:
        cleaned = number.strip()
        cache_key = re.sub(r"\s+", "", cleaned).lower()
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1]

        with self._lock:
            if not self._logged_in or not self._catalog_html:
                self._login()

            for attempt in range(2):
                soup_cat = BeautifulSoup(self._catalog_html, "lxml")
                btn = soup_cat.find("input", {"id": "tp_articlesearch_articleSearch_imgBtn"})
                if not btn or not btn.get("url"):
                    self._login()
                    continue

                btn_url = urljoin(self._catalog_url, btn["url"])
                pl_search = self._hidden_fields(soup_cat)
                pl_search["tp_articlesearch$txt_articleSearch"] = cleaned
                pl_search["tp_articlesearch$articleSearch_imgBtn.x"] = "8"
                pl_search["tp_articlesearch$articleSearch_imgBtn.y"] = "8"

                r_srch = self._session.post(
                    btn_url,
                    data=pl_search,
                    headers={"Referer": self._catalog_url},
                    allow_redirects=True,
                    timeout=self.timeout,
                )
                if r_srch.status_code == 429:
                    raise ScraperRateLimitError(f"Премногу барања кон {self.source_name}.")
                r_srch.raise_for_status()

                if "Login.aspx" in r_srch.url:
                    if attempt == 0:
                        self._login()
                        continue
                    raise ScraperAuthError(f"Сесијата на {self.source_name} истече.")

                sp = BeautifulSoup(r_srch.text, "lxml")
                sid, erp_records = self._fetch_erp_infos(sp, r_srch.url)
                items = self._parse_and_enrich(r_srch.text, r_srch.url, sid, erp_records)
                self._search_cache[cache_key] = (now, items)
                return items

        return []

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
        all_items = self._run_search(cleaned)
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
