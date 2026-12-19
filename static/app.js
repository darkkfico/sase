const state = {
  query: "",
  kind: "0", // 0 = Било кој број по дифолт (работи за ОЕ и за сите броеви)
  page: 1,
  supplierId: "",
  partId: "",
  inStockOnly: false,
  sortBy: "default",
  availableSources: [],
  selectedSources: [],
  activeSourceTab: "all",
  sourceResults: [],
  items: [],
  pagination: { current_page: 1, total_pages: 0, has_prev: false, has_next: false },
  lastMeta: null,
  rabatCache: new Map(),
  extraCache: new Map(),
  recentKey: "proleter_recent_oe_v1",
  deselectedSourcesKey: "parts_deselected_sources_v1",
};

const THEME_KEY = "parts_theme_v1";

const els = {
  statusBadge: document.getElementById("statusBadge"),
  themeToggleBtn: document.getElementById("themeToggleBtn"),
  searchForm: document.getElementById("searchForm"),
  oeInput: document.getElementById("oeInput"),
  clearBtn: document.getElementById("clearBtn"),
  searchBtn: document.getElementById("searchBtn"),
  segBtns: document.querySelectorAll(".seg-btn"),
  inStockOnly: document.getElementById("inStockOnly"),
  sourcesBar: document.getElementById("sourcesBar"),
  recentSearches: document.getElementById("recentSearches"),
  errorBanner: document.getElementById("errorBanner"),
  sourceWarnings: document.getElementById("sourceWarnings"),
  sourceTabs: document.getElementById("sourceTabs"),
  toolbar: document.getElementById("toolbar"),
  resultsMeta: document.getElementById("resultsMeta"),
  sortSelect: document.getElementById("sortSelect"),
  supplierFilter: document.getElementById("supplierFilter"),
  partFilter: document.getElementById("partFilter"),
  loadAllRabatBtn: document.getElementById("loadAllRabatBtn"),
  exportCsvBtn: document.getElementById("exportCsvBtn"),
  exportJsonBtn: document.getElementById("exportJsonBtn"),
  loadingState: document.getElementById("loadingState"),
  emptyState: document.getElementById("emptyState"),
  emptyTitle: document.getElementById("emptyTitle"),
  emptyMessage: document.getElementById("emptyMessage"),
  fallbackAnyBtn: document.getElementById("fallbackAnyBtn"),
  resultsList: document.getElementById("resultsList"),
  pagination: document.getElementById("pagination"),
  toast: document.getElementById("toast"),
};

function showToast(msg) {
  els.toast.textContent = msg;
  els.toast.classList.remove("hidden");
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => els.toast.classList.add("hidden"), 2400);
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function cacheKey(sourceId, id) {
  return `${sourceId || "proleter"}:${id}`;
}

/* Последни пребарувања */
function getRecent() {
  try {
    return JSON.parse(localStorage.getItem(state.recentKey) || "[]");
  } catch {
    return [];
  }
}

function addRecent(term) {
  const cleaned = term.trim();
  if (!cleaned) return;
  const list = [cleaned, ...getRecent().filter((x) => x.toLowerCase() !== cleaned.toLowerCase())].slice(0, 8);
  try {
    localStorage.setItem(state.recentKey, JSON.stringify(list));
  } catch {}
  renderRecent();
}

function renderRecent() {
  const list = getRecent();
  if (!list.length) {
    els.recentSearches.classList.add("hidden");
    return;
  }
  els.recentSearches.innerHTML =
    `<span class="recent-label">Последни:</span>` +
    list.map((term) => `<button type="button" class="recent-chip" data-term="${escapeHtml(term)}">${escapeHtml(term)}</button>`).join("");
  els.recentSearches.classList.remove("hidden");
}

