"""FastAPI backend for multi-website Auto Parts OE Number Search."""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from scrapers import get_source, list_sources, resolve_sources
from scrapers.base import BaseScraper, ScraperAuthError, ScraperRateLimitError
from script import ARTICLE_KINDS

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

load_dotenv(BASE_DIR / ".env", override=False)

SESSION_COOKIE_NAME = "parts_session"
SESSION_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 days
_FALLBACK_SECRET = secrets.token_urlsafe(32)
PUBLIC_PATHS = {
    "/health",
    "/login",
    "/logout",
    "/favicon.ico",
    "/static/style.css",
    "/static/logo.png",
    "/static/favicon.png",
}

app = FastAPI(
    title="Автоделови — Пребарување по ОЕ број (повеќе веб-страници)",
    version="2.0.0",
)


def _get_cors_origins() -> list[str]:
    origins: list[str] = []
    for env_name in ("FRONTEND_URL", "CORS_ORIGINS"):
        raw = os.getenv(env_name, "").strip()
        if raw:
            for item in raw.split(","):
                cleaned = item.strip().rstrip("/")
                if cleaned and cleaned not in origins:
                    origins.append(cleaned)
    return origins


_cors_origins = _get_cors_origins()
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _get_auth_secret() -> bytes:
    return (os.getenv("APP_AUTH_SECRET", "").strip() or _FALLBACK_SECRET).encode("utf-8")


def _create_session_token(username: str) -> str:
    exp = int(time.time()) + SESSION_TTL_SECONDS
    payload = base64.urlsafe_b64encode(f"{username}:{exp}".encode("utf-8")).decode("ascii")
    sig = hmac.new(_get_auth_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def _verify_session_token(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    payload, sig = token.rsplit(".", 1)
    expected = hmac.new(_get_auth_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        decoded = base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8")
        username, exp_str = decoded.rsplit(":", 1)
        if int(exp_str) < int(time.time()):
            return None
        return username
    except Exception:  # noqa: BLE001
        return None


def _verify_user_credentials(username: str, password: str) -> bool:
    expected_user = os.getenv("APP_AUTH_USERNAME", "").strip()
    expected_pass = os.getenv("APP_AUTH_PASSWORD", "")
    if not expected_user or not expected_pass:
        return False
    return hmac.compare_digest(username.strip(), expected_user) and hmac.compare_digest(
        password, expected_pass
    )


def _is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", "")
    return request.url.scheme == "https" or proto.lower() == "https"


@app.middleware("http")
async def require_login_middleware(request: Request, call_next: Any) -> Response:
    path = request.url.path
    if path in PUBLIC_PATHS:
        return await call_next(request)

    user = _verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))
    if user is None:
        if path.startswith("/api/"):
            return JSONResponse(status_code=401, content={"detail": "Потребна е најава."})
        return RedirectResponse(url="/login", status_code=302)

    request.state.user = user
    return await call_next(request)


def _require_source(source_id: str) -> BaseScraper:
    scraper = get_source(source_id.strip().lower())
    if scraper is None:
        raise HTTPException(status_code=404, detail=f"Непозната веб-страница: {source_id}")
    return scraper


def _run_single_source(
    scraper: BaseScraper,
    cleaned: str,
    kind: str,
    page: int,
    supplier_id: str,
    part_id: str,
    similar: bool,
    include_filters: bool,
    in_stock_only: bool,
    apply_site_filters: bool,
) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        res = scraper.search_by_number(
            number=cleaned,
            article_kind=kind,
            page=page,
            supplier_id=supplier_id if apply_site_filters else "",
            part_id=part_id if apply_site_filters else "",
            similar=similar,
            include_filters=include_filters and scraper.supports_filters,
            in_stock_only=in_stock_only,
        )
        return {
            "source_id": scraper.source_id,
            "source_name": scraper.source_name,
            "source_url": scraper.source_url,
            "source_color": scraper.source_color,
            "status": "ok",
            "error": None,
            "items": res.get("items", []),
            "count": len(res.get("items", [])),
            "total_items": res.get("total_items"),
            "pagination": res.get("pagination") or {
                "current_page": page,
                "total_pages": 0,
                "has_prev": False,
                "has_next": False,
            },
            "filters": res.get("filters"),
            "elapsed_ms": res.get("elapsed_ms", int((time.monotonic() - t0) * 1000)),
        }
    except ScraperAuthError as exc:
        err = f"Грешка при најава: {exc}"
    except ScraperRateLimitError as exc:
        err = f"Премногу барања (429): {exc}"
    except requests.RequestException as exc:
        err = f"Грешка при поврзување: {exc}"
    except Exception as exc:  # noqa: BLE001
        err = f"Грешка при пребарување: {exc}"

    return {
        "source_id": scraper.source_id,
        "source_name": scraper.source_name,
        "source_url": scraper.source_url,
        "source_color": scraper.source_color,
        "status": "error",
        "error": err,
        "items": [],
        "count": 0,
        "total_items": 0,
        "pagination": {
            "current_page": page,
            "total_pages": 0,
            "has_prev": False,
            "has_next": False,
        },
        "filters": None,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }


def _aggregate_search(
    oe: str,
    sources_param: str,
    kind: str,
    page: int,
    supplier_id: str,
    part_id: str,
    similar: bool,
    include_filters: bool,
    in_stock_only: bool,
) -> dict[str, Any]:
    cleaned = oe.strip()
    if len(cleaned) < 2:
        raise HTTPException(status_code=400, detail="Внесете најмалку 2 карактери за ОЕ бројот.")

    selected = resolve_sources(sources_param)
    if not selected:
        raise HTTPException(status_code=400, detail="Нема избрани веб-страници за пребарување.")

    t0 = time.monotonic()
    apply_site_filters = len(selected) == 1

    # Preserve registry order in final output while executing in parallel
    results_by_id: dict[str, dict[str, Any]] = {}
    if len(selected) == 1:
        s = selected[0]
        results_by_id[s.source_id] = _run_single_source(
            s, cleaned, kind, page, supplier_id, part_id, similar, include_filters, in_stock_only, apply_site_filters
        )
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(selected))) as pool:
            futures = {
                pool.submit(
                    _run_single_source,
                    s,
                    cleaned,
                    kind,
                    page,
                    supplier_id,
                    part_id,
                    similar,
                    include_filters,
                    in_stock_only,
                    apply_site_filters,
                ): s.source_id
                for s in selected
            }
            for fut in as_completed(futures):
                sid = futures[fut]
                results_by_id[sid] = fut.result()

    ordered_results = [results_by_id[s.source_id] for s in selected]

    merged_items: list[dict[str, Any]] = []
    source_summaries: list[dict[str, Any]] = []
    max_total_pages = 0
    total_items_sum = 0
    all_have_total_items = True

    merged_suppliers: list[dict[str, str]] = []
    seen_suppliers: set[str] = set()
    merged_parts: list[dict[str, str]] = []
    seen_parts: set[str] = set()

    for r in ordered_results:
        merged_items.extend(r["items"])
        pg = r["pagination"]
        max_total_pages = max(max_total_pages, int(pg.get("total_pages") or 0))
        if r["total_items"] is None:
            all_have_total_items = False
        else:
            total_items_sum += int(r["total_items"])

        if r["filters"]:
            for sup in r["filters"].get("suppliers", []):
                key = f"{sup['id']}|{sup['name']}"
                if key not in seen_suppliers:
                    seen_suppliers.add(key)
                    merged_suppliers.append(sup)
            for pt in r["filters"].get("parts", []):
                key = f"{pt['id']}|{pt['name']}"
                if key not in seen_parts:
                    seen_parts.add(key)
                    merged_parts.append(pt)

        source_summaries.append(
            {
                "source_id": r["source_id"],
                "source_name": r["source_name"],
                "source_url": r["source_url"],
                "source_color": r["source_color"],
                "status": r["status"],
                "error": r["error"],
                "count": r["count"],
                "total_items": r["total_items"],
                "pagination": pg,
                "elapsed_ms": r["elapsed_ms"],
            }
        )

    # Sort combined results across multiple sites: in-stock first, then priced items, then rest
    if len(selected) > 1:
        merged_items.sort(
            key=lambda it: (
                0 if it.get("in_stock") else (1 if it.get("price") is not None else 2),
                it["price"] if it.get("price") is not None else float("inf"),
            )
        )

    current_page = min(page, max_total_pages) if max_total_pages else 1
    pagination = {
        "current_page": current_page,
        "total_pages": max_total_pages,
        "has_prev": current_page > 1,
        "has_next": current_page < max_total_pages,
    }

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    return {
        "query": cleaned,
        "article_kind": kind,
        "article_kind_label": ARTICLE_KINDS.get(kind, "OE Number"),
        "similar": similar,
        "in_stock_only": in_stock_only,
        "sources": [s.source_id for s in selected],
        "source_results": source_summaries,
        "items": merged_items,
        "count": len(merged_items),
        "total_items": total_items_sum if (in_stock_only and all_have_total_items) else None,
        "pagination": pagination,
        "filters": (
            {"suppliers": merged_suppliers, "parts": merged_parts}
            if include_filters and apply_site_filters
            else None
        ),
        "elapsed_ms": elapsed_ms,
    }