/* Избор на веб-страници (чува само рачно исклучени извори, па секој нов сајт е вклучен по дифолт) */
function saveSelectedSources() {
  try {
    const configuredIds = state.availableSources.filter((s) => s.configured).map((s) => s.id);
    const deselected = configuredIds.filter((id) => !state.selectedSources.includes(id));
    localStorage.setItem(state.deselectedSourcesKey, JSON.stringify(deselected));
  } catch {}
}

function renderSourcesBar() {
  const sources = state.availableSources;
  if (!sources.length) {
    els.sourcesBar.classList.add("hidden");
    return;
  }

  const configuredIds = sources.filter((s) => s.configured).map((s) => s.id);
  const allSelected =
    configuredIds.length > 0 && configuredIds.every((id) => state.selectedSources.includes(id));

  const allBtnHtml =
    sources.length > 1
      ? `<button type="button" class="source-toggle ${allSelected ? "active" : ""}" data-source-id="__all__">Сите (${configuredIds.length})</button>`
      : "";

  const pillsHtml = sources
    .map((s) => {
      const isActive = state.selectedSources.includes(s.id);
      const disabledAttr = s.configured ? "" : "disabled";
      const title = s.configured
        ? `${s.name} (${s.url})`
        : `${s.name} — недостасуваат податоци во .env`;
      return `
        <button
          type="button"
          class="source-toggle ${isActive ? "active" : ""}"
          style="--source-color:${escapeHtml(s.color || "#3b82f6")}"
          data-source-id="${escapeHtml(s.id)}"
          title="${escapeHtml(title)}"
          ${disabledAttr}
        >
          <span class="source-dot"></span>
          <span>${escapeHtml(s.name)}</span>
        </button>
      `;
    })
    .join("");

  els.sourcesBar.innerHTML = `<span class="sources-label">Веб-страници:</span>${allBtnHtml}${pillsHtml}`;
  els.sourcesBar.classList.remove("hidden");
}

/* Проверка на статус и вчитување извори */
async function checkHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    state.availableSources = data.sources || [];

    const configuredIds = state.availableSources.filter((s) => s.configured).map((s) => s.id);
    let deselected = [];
    try {
      deselected = JSON.parse(localStorage.getItem(state.deselectedSourcesKey) || "[]");
    } catch {}
    const selected = configuredIds.filter((id) => !deselected.includes(id));
    state.selectedSources = selected.length ? selected : configuredIds;

    renderSourcesBar();

    if (data.configured_sources > 0) {
      const label =
        data.total_sources === 1
          ? "Подготвено · 1 активен извор"
          : `Подготвено · ${data.configured_sources}/${data.total_sources} активни извори`;
      els.statusBadge.textContent = label;
      els.statusBadge.className = "status-badge status-ok";
    } else {
      els.statusBadge.textContent = "Недостасуваат податоци во .env";
      els.statusBadge.className = "status-badge status-warn";
    }
  } catch {
    els.statusBadge.textContent = "Серверот не е достапен";
    els.statusBadge.className = "status-badge status-warn";
  }
}

function setLoading(loading) {
  els.searchBtn.disabled = loading;
  els.searchBtn.querySelector(".btn-label").textContent = loading ? "Се пребарува…" : "Барај дел";
  els.loadingState.classList.toggle("hidden", !loading);
  if (loading) {
    els.errorBanner.classList.add("hidden");
    els.sourceWarnings.classList.add("hidden");
    els.emptyState.classList.add("hidden");
    els.resultsList.innerHTML = "";
    els.pagination.classList.add("hidden");
  }
}

function showError(message) {
  els.errorBanner.textContent = message;
  els.errorBanner.classList.remove("hidden");
}

function populateSelect(selectEl, options, defaultLabel, currentValue) {
  selectEl.innerHTML = `<option value="">${escapeHtml(defaultLabel)}</option>`;
  for (const opt of options || []) {
    const o = document.createElement("option");
    o.value = opt.id;
    o.textContent = opt.name;
    if (opt.id === currentValue) o.selected = true;
    selectEl.appendChild(o);
  }
}