@app.get("/favicon.ico")
def serve_favicon() -> FileResponse:
    fav = STATIC_DIR / "favicon.png"
    if not fav.exists():
        raise HTTPException(status_code=404, detail="Favicon not found.")
    return FileResponse(fav, media_type="image/png")


@app.get("/login")
def login_page(request: Request) -> Response:
    if _verify_session_token(request.cookies.get(SESSION_COOKIE_NAME)):
        return RedirectResponse(url="/", status_code=302)
    login_html = STATIC_DIR / "login.html"
    if not login_html.exists():
        raise HTTPException(status_code=404, detail="Login page not found.")
    return FileResponse(login_html, headers={"Cache-Control": "no-cache"})


@app.post("/login")
async def login_submit(request: Request) -> Response:
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        body = await request.json()
        username = str(body.get("username") or "")
        password = str(body.get("password") or "")
        wants_json = True
    else:
        from urllib.parse import parse_qs

        raw_body = (await request.body()).decode("utf-8", errors="ignore")
        parsed = parse_qs(raw_body)
        username = (parsed.get("username") or [""])[0]
        password = (parsed.get("password") or [""])[0]
        wants_json = False

    if not _verify_user_credentials(username, password):
        if wants_json:
            return JSONResponse(
                status_code=401,
                content={"detail": "Погрешно корисничко име или лозинка."},
            )
        return RedirectResponse(url="/login?error=1", status_code=302)

    token = _create_session_token(username.strip())
    response: Response = (
        JSONResponse({"status": "ok", "username": username.strip()})
        if wants_json
        else RedirectResponse(url="/", status_code=302)
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
    )
    return response


@app.api_route("/logout", methods=["GET", "POST"])
def logout() -> RedirectResponse:
    response = RedirectResponse(url="/login", status_code=302)
    response.delete_cookie(key=SESSION_COOKIE_NAME)
    return response


@app.get("/")
def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend not found.")
    return FileResponse(index_path, headers={"Cache-Control": "no-cache"})


@app.get("/health")
def railway_health() -> dict[str, str]:
    """Lightweight liveness check for Railway / load balancers."""
    return {"status": "ok"}


@app.get("/api/sources")
def get_sources() -> dict[str, Any]:
    sources = list_sources()
    return {
        "sources": sources,
        "configured_count": sum(1 for s in sources if s["configured"]),
        "total_count": len(sources),
    }


@app.get("/api/health")
def health() -> dict[str, Any]:
    sources = list_sources()
    configured_count = sum(1 for s in sources if s["configured"])
    return {
        "status": "ok",
        "credentials_configured": configured_count > 0,
        "configured_sources": configured_count,
        "total_sources": len(sources),
        "sources": sources,
        "article_kinds": ARTICLE_KINDS,
    }


@app.get("/api/search")
def search_parts(
    oe: str = Query(..., min_length=1, description="ОЕ или фабрички број за пребарување"),
    sources: str = Query("all", description="Comma-separated source IDs or 'all'"),
    kind: str = Query("3", description="3=OE Number, 0=Any Number, 1=Article, 2=Replacement, 4=Comparison, 5=EAN"),
    page: int = Query(1, ge=1, le=200),
    supplier_id: str = Query("", description="Optional brand/supplier filter ID (single-source mode)"),
    part_id: str = Query("", description="Optional part category filter ID (single-source mode)"),
    similar: bool = Query(False, description="Enable similar number matching"),
    include_filters: bool = Query(True, description="Include brand & category filter lists"),
    in_stock_only: bool = Query(False, description="Return only in-stock items with accurate pagination"),
) -> dict[str, Any]:
    return _aggregate_search(
        oe=oe,
        sources_param=sources,
        kind=kind,
        page=page,
        supplier_id=supplier_id,
        part_id=part_id,
        similar=similar,
        include_filters=include_filters,
        in_stock_only=in_stock_only,
    )