async function runSearch({ resetFilters = true, page = 1 } = {}) {
  const oe = els.oeInput.value.trim();
  if (oe.length < 2) {
    showError("Внесете најмалку 2 карактери за ОЕ бројот.");
    els.oeInput.focus();
    return;
  }

  if (!state.selectedSources.length) {
    showError("Изберете барем една веб-страница за пребарување.");
    return;
  }

  state.query = oe;
  state.page = page;
  if (resetFilters) {
    state.supplierId = "";
    state.partId = "";
    state.activeSourceTab = "all";
  }

  setLoading(true);
  addRecent(oe);

  const params = new URLSearchParams({
    oe: state.query,
    sources: state.selectedSources.join(","),
    kind: state.kind,
    page: String(state.page),
    supplier_id: state.supplierId,
    part_id: state.partId,
    include_filters: resetFilters ? "true" : "false",
    in_stock_only: String(state.inStockOnly),
  });

  try {
    const resp = await fetch(`/api/search?${params.toString()}`);
    if (resp.status === 401) {
      window.location.href = "/login";
      return;
    }
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.detail || `Барањето не успеа (${resp.status})`);
    }

    state.items = data.items || [];
    state.sourceResults = data.source_results || [];
    state.pagination = data.pagination || { current_page: 1, total_pages: 0 };
    state.lastMeta = data;

    // Show per-source warnings if any website failed while others succeeded
    const failedSources = state.sourceResults.filter((s) => s.status === "error");
    if (failedSources.length) {
      els.sourceWarnings.innerHTML = failedSources
        .map((s) => `<strong>${escapeHtml(s.source_name)}:</strong> ${escapeHtml(s.error)}`)
        .join("<br />");
      els.sourceWarnings.classList.remove("hidden");
    } else {
      els.sourceWarnings.classList.add("hidden");
    }

    const hasFilters = Boolean(data.filters && (data.filters.suppliers?.length || data.filters.parts?.length));
    els.supplierFilter.classList.toggle("hidden", !hasFilters);
    els.partFilter.classList.toggle("hidden", !hasFilters);
    if (resetFilters && data.filters) {
      populateSelect(els.supplierFilter, data.filters.suppliers, "Сите производители", state.supplierId);
      populateSelect(els.partFilter, data.filters.parts, "Сите категории", state.partId);
    }

    renderSourceTabs();
    renderResults();
  } catch (err) {
    showError(err.message || "Настана грешка при пребарувањето.");
    els.toolbar.classList.add("hidden");
    els.sourceTabs.classList.add("hidden");
  } finally {
    setLoading(false);
  }
}

function renderSourceTabs() {
  const results = state.sourceResults;
  if (!results.length || results.length <= 1) {
    els.sourceTabs.classList.add("hidden");
    return;
  }

  const totalCount = state.items.length;
  const allTab = `
    <button type="button" class="source-tab ${state.activeSourceTab === "all" ? "active" : ""}" data-tab="all">
      <span>Сите веб-страници</span>
      <span class="source-tab-count">${totalCount}</span>
    </button>
  `;

  const perSourceTabs = results
    .map((r) => {
      const isActive = state.activeSourceTab === r.source_id;
      const badge =
        r.status === "error"
          ? `<span class="source-tab-count source-tab-err">Грешка</span>`
          : `<span class="source-tab-count">${r.count}</span>`;
      return `
        <button
          type="button"
          class="source-tab ${isActive ? "active" : ""}"
          style="--source-color:${escapeHtml(r.source_color || "#3b82f6")}"
          data-tab="${escapeHtml(r.source_id)}"
        >
          <span class="source-dot"></span>
          <span>${escapeHtml(r.source_name)}</span>
          ${badge}
        </button>
      `;
    })
    .join("");

  els.sourceTabs.innerHTML = allTab + perSourceTabs;
  els.sourceTabs.classList.remove("hidden");
}

function getVisibleItems() {
  let list =
    state.activeSourceTab === "all"
      ? [...state.items]
      : state.items.filter((it) => it.source_id === state.activeSourceTab);

  if (state.sortBy === "price_asc") {
    list.sort((a, b) => (a.price ?? Infinity) - (b.price ?? Infinity));
  } else if (state.sortBy === "price_desc") {
    list.sort((a, b) => (b.price ?? -1) - (a.price ?? -1));
  } else if (state.sortBy === "source") {
    list.sort((a, b) => (a.source_name || "").localeCompare(b.source_name || ""));
  }
  return list;
}

function renderResults() {
  const metaData = state.lastMeta;
  const items = getVisibleItems();
  const totalPages = state.pagination.total_pages || 1;
  const curPage = state.pagination.current_page || 1;

  if (!items.length) {
    els.toolbar.classList.toggle("hidden", state.items.length === 0);
    els.resultsList.innerHTML = "";
    els.pagination.classList.add("hidden");
    if (state.inStockOnly) {
      els.emptyTitle.textContent = `Нема делови на залиха за „${state.query}“`;
      els.emptyMessage.textContent =
        "Исклучете „Само на залиха“ за да ги видите и деловите без залиха, или обидете се со друг број.";
      els.fallbackAnyBtn.classList.add("hidden");
    } else {
      els.emptyTitle.textContent = `Не се пронајдени делови за „${state.query}“`;
      els.emptyMessage.textContent =
        state.kind === "3"
          ? "Нема точно совпаѓање по ОЕ број. Обидете се со пребарување во „Било кој број“ (фабрички, заменски, споредбен)."
          : "Проверете го форматот на бројот или обидете се со друг ОЕ / фабрички број.";
      els.fallbackAnyBtn.classList.toggle("hidden", state.kind === "0");
    }
    els.emptyState.classList.remove("hidden");
    return;
  }

  els.emptyState.classList.add("hidden");
  els.toolbar.classList.remove("hidden");

  const inStockCount = items.filter((x) => x.in_stock).length;
  const elapsed = metaData && metaData.elapsed_ms ? ` · ${metaData.elapsed_ms} ms` : "";
  const sourceCount = state.sourceResults.length || 1;
  const sourceLabel = sourceCount > 1 ? ` од ${sourceCount} веб-страници` : "";

  if (state.inStockOnly && state.activeSourceTab === "all" && metaData && typeof metaData.total_items === "number") {
    els.resultsMeta.innerHTML =
      `Прикажани <strong>${items.length}</strong> од вкупно <strong>${metaData.total_items}</strong> делови на залиха${sourceLabel} ` +
      `· Страна <strong>${curPage}</strong> од <strong>${totalPages}</strong>${elapsed}`;
  } else {
    els.resultsMeta.innerHTML =
      `Прикажани <strong>${items.length}</strong> делови${sourceLabel} ` +
      `(<strong>${inStockCount}</strong> на залиха на оваа страна) · Страна <strong>${curPage}</strong> од <strong>${totalPages}</strong>${elapsed}`;
  }

  const anyRabat = items.some((it) => it.has_rabat && it.product_id);
  els.loadAllRabatBtn.classList.toggle("hidden", !anyRabat);

  els.resultsList.innerHTML = items.map(renderCard).join("");
  renderPagination();
}