@app.get("/api/source/{source_id}/article/{article_id}")
def get_source_article_details(source_id: str, article_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", article_id):
        raise HTTPException(status_code=400, detail="Невалиден article_id.")
    scraper = _require_source(source_id)
    try:
        return scraper.get_article_extra(article_id)
    except ScraperAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ScraperRateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Грешка при поврзување со {scraper.source_name}: {exc}") from exc


@app.get("/api/source/{source_id}/rabat/{product_id}")
def get_source_rabat(source_id: str, product_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", product_id):
        raise HTTPException(status_code=400, detail="Невалиден product_id.")
    scraper = _require_source(source_id)
    try:
        return scraper.get_rabat_price(product_id)
    except ScraperAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except ScraperRateLimitError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Грешка при поврзување со {scraper.source_name}: {exc}") from exc


@app.get("/api/source/{source_id}/proxy-image")
def proxy_source_image(source_id: str, path: str = Query(...)) -> Response:
    normalized = path.replace("\\", "/")
    if not normalized.startswith("/Content/images/") or ".." in normalized:
        raise HTTPException(status_code=400, detail="Невалидна патека до слика.")
    scraper = _require_source(source_id)
    try:
        data, content_type = scraper.fetch_image(normalized)
        return Response(
            content=data,
            media_type=content_type,
            headers={"Cache-Control": "public, max-age=86400"},
        )
    except (NotImplementedError, requests.RequestException) as exc:
        raise HTTPException(status_code=404, detail="Сликата не е пронајдена.") from exc


# Backwards-compatible single-source aliases (defaulting to proleter)
@app.get("/api/article/{article_id}")
def get_article_details(article_id: str) -> dict[str, Any]:
    return get_source_article_details("proleter", article_id)


@app.get("/api/rabat/{product_id}")
def get_rabat(product_id: str) -> dict[str, Any]:
    return get_source_rabat("proleter", product_id)


@app.get("/api/proxy-image")
def proxy_image(path: str = Query(...)) -> Response:
    return proxy_source_image("proleter", path)


@app.get("/api/export")
def export_results(
    oe: str = Query(..., min_length=2),
    sources: str = Query("all"),
    kind: str = Query("3"),
    page: int = Query(1, ge=1, le=200),
    supplier_id: str = Query(""),
    part_id: str = Query(""),
    similar: bool = Query(False),
    in_stock_only: bool = Query(False),
    format: str = Query("csv", pattern="^(csv|json)$"),
) -> StreamingResponse:
    res = _aggregate_search(
        oe=oe,
        sources_param=sources,
        kind=kind,
        page=page,
        supplier_id=supplier_id,
        part_id=part_id,
        similar=similar,
        include_filters=False,
        in_stock_only=in_stock_only,
    )

    safe_slug = re.sub(r"[^A-Za-z0-9_-]+", "_", oe.strip()).strip("_") or "parts"
    items = res["items"]

    if format == "json":
        payload = json.dumps(items, ensure_ascii=False, indent=2).encode("utf-8")
        return StreamingResponse(
            io.BytesIO(payload),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="delovi_{safe_slug}_p{page}.json"'},
        )

    buf = io.StringIO()
    fields = [
        "source_name",
        "brand",
        "part_number",
        "title",
        "price",
        "price_display",
        "in_stock",
        "stock_label",
        "article_id",
        "product_id",
        "image_url",
        "source_url",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(items)
    csv_bytes = buf.getvalue().encode("utf-8-sig")
    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="delovi_{safe_slug}_p{page}.csv"'},
    )


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT") or "8000")
    print(f"Starting server on {host}:{port}", flush=True)
    uvicorn.run(
        "app:app",
        host=host,
        port=port,
        reload=os.getenv("RELOAD", "false").lower() == "true",
    )