function renderCard(item) {
  const sourceId = item.source_id || "proleter";
  const sourceName = item.source_name || "Пролетер АС";
  const sourceColor = item.source_color || "#3b82f6";

  const statusClass =
    item.stock_status === "in_stock"
      ? "in-stock"
      : item.stock_status === "out_of_stock"
      ? "out-of-stock"
      : "unavailable";

  const pillClass =
    item.stock_status === "in_stock"
      ? "stock-in"
      : item.stock_status === "out_of_stock"
      ? "stock-out"
      : "stock-unavail";

  const rKey = item.product_id ? cacheKey(sourceId, item.product_id) : "";
  const eKey = item.article_id ? cacheKey(sourceId, item.article_id) : "";
  const cachedRabat = rKey ? state.rabatCache.get(rKey) : null;
  const cachedExtra = eKey ? state.extraCache.get(eKey) : null;

  const rabatHtml = cachedRabat && cachedRabat.rabat_price_display
    ? `
      <div class="rabat-box">
        <span class="rabat-badge">Рабат -${escapeHtml(cachedRabat.percent_rabat)}%</span>
        <span class="price-net">${escapeHtml(cachedRabat.rabat_price_display)}</span>
      </div>
    `
    : item.has_rabat && item.product_id
    ? `<button type="button" class="btn btn-secondary btn-sm rabat-btn" data-source-id="${escapeHtml(sourceId)}" data-product-id="${escapeHtml(item.product_id)}">Прикажи моја цена</button>`
    : "";

  const extraHtml = cachedExtra ? renderExtraPanel(cachedExtra) : "";

  return `
    <article class="part-card ${statusClass}" data-source-id="${escapeHtml(sourceId)}" data-article-id="${escapeHtml(item.article_id)}" data-product-id="${escapeHtml(item.product_id)}">
      <div class="part-card-body">
        <div class="part-media">
          <div class="part-thumb">
            ${
              item.image_url
                ? `<img src="${escapeHtml(item.image_url)}" alt="${escapeHtml(item.title)}" loading="lazy" onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'part-thumb-fallback',textContent:'Нема слика'}))" />`
                : `<span class="part-thumb-fallback">Нема слика</span>`
            }
          </div>
          ${
            item.brand_logo_url
              ? `<div class="brand-logo-wrap"><img src="${escapeHtml(item.brand_logo_url)}" alt="${escapeHtml(item.brand)}" loading="lazy" onerror="this.parentElement.remove()" /></div>`
              : ""
          }
        </div>

        <div class="part-info">
          <div class="part-header-row">
            <span class="source-pill" style="--source-color:${escapeHtml(sourceColor)}">
              <span class="source-dot"></span>
              ${escapeHtml(sourceName)}
            </span>
            <span class="brand-tag">${escapeHtml(item.brand || "Непознат бренд")}</span>
            ${
              item.part_number
                ? `<button type="button" class="part-number-btn copy-part-btn" data-copy="${escapeHtml(item.part_number)}" title="Кликнете за копирање на бројот">№ ${escapeHtml(item.part_number)}</button>`
                : ""
            }
          </div>
          <h3 class="part-title">${escapeHtml(item.title || `${item.brand} ${item.part_number}`)}</h3>
          <div class="part-actions">
            ${
              item.article_id
                ? `<button type="button" class="btn btn-secondary btn-sm details-btn" data-source-id="${escapeHtml(sourceId)}" data-article-id="${escapeHtml(item.article_id)}">${cachedExtra ? "Сокриј спецификации и ОЕ" : "Спецификации и ОЕ броеви"}</button>`
                : ""
            }
            <a class="btn btn-ghost btn-sm" href="${escapeHtml(item.source_url)}" target="_blank" rel="noopener noreferrer">Отвори на ${escapeHtml(sourceName)} ↗</a>
          </div>
        </div>

        <div class="part-pricing">
          <span class="stock-pill ${pillClass}">${escapeHtml(item.stock_label)}</span>
          <div class="price-block">
            <span class="price-label">Редовна цена</span>
            <span class="price-regular ${cachedRabat && cachedRabat.rabat_price_display ? "struck" : ""}">${escapeHtml(item.price_display)}</span>
          </div>
          <div class="rabat-slot">${rabatHtml}</div>
        </div>
      </div>
      <div class="extra-slot">${extraHtml}</div>
    </article>
  `;
}

function renderExtraPanel(extra) {
  const specs = extra.specifications || [];
  const oes = extra.oe_numbers || [];

  const specsHtml = specs.length
    ? `<div class="specs-grid">${specs
        .map(
          (s) => `
          <div class="spec-item">
            <span class="spec-key">${escapeHtml(s.key)}</span>
            <span class="spec-val">${escapeHtml(s.value)}</span>
          </div>`
        )
        .join("")}</div>`
    : `<p style="margin:0;color:var(--text-muted);font-size:0.85rem;">Нема наведени технички спецификации.</p>`;

  const oeHtml = oes.length
    ? `<div class="oe-chips">${oes
        .map((oe) => `<button type="button" class="oe-chip" data-oe="${escapeHtml(oe)}" title="Пребарај го овој ОЕ број">${escapeHtml(oe)}</button>`)
        .join("")}</div>`
    : `<p style="margin:0;color:var(--text-muted);font-size:0.85rem;">Нема наведени ОЕ броеви.</p>`;

  return `
    <div class="part-extra">
      <div>
        <h4 class="extra-section-title">Спецификации</h4>
        ${specsHtml}
      </div>
      <div>
        <h4 class="extra-section-title">Вкрстени ОЕ броеви (кликнете за пребарување)</h4>
        ${oeHtml}
      </div>
    </div>
  `;
}

function renderPagination() {
  const { current_page: cur, total_pages: total } = state.pagination;
  if (!total || total <= 1) {
    els.pagination.classList.add("hidden");
    return;
  }

  const pages = [];
  const start = Math.max(1, cur - 2);
  const end = Math.min(total, cur + 2);
  if (start > 1) pages.push(1);
  if (start > 2) pages.push("...");
  for (let p = start; p <= end; p++) pages.push(p);
  if (end < total - 1) pages.push("...");
  if (end < total) pages.push(total);

  els.pagination.innerHTML = `
    <button type="button" class="page-btn" data-page="${cur - 1}" ${cur <= 1 ? "disabled" : ""}>← Претходна</button>
    ${pages
      .map((p) =>
        p === "..."
          ? `<span style="color:var(--text-muted);padding:0 4px;">…</span>`
          : `<button type="button" class="page-btn ${p === cur ? "active" : ""}" data-page="${p}">${p}</button>`
      )
      .join("")}
    <button type="button" class="page-btn" data-page="${cur + 1}" ${cur >= total ? "disabled" : ""}>Следна →</button>
  `;
  els.pagination.classList.remove("hidden");
}

async function fetchRabat(sourceId, productId, btnEl) {
  if (!productId) return;
  const key = cacheKey(sourceId, productId);
  if (state.rabatCache.has(key)) return;

  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "Се вчитува…";
  }
  try {
    const resp = await fetch(
      `/api/source/${encodeURIComponent(sourceId)}/rabat/${encodeURIComponent(productId)}`
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Не можеше да се вчита цената со рабат");
    state.rabatCache.set(key, data);

    const card = els.resultsList.querySelector(
      `.part-card[data-source-id="${CSS.escape(sourceId)}"][data-product-id="${CSS.escape(productId)}"]`
    );
    if (card && data.rabat_price_display) {
      const reg = card.querySelector(".price-regular");
      if (reg) reg.classList.add("struck");
      const slot = card.querySelector(".rabat-slot");
      if (slot) {
        slot.innerHTML = `
          <div class="rabat-box">
            <span class="rabat-badge">Рабат -${escapeHtml(data.percent_rabat)}%</span>
            <span class="price-net">${escapeHtml(data.rabat_price_display)}</span>
          </div>
        `;
      }
    }
  } catch (err) {
    showToast(err.message || "Не можеше да се вчита цената");
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = "Прикажи моја цена";
    }
  }
}

async function toggleDetails(sourceId, articleId, btnEl) {
  const card = els.resultsList.querySelector(
    `.part-card[data-source-id="${CSS.escape(sourceId)}"][data-article-id="${CSS.escape(articleId)}"]`
  );
  if (!card) return;
  const slot = card.querySelector(".extra-slot");
  if (!slot) return;

  if (slot.innerHTML.trim() !== "") {
    slot.innerHTML = "";
    btnEl.textContent = "Спецификации и ОЕ броеви";
    return;
  }

  const key = cacheKey(sourceId, articleId);
  if (state.extraCache.has(key)) {
    slot.innerHTML = renderExtraPanel(state.extraCache.get(key));
    btnEl.textContent = "Сокриј спецификации и ОЕ";
    return;
  }

  btnEl.disabled = true;
  btnEl.textContent = "Се вчитува…";
  try {
    const resp = await fetch(
      `/api/source/${encodeURIComponent(sourceId)}/article/${encodeURIComponent(articleId)}`
    );
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || "Не можеше да се вчитаат деталите");
    state.extraCache.set(key, data);
    slot.innerHTML = renderExtraPanel(data);
    btnEl.textContent = "Сокриј спецификации и ОЕ";
  } catch (err) {
    showToast(err.message || "Не можеше да се вчитаат спецификациите");
    btnEl.textContent = "Спецификации и ОЕ броеви";
  } finally {
    btnEl.disabled = false;
  }
}

function triggerExport(format) {
  if (!state.query) return;
  const exportSources =
    state.activeSourceTab === "all" ? state.selectedSources.join(",") : state.activeSourceTab;
  const params = new URLSearchParams({
    oe: state.query,
    sources: exportSources,
    kind: state.kind,
    page: String(state.page),
    supplier_id: state.supplierId,
    part_id: state.partId,
    in_stock_only: String(state.inStockOnly),
    format,
  });
  window.location.href = `/api/export?${params.toString()}`;
}

/* Настани */
els.searchForm.addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch({ resetFilters: true, page: 1 });
});

els.oeInput.addEventListener("input", () => {
  els.clearBtn.classList.toggle("hidden", !els.oeInput.value);
});

els.clearBtn.addEventListener("click", () => {
  els.oeInput.value = "";
  els.clearBtn.classList.add("hidden");
  els.oeInput.focus();
});

els.segBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    els.segBtns.forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.kind = btn.dataset.kind;
    if (els.oeInput.value.trim().length >= 2) {
      runSearch({ resetFilters: true, page: 1 });
    }
  });
});

els.inStockOnly.addEventListener("change", () => {
  state.inStockOnly = els.inStockOnly.checked;
  if (state.query || els.oeInput.value.trim().length >= 2) {
    runSearch({ resetFilters: false, page: 1 });
  }
});

els.sourcesBar.addEventListener("click", (e) => {
  const btn = e.target.closest(".source-toggle");
  if (!btn || btn.disabled) return;
  const sid = btn.dataset.sourceId;
  const configuredIds = state.availableSources.filter((s) => s.configured).map((s) => s.id);

  if (sid === "__all__") {
    state.selectedSources = [...configuredIds];
  } else {
    if (state.selectedSources.includes(sid)) {
      if (state.selectedSources.length === 1) {
        showToast("Мора да остане избрана барем една веб-страница.");
        return;
      }
      state.selectedSources = state.selectedSources.filter((x) => x !== sid);
    } else {
      state.selectedSources = [...state.selectedSources, sid];
    }
  }
  saveSelectedSources();
  renderSourcesBar();
  if (state.query) {
    runSearch({ resetFilters: true, page: 1 });
  }
});

els.sourceTabs.addEventListener("click", (e) => {
  const tab = e.target.closest(".source-tab");
  if (!tab) return;
  state.activeSourceTab = tab.dataset.tab;
  renderSourceTabs();
  renderResults();
});

els.sortSelect.addEventListener("change", () => {
  state.sortBy = els.sortSelect.value;
  if (state.items.length) renderResults();
});

els.recentSearches.addEventListener("click", (e) => {
  const chip = e.target.closest(".recent-chip");
  if (!chip) return;
  els.oeInput.value = chip.dataset.term;
  els.clearBtn.classList.remove("hidden");
  runSearch({ resetFilters: true, page: 1 });
});

els.supplierFilter.addEventListener("change", () => {
  state.supplierId = els.supplierFilter.value;
  runSearch({ resetFilters: false, page: 1 });
});

els.partFilter.addEventListener("change", () => {
  state.partId = els.partFilter.value;
  runSearch({ resetFilters: false, page: 1 });
});

els.fallbackAnyBtn.addEventListener("click", () => {
  state.kind = "0";
  els.segBtns.forEach((b) => b.classList.toggle("active", b.dataset.kind === "0"));
  runSearch({ resetFilters: true, page: 1 });
});

els.loadAllRabatBtn.addEventListener("click", async () => {
  const visible = getVisibleItems();
  const targets = visible.filter(
    (it) => it.has_rabat && it.product_id && !state.rabatCache.has(cacheKey(it.source_id, it.product_id))
  );
  if (!targets.length) {
    showToast("Сите достапни цени со рабат се веќе вчитани.");
    return;
  }
  els.loadAllRabatBtn.disabled = true;
  els.loadAllRabatBtn.textContent = `Се вчитува (${targets.length})…`;
  for (const item of targets) {
    const sid = item.source_id || "proleter";
    const btn = els.resultsList.querySelector(
      `.rabat-btn[data-source-id="${CSS.escape(sid)}"][data-product-id="${CSS.escape(item.product_id)}"]`
    );
    await fetchRabat(sid, item.product_id, btn);
  }
  els.loadAllRabatBtn.disabled = false;
  els.loadAllRabatBtn.textContent = "Прикажи мои цени";
});

els.exportCsvBtn.addEventListener("click", () => triggerExport("csv"));
els.exportJsonBtn.addEventListener("click", () => triggerExport("json"));

els.resultsList.addEventListener("click", (e) => {
  const copyBtn = e.target.closest(".copy-part-btn");
  if (copyBtn) {
    navigator.clipboard?.writeText(copyBtn.dataset.copy);
    showToast(`Копирано: ${copyBtn.dataset.copy}`);
    return;
  }

  const rabatBtn = e.target.closest(".rabat-btn");
  if (rabatBtn) {
    fetchRabat(rabatBtn.dataset.sourceId || "proleter", rabatBtn.dataset.productId, rabatBtn);
    return;
  }

  const detailsBtn = e.target.closest(".details-btn");
  if (detailsBtn) {
    toggleDetails(detailsBtn.dataset.sourceId || "proleter", detailsBtn.dataset.articleId, detailsBtn);
    return;
  }

  const oeChip = e.target.closest(".oe-chip");
  if (oeChip) {
    els.oeInput.value = oeChip.dataset.oe;
    els.clearBtn.classList.remove("hidden");
    state.kind = "0";
    els.segBtns.forEach((b) => b.classList.toggle("active", b.dataset.kind === "0"));
    runSearch({ resetFilters: true, page: 1 });
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
});

els.pagination.addEventListener("click", (e) => {
  const btn = e.target.closest(".page-btn");
  if (!btn || btn.disabled) return;
  const nextPage = Number(btn.dataset.page);
  if (Number.isFinite(nextPage) && nextPage >= 1) {
    runSearch({ resetFilters: false, page: nextPage });
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
});

function applyTheme(theme) {
  if (theme === "dark") {
    document.documentElement.setAttribute("data-theme", "dark");
    if (els.themeToggleBtn) els.themeToggleBtn.textContent = "☀️ Светла";
  } else {
    document.documentElement.removeAttribute("data-theme");
    if (els.themeToggleBtn) els.themeToggleBtn.textContent = "🌙 Темна";
  }
}

function initTheme() {
  let saved = "light";
  try {
    if (localStorage.getItem(THEME_KEY) === "dark") saved = "dark";
  } catch {}
  applyTheme(saved);
  if (els.themeToggleBtn) {
    els.themeToggleBtn.addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      try {
        localStorage.setItem(THEME_KEY, next);
      } catch {}
      applyTheme(next);
    });
  }
}

initTheme();
renderRecent();
checkHealth();
