"use strict";

const AUTH_SESSION_KEY = "grocery_auth_session";
const VALID_ROLES = {
  staff: "Staff",
  manager: "Manager",
  owner: "Owner",
};

const state = {
  user: null,
  healthData: null,
  products: [],
  suppliers: [],
  stock: [],
  purchaseOrders: [],
  suggestions: [],
  activeTab: "tab-panel-1",
  charts: new Map(),
  analyticsCache: null,
  analyticsLoadSeq: 0,
};

// ---------------------------------------------------------------------------
// Utilities & Session Helpers
// ---------------------------------------------------------------------------

function getActor() {
  return state.user?.role || "Manager";
}

function isStaffRole() {
  return state.user?.username === "staff";
}

function getStoredSession() {
  try {
    const raw = sessionStorage.getItem(AUTH_SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const username = String(parsed?.username || "").trim().toLowerCase();
    const expectedRole = VALID_ROLES[username];
    if (!expectedRole) return null;
    return { username, role: expectedRole };
  } catch {
    return null;
  }
}

function saveSession(user) {
  sessionStorage.setItem(AUTH_SESSION_KEY, JSON.stringify(user));
}

function clearSession() {
  sessionStorage.removeItem(AUTH_SESSION_KEY);
}

function escapeHtml(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function fmtNum(v, decimals = 2) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  return Number(v).toLocaleString("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function fmtCurrency(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  return "₹" + fmtNum(v, 2);
}

function fmtPct(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  return `${Number(v).toFixed(1)}%`;
}

function formatTimestamp(ts) {
  if (!ts) return "—";
  return String(ts).replace("T", " ").slice(0, 19);
}

async function apiFetch(url, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(state.user?.role ? { "X-Actor": state.user.role } : {}),
    ...(options.headers || {}),
  };
  const res = await fetch(url, {
    ...options,
    headers,
  });
  let body = null;
  const text = await res.text();
  if (text) {
    try {
      body = JSON.parse(text);
    } catch {
      body = { detail: text };
    }
  }
  if (!res.ok) {
    const detail = body?.detail || `HTTP ${res.status}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return body;
}

function hideGlobalAlert() {
  const banner = document.getElementById("global-alert");
  banner.hidden = true;
  banner.className = "alert-banner";
  document.getElementById("global-alert-title").textContent = "";
  document.getElementById("global-alert-msg").textContent = "";
}

function showGlobalAlert(type, title, msg) {
  const cleanMsg = String(msg ?? "").trim();
  if (!cleanMsg) {
    hideGlobalAlert();
    return;
  }
  const banner = document.getElementById("global-alert");
  banner.className = `alert-banner alert-${type}`;
  document.getElementById("global-alert-title").textContent = title ? `${title}: ` : "";
  document.getElementById("global-alert-msg").textContent = cleanMsg;
  banner.hidden = false;
}

function showInlineAlert(elId, type, msg) {
  const el = document.getElementById(elId);
  el.className = `inline-alert inline-alert-${type}`;
  el.textContent = msg;
  el.hidden = false;
}

function hideEl(elId) {
  if (elId === "global-alert") {
    hideGlobalAlert();
    return;
  }
  document.getElementById(elId).hidden = true;
}

function setButtonLoading(btn, loading, loadingLabel) {
  if (loading) {
    btn.dataset.origHtml = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = `<span class="spinner" aria-hidden="true"></span> ${escapeHtml(loadingLabel)}`;
  } else {
    btn.disabled = false;
    if (btn.dataset.origHtml) {
      btn.innerHTML = btn.dataset.origHtml;
    }
  }
}

// ---------------------------------------------------------------------------
// Chart.js Lifecycle Helpers
// ---------------------------------------------------------------------------

function destroyChart(key) {
  const existing = state.charts.get(key);
  if (existing) {
    existing.destroy();
    state.charts.delete(key);
  }
}

function createChart(key, canvasId, config) {
  destroyChart(key);
  const canvas = document.getElementById(canvasId);
  if (!canvas || typeof Chart === "undefined") return null;
  const instance = new Chart(canvas, config);
  state.charts.set(key, instance);
  return instance;
}

// ---------------------------------------------------------------------------
// Health & Navigation Tabs
// ---------------------------------------------------------------------------

function renderHealthStatus(data = state.healthData, errorMsg = null) {
  const pill = document.getElementById("health-pill");
  const text = document.getElementById("health-text");
  if (errorMsg) {
    pill.className = "health-pill health-err";
    pill.removeAttribute("title");
    text.textContent = isStaffRole() ? "System Offline" : `DB Offline: ${errorMsg}`;
    return;
  }
  if (!data) return;
  pill.className = "health-pill health-ok";
  if (isStaffRole()) {
    text.textContent = "System Online";
    pill.title = "Store services connected";
  } else {
    text.textContent = "MySQL + MongoDB Connected";
    pill.title = `MySQL (${data.mysql.database}) + MongoDB (${data.mongodb.database})`;
  }
}

async function loadHealth() {
  try {
    const data = await apiFetch("/api/health");
    state.healthData = data;
    renderHealthStatus(data, null);
  } catch (err) {
    state.healthData = null;
    renderHealthStatus(null, err.message);
  }
}

function setupTabs() {
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));
  const headingEl = document.getElementById("active-section-heading");

  function activateTab(tab) {
    const targetId = tab.dataset.tab;
    state.activeTab = targetId;

    tabs.forEach((t) => {
      const selected = t === tab;
      t.setAttribute("aria-selected", selected ? "true" : "false");
    });

    if (headingEl) {
      const labelEl = tab.querySelector(".tab-label");
      headingEl.textContent = (labelEl ? labelEl.textContent : tab.textContent).trim();
    }

    panels.forEach((p) => {
      const isTarget = p.id === targetId;
      p.hidden = !isTarget;
      if (isTarget) p.setAttribute("tabindex", "0");
      else p.removeAttribute("tabindex");
    });

    tab.scrollIntoView({ block: "nearest", inline: "nearest" });

    if (targetId === "tab-panel-4") {
      loadAndRenderAnalytics()
        .then(() => {
          requestAnimationFrame(() => {
            state.charts.forEach((chart) => chart.resize());
          });
        })
        .catch((err) => showGlobalAlert("error", "Analytics Load Error", err.message));
    }
  }

  tabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => activateTab(tab));
    tab.addEventListener("keydown", (e) => {
      let nextIdx = null;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") nextIdx = (idx + 1) % tabs.length;
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = tabs.length - 1;
      if (nextIdx !== null) {
        e.preventDefault();
        tabs[nextIdx].focus();
        activateTab(tabs[nextIdx]);
      }
    });
  });
}

// ---------------------------------------------------------------------------
// Tab 1: Billing (FEFO) & Inventory
// ---------------------------------------------------------------------------

function buildProductOptions(selectedId = null) {
  const batchCounts = new Map();
  state.stock.forEach((b) => {
    if (Number(b.days_to_expiry) >= 0 && Number(b.quantity_remaining) > 0) {
      batchCounts.set(b.product_id, (batchCounts.get(b.product_id) || 0) + 1);
    }
  });
  return state.products
    .map((p) => {
      const cnt = batchCounts.get(p.product_id) || 0;
      const multiTag = cnt >= 2 ? ` | ${cnt} batches` : "";
      return `<option value="${p.product_id}" ${
        String(selectedId) === String(p.product_id) ? "selected" : ""
      }>${escapeHtml(p.name)} (Stock: ${fmtNum(p.usable_stock, 1)} ${escapeHtml(p.unit)} | ${fmtCurrency(p.selling_price)}${multiTag})</option>`;
    })
    .join("");
}

function buildSaleLineRow(defaultProductId = null) {
  const row = document.createElement("div");
  row.className = "line-row";

  const prodOptions = buildProductOptions(defaultProductId);

  row.innerHTML = `
    <div class="field">
      <label>Product</label>
      <select class="sale-product" required>${prodOptions}</select>
    </div>
    <div class="field">
      <label>Quantity</label>
      <input type="number" class="sale-qty" step="0.01" min="0.01" value="1" required>
    </div>
    <div class="field">
      <label>Price Override</label>
      <input type="number" class="sale-price" step="0.01" min="0.01" placeholder="Default">
    </div>
    <button type="button" class="btn-remove" title="Remove item" aria-label="Remove cart item">&times;</button>
  `;

  row.querySelector(".btn-remove").addEventListener("click", () => {
    const container = document.getElementById("sale-lines");
    if (container.children.length > 1) row.remove();
  });

  return row;
}

function renderSaleLines() {
  const container = document.getElementById("sale-lines");
  if (!container.children.length && state.products.length) {
    container.appendChild(buildSaleLineRow(state.products[0].product_id));
  } else if (state.products.length) {
    Array.from(container.querySelectorAll(".sale-product")).forEach((sel) => {
      const currentVal = sel.value;
      sel.innerHTML = buildProductOptions(currentVal);
    });
  }
}

function renderStockTable() {
  const filter = (document.getElementById("stock-search").value || "").trim().toLowerCase();
  const rows = state.stock.filter(
    (b) =>
      !filter ||
      b.product_name.toLowerCase().includes(filter) ||
      b.supplier_name.toLowerCase().includes(filter) ||
      String(b.batch_id).includes(filter)
  );

  document.getElementById("stock-count-badge").textContent = `${rows.length} active batches`;
  const tbody = document.getElementById("stock-tbody");

  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="11" class="empty-cell">No active stock batches match filter.</td></tr>`;
    return;
  }

  tbody.innerHTML = rows
    .map((b) => {
      const d = Number(b.days_to_expiry);
      let badgeCls = "badge-green";
      let badgeText = `${d}d left`;
      let rowCls = "";
      if (d < 0) {
        badgeCls = "badge-red";
        badgeText = `Expired (${Math.abs(d)}d ago)`;
        rowCls = "row-danger";
      } else if (d <= 2) {
        badgeCls = "badge-amber";
        badgeText = d === 0 ? "Expires Today" : `${d}d left`;
        rowCls = "row-warn";
      }

      return `
        <tr class="${rowCls}">
          <td><strong>#${b.batch_id}</strong></td>
          <td>${escapeHtml(b.product_name)}</td>
          <td>${escapeHtml(b.category)}</td>
          <td>${escapeHtml(b.supplier_name)}</td>
          <td><span class="badge badge-neutral">Grade ${escapeHtml(b.quality_grade)}</span></td>
          <td>${escapeHtml(b.received_on)}</td>
          <td>${escapeHtml(b.expiry_date)}</td>
          <td><span class="badge ${badgeCls}">${badgeText}</span></td>
          <td class="num"><strong>${fmtNum(b.quantity_remaining, 2)}</strong> ${escapeHtml(b.unit)}</td>
          <td class="num">${fmtCurrency(b.unit_cost)}</td>
          <td>
            <button type="button" class="btn btn-secondary btn-sm pick-wastage-btn" data-batch-id="${b.batch_id}">
              Select Wastage
            </button>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".pick-wastage-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sel = document.getElementById("wastage-batch-select");
      sel.value = btn.dataset.batchId;
      document.getElementById("wastage-qty").focus();
    });
  });
}

function renderWastageBatchSelect() {
  const sel = document.getElementById("wastage-batch-select");
  const prev = sel.value;
  if (!state.stock.length) {
    sel.innerHTML = `<option value="">No active batches</option>`;
    return;
  }
  sel.innerHTML = state.stock
    .map(
      (b) =>
        `<option value="${b.batch_id}">Batch #${b.batch_id} — ${escapeHtml(b.product_name)} (${fmtNum(b.quantity_remaining, 2)} ${escapeHtml(b.unit)}, exp ${b.expiry_date})</option>`
    )
    .join("");
  if (prev && state.stock.some((b) => String(b.batch_id) === prev)) {
    sel.value = prev;
  }
}

async function loadMarkdownCandidates() {
  const rows = await apiFetch("/api/analytics/markdown-candidates");
  document.getElementById("markdown-count-badge").textContent = `${rows.length} batch${rows.length === 1 ? "" : "es"}`;
  const tbody = document.getElementById("markdown-tbody");
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">No near-expiry markdown candidates right now.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map(
      (r) => `
      <tr class="row-warn">
        <td>#${r.batch_id}</td>
        <td>${escapeHtml(r.product_name)}</td>
        <td><span class="badge badge-amber">${r.days_to_expiry}d</span></td>
        <td class="num">${fmtNum(r.quantity_remaining, 1)} ${escapeHtml(r.unit)}</td>
        <td class="num">${fmtNum(r.forecast_demand_until_expiry, 1)}</td>
        <td class="num"><strong>${fmtNum(r.excess_qty, 1)}</strong></td>
      </tr>
    `
    )
    .join("");
}

async function handleSaleSubmit(e) {
  e.preventDefault();
  hideEl("sale-error-box");

  const lineEls = Array.from(document.querySelectorAll("#sale-lines .line-row"));
  const items = lineEls.map((row) => {
    const product_id = Number(row.querySelector(".sale-product").value);
    const quantity = Number(row.querySelector(".sale-qty").value);
    const rawPrice = row.querySelector(".sale-price").value;
    const item = { product_id, quantity };
    if (rawPrice !== "") item.unit_price = Number(rawPrice);
    return item;
  });

  if (items.some((it) => !it.product_id || !(it.quantity > 0))) {
    showInlineAlert("sale-error-box", "error", "Please enter valid product and positive quantity for all lines.");
    return;
  }

  const btn = document.getElementById("sale-submit-btn");
  setButtonLoading(btn, true, "Processing Sale...");
  try {
    const receipt = await apiFetch("/api/sales", {
      method: "POST",
      body: JSON.stringify({
        payment_mode: document.getElementById("sale-payment-mode").value,
        actor: getActor(),
        items,
      }),
    });

    document.getElementById("receipt-sale-id").textContent = `#${receipt.sale_id}`;
    document.getElementById("receipt-meta").textContent = `${receipt.payment_mode} • ${formatTimestamp(receipt.sold_at)} • ${receipt.allocations.length} batch allocation(s)`;
    document.getElementById("receipt-total").textContent = fmtCurrency(receipt.total_amount);

    document.getElementById("receipt-tbody").innerHTML = receipt.allocations
      .map(
        (a) => `
        <tr>
          <td>${escapeHtml(a.product_name)}</td>
          <td><strong>#${a.batch_id}</strong></td>
          <td>${escapeHtml(a.expiry_date)}</td>
          <td class="num">${fmtNum(a.quantity, 2)} ${escapeHtml(a.unit)}</td>
          <td class="num">${fmtCurrency(a.unit_price)}</td>
          <td class="num"><strong>${fmtCurrency(a.line_total)}</strong></td>
        </tr>
      `
      )
      .join("");
    document.getElementById("sale-receipt-box").hidden = false;

    await refreshCoreOperationalData();
  } catch (err) {
    const prefix = isStaffRole() ? "Unable to Complete Sale" : "MySQL Trigger/Procedure Blocked Sale";
    showInlineAlert("sale-error-box", "error", `${prefix}: ${err.message}`);
  } finally {
    setButtonLoading(btn, false);
  }
}

async function handleExpireNow() {
  const btn = document.getElementById("expire-now-btn");
  setButtonLoading(btn, true, "Clearing Expired Stock...");
  hideEl("expire-result-box");
  try {
    const res = await apiFetch("/api/wastage/expire-now", {
      method: "POST",
      body: JSON.stringify({ actor: getActor() }),
    });
    const hasExpired = res.newly_expired_batches > 0;
    const msg = hasExpired
      ? isStaffRole()
        ? `Cleared ${res.newly_expired_batches} expired batch(es): ${res.batches
            .map((b) => `#${b.batch_id} ${b.product_name} (${fmtNum(b.expired_qty, 1)})`)
            .join(", ")}`
        : `Cleared ${res.newly_expired_batches} expired batch(es) to WastageLog: ${res.batches
            .map((b) => `#${b.batch_id} ${b.product_name} (${fmtNum(b.expired_qty, 1)})`)
            .join(", ")}`
      : isStaffRole()
      ? "No expired batches found — all active batches are within their expiry date."
      : "No expired batches found — all active batches have expiry_date >= today.";
    await refreshCoreOperationalData();
    showInlineAlert("expire-result-box", hasExpired ? "success" : "info", msg);
    showGlobalAlert(hasExpired ? "success" : "info", "Expired Stock Cleanup", msg);
  } catch (err) {
    showInlineAlert("expire-result-box", "error", err.message);
    showGlobalAlert("error", "Expired Stock Cleanup Failed", err.message);
  } finally {
    setButtonLoading(btn, false);
  }
}

async function handleWastageSubmit(e) {
  e.preventDefault();
  hideEl("wastage-feedback-box");
  const batch_id = Number(document.getElementById("wastage-batch-select").value);
  const quantity = Number(document.getElementById("wastage-qty").value);
  const reason = document.getElementById("wastage-reason").value;

  if (!batch_id || !(quantity > 0)) {
    showInlineAlert("wastage-feedback-box", "error", "Select a batch and enter a positive wastage quantity.");
    return;
  }

  const btn = document.getElementById("wastage-submit-btn");
  setButtonLoading(btn, true, "Logging...");
  try {
    const res = await apiFetch("/api/wastage", {
      method: "POST",
      body: JSON.stringify({ batch_id, quantity, reason, actor: getActor() }),
    });
    showInlineAlert(
      "wastage-feedback-box",
      "success",
      `Wastage #${res.wastage_id} logged for Batch #${res.batch_id} (${res.product_name}). Remaining: ${fmtNum(res.quantity_remaining, 2)}.`
    );
    document.getElementById("wastage-qty").value = "";
    await refreshCoreOperationalData();
  } catch (err) {
    showInlineAlert("wastage-feedback-box", "error", `Wastage Blocked: ${err.message}`);
  } finally {
    setButtonLoading(btn, false);
  }
}

// ---------------------------------------------------------------------------
// Tab 2: Procurement & Receiving
// ---------------------------------------------------------------------------

function renderSuppliersTable() {
  const tbody = document.getElementById("suppliers-tbody");
  tbody.innerHTML = state.suppliers
    .map((s) => {
      let rowCls = "";
      let licBadge = `<span class="badge badge-green">Valid (${s.license_days_remaining}d)</span>`;
      if (s.is_license_expired) {
        rowCls = "row-danger";
        licBadge = `<span class="badge badge-red">EXPIRED (${Math.abs(s.license_days_remaining)}d ago)</span>`;
      } else if (s.expires_within_30_days) {
        rowCls = "row-warn";
        licBadge = `<span class="badge badge-amber">Expiring in ${s.license_days_remaining}d</span>`;
      }
      const statusBadge =
        s.status === "ACTIVE"
          ? `<span class="badge badge-green">ACTIVE</span>`
          : `<span class="badge badge-red">${escapeHtml(s.status)}</span>`;

      return `
        <tr class="${rowCls}">
          <td>#${s.supplier_id}</td>
          <td><strong>${escapeHtml(s.name)}</strong></td>
          <td>${escapeHtml(s.location || "—")}</td>
          <td><code>${escapeHtml(s.license_no || "—")}</code></td>
          <td>${escapeHtml(s.license_valid_until)}</td>
          <td>${licBadge}</td>
          <td class="num">${s.lead_time_days}d</td>
          <td>${statusBadge}</td>
        </tr>
      `;
    })
    .join("");
}

function renderSupplierSelect() {
  const sel = document.getElementById("po-supplier-select");
  const prev = sel.value;
  sel.innerHTML = state.suppliers
    .map((s) => {
      const flag = s.is_license_expired
        ? " [EXPIRED LICENCE]"
        : s.expires_within_30_days
        ? " [EXPIRING <30d]"
        : "";
      return `<option value="${s.supplier_id}">${escapeHtml(s.name)}${flag}</option>`;
    })
    .join("");
  if (prev && state.suppliers.some((s) => String(s.supplier_id) === prev)) {
    sel.value = prev;
  }
}

async function getSupplierOfferedProducts(supplierId) {
  try {
    const data = await apiFetch(`/api/suppliers/${supplierId}/products`);
    if (data.products && data.products.length > 0) {
      return data.products.map((p) => ({
        product_id: p.product_id,
        name: p.product_name,
        unit: p.unit,
        price: p.agreed_price,
        moq: p.min_order_qty,
      }));
    }
  } catch {
    // Fallback below if supplier has no SupplierProduct entries
  }
  return state.products.map((p) => ({
    product_id: p.product_id,
    name: p.name,
    unit: p.unit,
    price: p.selling_price,
    moq: 1,
  }));
}

function buildPoLineRow(offeredProducts) {
  const row = document.createElement("div");
  row.className = "line-row";

  const opts = offeredProducts
    .map(
      (p) =>
        `<option value="${p.product_id}" data-price="${p.price}" data-moq="${p.moq}">${escapeHtml(p.name)} (MOQ ${p.moq} ${escapeHtml(p.unit)} @ ${fmtCurrency(p.price)})</option>`
    )
    .join("");

  const first = offeredProducts[0] || { price: "", moq: 5 };
  row.innerHTML = `
    <div class="field">
      <label>Product</label>
      <select class="po-product" required>${opts}</select>
    </div>
    <div class="field">
      <label>Order Qty</label>
      <input type="number" class="po-qty" step="0.01" min="0.01" value="${first.moq || 5}" required>
    </div>
    <div class="field">
      <label>Unit Price</label>
      <input type="number" class="po-price" step="0.01" min="0.01" value="${first.price || ""}" required>
    </div>
    <button type="button" class="btn-remove" title="Remove PO line" aria-label="Remove PO line">&times;</button>
  `;

  const prodSel = row.querySelector(".po-product");
  prodSel.addEventListener("change", () => {
    const opt = prodSel.selectedOptions[0];
    if (opt) {
      row.querySelector(".po-price").value = opt.dataset.price || "";
      row.querySelector(".po-qty").value = opt.dataset.moq || 5;
    }
  });

  row.querySelector(".btn-remove").addEventListener("click", () => {
    const container = document.getElementById("po-lines");
    if (container.children.length > 1) row.remove();
  });

  return row;
}

async function refreshPoLinesForSelectedSupplier() {
  const supplierId = Number(document.getElementById("po-supplier-select").value);
  if (!supplierId) return;
  const offered = await getSupplierOfferedProducts(supplierId);
  const container = document.getElementById("po-lines");
  container.innerHTML = "";
  container.appendChild(buildPoLineRow(offered));
}

async function handlePoSubmit(e) {
  e.preventDefault();
  hideEl("po-feedback-box");

  const supplier_id = Number(document.getElementById("po-supplier-select").value);
  const status = document.getElementById("po-status-select").value;
  const expected_date = document.getElementById("po-expected-date").value || null;
  const items = Array.from(document.querySelectorAll("#po-lines .line-row")).map((row) => ({
    product_id: Number(row.querySelector(".po-product").value),
    quantity_ordered: Number(row.querySelector(".po-qty").value),
    unit_price: Number(row.querySelector(".po-price").value),
  }));

  if (!supplier_id || items.some((it) => !it.product_id || !(it.quantity_ordered > 0) || !(it.unit_price > 0))) {
    showInlineAlert("po-feedback-box", "error", "Please provide valid supplier, product, quantity, and unit price.");
    return;
  }

  const btn = document.getElementById("po-submit-btn");
  setButtonLoading(btn, true, "Creating PO...");
  try {
    const po = await apiFetch("/api/purchase-orders", {
      method: "POST",
      body: JSON.stringify({ supplier_id, expected_date, status, items, actor: getActor() }),
    });
    showInlineAlert(
      "po-feedback-box",
      "success",
      `Purchase Order #${po.po_id} created (${po.status}) for expected date ${po.expected_date}.`
    );
    document.getElementById("po-expected-date").value = "";
    await refreshCoreOperationalData();
    await refreshPoLinesForSelectedSupplier();
  } catch (err) {
    const prefix = isStaffRole() ? "Unable to Create PO" : "Trigger Blocked PO Creation";
    showInlineAlert("po-feedback-box", "error", `${prefix}: ${err.message}`);
  } finally {
    setButtonLoading(btn, false);
  }
}

function updateReceiptRemainingHint() {
  const poItemSelect = document.getElementById("receipt-po-item-select");
  const qtyInput = document.getElementById("receipt-qty-accepted");
  if (!poItemSelect || !qtyInput) return;
  const opt = poItemSelect.selectedOptions[0];
  if (opt && opt.dataset.remaining) {
    qtyInput.placeholder = `Remaining: ${opt.dataset.remaining} ${opt.dataset.unit || ""}`;
  } else {
    qtyInput.placeholder = "e.g. 20";
  }
}

function renderPurchaseOrdersTable() {
  const tbody = document.getElementById("po-tbody");
  const poItemSelect = document.getElementById("receipt-po-item-select");
  const prevPoItem = poItemSelect.value;

  if (!state.purchaseOrders.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">No purchase orders found.</td></tr>`;
    poItemSelect.innerHTML = `<option value="">No open PO items to receive</option>`;
    updateReceiptRemainingHint();
    return;
  }

  const selectableItems = [];

  tbody.innerHTML = state.purchaseOrders
    .slice(0, 40)
    .map((po) => {
      let badgeCls = "badge-neutral";
      if (po.status === "RECEIVED") badgeCls = "badge-green";
      else if (po.status === "PARTIALLY_RECEIVED") badgeCls = "badge-amber";
      else if (po.status === "SENT") badgeCls = "badge-blue";
      else if (po.status === "CANCELLED") badgeCls = "badge-red";

      const itemsSummary = (po.items || [])
        .map((it) => {
          const rem = Math.max(0, it.quantity_ordered - it.quantity_received);
          if (po.status !== "CANCELLED" && po.status !== "RECEIVED" && rem > 0) {
            selectableItems.push({
              po_item_id: it.po_item_id,
              po_id: po.po_id,
              po_status: po.status,
              supplier_name: po.supplier_name,
              product_name: it.product_name,
              unit: it.unit,
              ordered: it.quantity_ordered,
              received: it.quantity_received,
              remaining: rem,
            });
          }
          return `#${it.po_item_id} ${escapeHtml(it.product_name)} (${fmtNum(it.quantity_received, 1)}/${fmtNum(it.quantity_ordered, 1)} ${escapeHtml(it.unit)})`;
        })
        .join("<br>");

      return `
        <tr>
          <td><strong>#${po.po_id}</strong></td>
          <td>${escapeHtml(po.supplier_name)}</td>
          <td>${escapeHtml(po.order_date)}</td>
          <td>${escapeHtml(po.expected_date)}</td>
          <td><span class="badge ${badgeCls}">${escapeHtml(po.status)}</span></td>
          <td class="num">${fmtNum(po.total_received_qty, 1)} / ${fmtNum(po.total_ordered_qty, 1)}</td>
          <td class="num">${fmtCurrency(po.total_amount)}</td>
          <td class="wrap-cell">${itemsSummary || "—"}</td>
        </tr>
      `;
    })
    .join("");

  // Sort open PO items with newest PO first
  selectableItems.sort((a, b) => b.po_id - a.po_id || a.po_item_id - b.po_item_id);

  if (!selectableItems.length) {
    poItemSelect.innerHTML = `<option value="">No open PO items to receive</option>`;
  } else {
    poItemSelect.innerHTML = selectableItems
      .map(
        (it) =>
          `<option value="${it.po_item_id}" data-remaining="${fmtNum(it.remaining, 1)}" data-unit="${escapeHtml(it.unit)}">PO #${it.po_id} (${escapeHtml(it.po_status)}) • ${escapeHtml(it.product_name)} — ${fmtNum(it.received, 1)}/${fmtNum(it.ordered, 1)} ${escapeHtml(it.unit)} (rem: ${fmtNum(it.remaining, 1)} ${escapeHtml(it.unit)}) • ${escapeHtml(it.supplier_name)}</option>`
      )
      .join("");

    const prevOpen = selectableItems.find(
      (it) => String(it.po_item_id) === prevPoItem
    );
    if (prevOpen) {
      poItemSelect.value = prevPoItem;
    }
  }

  updateReceiptRemainingHint();
}

async function handleReceiptSubmit(e) {
  e.preventDefault();
  hideEl("receipt-feedback-box");

  const po_item_id = Number(document.getElementById("receipt-po-item-select").value);
  const quantity_received = Number(document.getElementById("receipt-qty-accepted").value);
  const quantity_rejected = Number(document.getElementById("receipt-qty-rejected").value || 0);
  const quality_grade = document.getElementById("receipt-grade").value;
  const rawCost = document.getElementById("receipt-unit-cost").value;

  if (!po_item_id || !(quantity_received > 0) || quantity_rejected < 0) {
    showInlineAlert("receipt-feedback-box", "error", "Select a PO line item and enter valid accepted/rejected quantities.");
    return;
  }

  const payload = {
    po_item_id,
    quantity_received,
    quantity_rejected,
    quality_grade,
    actor: getActor(),
  };
  if (rawCost !== "") payload.unit_cost = Number(rawCost);

  const btn = document.getElementById("receipt-submit-btn");
  setButtonLoading(btn, true, "Receiving...");
  try {
    const batch = await apiFetch("/api/receipts", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    showInlineAlert(
      "receipt-feedback-box",
      "success",
      `Batch #${batch.batch_id} received (${batch.product_name}, Grade ${batch.quality_grade}). Auto-expiry: ${batch.expiry_date}. PO #${batch.po_id} status is now ${batch.po_status}.`
    );
    document.getElementById("receipt-qty-accepted").value = "";
    document.getElementById("receipt-qty-rejected").value = "0";
    document.getElementById("receipt-unit-cost").value = "";
    await refreshCoreOperationalData();
  } catch (err) {
    showInlineAlert("receipt-feedback-box", "error", `Receipt Error: ${err.message}`);
  } finally {
    setButtonLoading(btn, false);
  }
}

// ---------------------------------------------------------------------------
// Tab 3: AI Replenishment & Approvals
// ---------------------------------------------------------------------------

function abcFactorLabel(abc) {
  if (abc === "A") return "2.0 (95% SL)";
  if (abc === "B") return "1.6 (90% SL)";
  return "1.0 (80% SL)";
}

function renderSuggestionsTable() {
  const pendingCount = state.suggestions.filter((s) => s.status === "PENDING").length;
  document.getElementById("suggestions-count-badge").textContent = `${pendingCount} pending`;

  const tbody = document.getElementById("suggestions-tbody");
  if (!state.suggestions.length) {
    tbody.innerHTML = `<tr><td colspan="11" class="empty-cell">No reorder suggestions found. Click "Regenerate Reorder Suggestions".</td></tr>`;
    return;
  }

  tbody.innerHTML = state.suggestions
    .map((s) => {
      const abcCls = s.abc_class === "A" ? "badge-a" : s.abc_class === "B" ? "badge-b" : "badge-c";
      const statusBadge =
        s.status === "APPROVED"
          ? `<span class="badge badge-green">APPROVED</span>`
          : s.status === "REJECTED"
          ? `<span class="badge badge-red">REJECTED</span>`
          : `<span class="badge badge-amber">PENDING</span>`;

      let poBadgeCls = "badge-neutral";
      if (s.po_status === "RECEIVED") poBadgeCls = "badge-green";
      else if (s.po_status === "PARTIALLY_RECEIVED") poBadgeCls = "badge-amber";
      else if (s.po_status === "SENT") poBadgeCls = "badge-blue";
      else if (s.po_status === "CANCELLED") poBadgeCls = "badge-red";

      const poCol = s.po_id
        ? `<strong>PO #${s.po_id}</strong> <span class="badge ${poBadgeCls}">${escapeHtml(s.po_status || "")}</span>`
        : "—";

      const actions =
        s.status === "PENDING"
          ? `<div class="action-group">
               <button type="button" class="btn btn-approve btn-sm sug-approve-btn" data-id="${s.suggestion_id}">Approve</button>
               <button type="button" class="btn btn-danger-outline btn-sm sug-reject-btn" data-id="${s.suggestion_id}">Reject</button>
             </div>`
          : `<span class="muted small-text">${escapeHtml(formatTimestamp(s.decided_at))}</span>`;

      return `
        <tr>
          <td>#${s.suggestion_id}</td>
          <td class="cell-product"><strong>${escapeHtml(s.product_name)}</strong></td>
          <td class="cell-class"><span class="badge ${abcCls}">Class ${escapeHtml(s.abc_class)}</span> <span class="badge badge-neutral">${escapeHtml(s.xyz_class)}</span></td>
          <td class="num">${abcFactorLabel(s.abc_class)}</td>
          <td class="num">${fmtNum(s.forecast_cover_qty, 1)} <span class="unit-text">${escapeHtml(s.unit)}</span></td>
          <td class="num">${fmtNum(s.usable_stock, 1)} <span class="unit-text">${escapeHtml(s.unit)}</span></td>
          <td class="num cell-suggested"><strong>${fmtNum(s.suggested_qty, 1)}</strong><span class="moq-hint">MOQ ${fmtNum(s.min_order_qty, 0)}</span></td>
          <td class="cell-supplier">${escapeHtml(s.supplier_name)} <span class="lead-hint">(${s.lead_time_days}d)</span></td>
          <td>${statusBadge}</td>
          <td class="cell-po">${poCol}</td>
          <td class="actions-col">${actions}</td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".sug-approve-btn").forEach((btn) => {
    btn.addEventListener("click", () => handleSuggestionDecision(btn, btn.dataset.id, "approve"));
  });
  tbody.querySelectorAll(".sug-reject-btn").forEach((btn) => {
    btn.addEventListener("click", () => handleSuggestionDecision(btn, btn.dataset.id, "reject"));
  });
}

async function handleSuggestionDecision(btn, suggestionId, action) {
  hideEl("ai-pipeline-status");
  setButtonLoading(btn, true, action === "approve" ? "Approving..." : "Rejecting...");
  try {
    const res = await apiFetch(`/api/suggestions/${suggestionId}/${action}`, {
      method: "POST",
      body: JSON.stringify({ actor: getActor() }),
    });
    const msg =
      action === "approve"
        ? `Suggestion #${suggestionId} APPROVED — atomic Purchase Order #${res.po_id} created.`
        : `Suggestion #${suggestionId} REJECTED.`;
    showInlineAlert("ai-pipeline-status", "success", msg);
    await refreshCoreOperationalData();
  } catch (err) {
    showInlineAlert("ai-pipeline-status", "error", `Decision Error: ${err.message}`);
  } finally {
    setButtonLoading(btn, false);
  }
}

async function handleRunForecastPipeline() {
  const btn = document.getElementById("run-forecast-btn");
  setButtonLoading(btn, true, "Training Models...");
  hideEl("ai-pipeline-status");
  try {
    const res = await apiFetch("/api/forecast/run", { method: "POST" });
    const latestRun = res.runs && res.runs[0] ? res.runs[0].run_ref : "latest";
    showInlineAlert(
      "ai-pipeline-status",
      "success",
      isStaffRole()
        ? "Demand forecast update completed."
        : `ML Forecast Pipeline completed (MongoDB forecast_runs ref: ${latestRun}).`
    );
    state.analyticsCache = null;
    await refreshCoreOperationalData();
  } catch (err) {
    showInlineAlert("ai-pipeline-status", "error", `Forecast Pipeline Error: ${err.message}`);
  } finally {
    setButtonLoading(btn, false);
  }
}

async function handleRegenerateSuggestions() {
  const btn = document.getElementById("regen-suggestions-btn");
  setButtonLoading(btn, true, "Generating...");
  hideEl("ai-pipeline-status");
  try {
    const res = await apiFetch("/api/suggestions/generate", {
      method: "POST",
      body: JSON.stringify({ model: "gbm", review_days: 2, actor: getActor() }),
    });
    showInlineAlert(
      "ai-pipeline-status",
      "success",
      isStaffRole()
        ? `Generated ${res.pending_count} pending reorder suggestion(s) (${res.review_days}-day review window).`
        : `Generated ${res.pending_count} PENDING reorder suggestion(s) using '${res.model}' (${res.review_days}d review window).`
    );
    await refreshCoreOperationalData();
  } catch (err) {
    showInlineAlert("ai-pipeline-status", "error", `Suggestion Generation Error: ${err.message}`);
  } finally {
    setButtonLoading(btn, false);
  }
}

// ---------------------------------------------------------------------------
// Tab 4: Analytics & Audit
// ---------------------------------------------------------------------------

function populateForecastProductSelect() {
  const sel = document.getElementById("forecast-product-select");
  if (!sel.options.length && state.products.length) {
    sel.innerHTML = state.products
      .map((p) => `<option value="${p.product_id}">${escapeHtml(p.name)} (${escapeHtml(p.abc_class)}/${escapeHtml(p.xyz_class)})</option>`)
      .join("");
    const tomato = state.products.find((p) => p.name.toLowerCase() === "tomato");
    if (tomato) sel.value = String(tomato.product_id);
  }
}

async function renderForecastSeriesChart(productId, accuracyData) {
  const series = await apiFetch(`/api/analytics/forecast-series/${productId}`);
  const accRows = (accuracyData?.accuracy || []).filter((r) => r.product_id === Number(productId));
  const gbmRow = accRows.find((r) => r.model_name === "gbm");
  const snRow = accRows.find((r) => r.model_name === "seasonal_naive");

  document.getElementById("forecast-kpi-strip").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Selected Product</div>
      <div class="kpi-val">${escapeHtml(series.product.name)}</div>
      <div class="kpi-sub">${escapeHtml(series.product.category)} &bull; Unit: ${escapeHtml(series.product.unit)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${isStaffRole() ? "AI Model Error" : "AI Model Error (GBM)"}</div>
      <div class="kpi-val">MAE ${gbmRow ? fmtNum(gbmRow.mae, 2) : "—"}</div>
      <div class="kpi-sub">WAPE: ${gbmRow && gbmRow.wape !== null ? fmtPct(gbmRow.wape * 100) : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${isStaffRole() ? "Weekly Baseline Error" : "Simple Baseline Error (Weekly Naive)"}</div>
      <div class="kpi-val">MAE ${snRow ? fmtNum(snRow.mae, 2) : "—"}</div>
      <div class="kpi-sub">WAPE: ${snRow && snRow.wape !== null ? fmtPct(snRow.wape * 100) : "—"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Forecast Window</div>
      <div class="kpi-val">${escapeHtml(series.window.start)} &rarr; ${escapeHtml(series.window.end)}</div>
      <div class="kpi-sub">${isStaffRole() ? "Cutoff Date" : "Cutoff (CURDATE)"}: ${escapeHtml(series.curdate)}</div>
    </div>
  `;

  createChart("forecastSeries", "chart-forecast-series", {
    type: "line",
    data: {
      labels: series.dates,
      datasets: [
        {
          label: "Actual Sales",
          data: series.actual_qty,
          borderColor: "#0F766E",
          backgroundColor: "rgba(15, 118, 110, 0.12)",
          borderWidth: 2.5,
          tension: 0.2,
          pointRadius: 2.5,
          spanGaps: false,
        },
        {
          label: isStaffRole() ? "AI Forecast" : "GBM Forecast",
          data: series.gbm_qty,
          borderColor: "#1E3A8A",
          backgroundColor: "rgba(30, 58, 138, 0.10)",
          borderWidth: 2,
          tension: 0.2,
          pointRadius: 2,
          spanGaps: false,
        },
        {
          label: isStaffRole() ? "Weekly Baseline" : "Seasonal Naive",
          data: series.seasonal_naive_qty,
          borderColor: "#B45309",
          borderDash: [5, 5],
          borderWidth: 2,
          tension: 0.2,
          pointRadius: 1.5,
          spanGaps: false,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { position: "top" },
        tooltip: { mode: "index", intersect: false },
      },
      scales: {
        x: { ticks: { maxTicksLimit: 12 } },
        y: { beginAtZero: true, title: { display: true, text: `Quantity (${series.product.unit})` } },
      },
    },
  });
}

function renderBacktest(bt) {
  const fixed = bt.summary.fixed_reorder_level;
  const ai = bt.summary.forecast_abc_weighted;
  const cmp = bt.comparison;

  const fmtDeltaPct = (pct) => (pct === null || pct === undefined ? "N/A" : `${pct}%`);
  const cards = [
    {
      label: "Wastage Quantity",
      val: `AI ${fmtNum(ai.total_wastage_qty, 1)} vs Fixed ${fmtNum(fixed.total_wastage_qty, 1)}`,
      sub: `Delta: ${cmp.wastage_qty_delta > 0 ? "+" : ""}${fmtNum(cmp.wastage_qty_delta, 1)} (${fmtDeltaPct(cmp.wastage_qty_change_pct)})`,
    },
    {
      label: "Wastage Cost (INR)",
      val: `AI ${fmtCurrency(ai.total_wastage_cost_inr)} vs Fixed ${fmtCurrency(fixed.total_wastage_cost_inr)}`,
      sub: `Delta: ${cmp.wastage_cost_delta_inr > 0 ? "+" : ""}${fmtCurrency(cmp.wastage_cost_delta_inr)} (${fmtDeltaPct(cmp.wastage_cost_change_pct)})`,
    },
    {
      label: "Stock-Out Days",
      val: `AI ${ai.total_stockout_days} vs Fixed ${fixed.total_stockout_days} days`,
      sub: `Unmet demand: AI ${fmtNum(ai.total_unmet_demand_qty, 1)} vs Fixed ${fmtNum(fixed.total_unmet_demand_qty, 1)} (${fmtDeltaPct(cmp.stockout_days_change_pct)})`,
    },
    {
      label: "Avg Daily Stock Held",
      val: `AI ${fmtNum(ai.avg_daily_stock_held_total, 1)} vs Fixed ${fmtNum(fixed.avg_daily_stock_held_total, 1)}`,
      sub: `Orders placed: AI ${ai.total_orders_placed} vs Fixed ${fixed.total_orders_placed} (${bt.holdout_window.days}d window)`,
    },
  ];

  document.getElementById("backtest-kpi-grid").innerHTML = cards
    .map(
      (c) => `
      <div class="kpi-card">
        <div class="kpi-label">${escapeHtml(c.label)}</div>
        <div class="kpi-val">${escapeHtml(c.val)}</div>
        <div class="kpi-sub">${escapeHtml(c.sub)}</div>
      </div>
    `
    )
    .join("");

  createChart("backtestUnits", "chart-backtest-units", {
    type: "bar",
    data: {
      labels: ["Wastage Qty", "Avg Daily Stock Held"],
      datasets: [
        {
          label: "Fixed Reorder-Level",
          data: [fixed.total_wastage_qty, fixed.avg_daily_stock_held_total],
          backgroundColor: "rgba(180, 83, 9, 0.80)",
          borderColor: "#B45309",
          borderWidth: 1,
        },
        {
          label: "Forecast ABC-Weighted",
          data: [ai.total_wastage_qty, ai.avg_daily_stock_held_total],
          backgroundColor: "rgba(15, 118, 110, 0.88)",
          borderColor: "#0F766E",
          borderWidth: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: { y: { beginAtZero: true } },
    },
  });

  createChart("backtestService", "chart-backtest-service", {
    type: "bar",
    data: {
      labels: ["Stock-Out Days", "Unmet Demand Qty"],
      datasets: [
        {
          label: "Fixed Reorder-Level",
          data: [fixed.total_stockout_days, fixed.total_unmet_demand_qty],
          backgroundColor: "rgba(185, 28, 28, 0.80)",
          borderColor: "#B91C1C",
          borderWidth: 1,
        },
        {
          label: "Forecast ABC-Weighted",
          data: [ai.total_stockout_days, ai.total_unmet_demand_qty],
          backgroundColor: "rgba(30, 58, 138, 0.88)",
          borderColor: "#1E3A8A",
          borderWidth: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: { y: { beginAtZero: true } },
    },
  });
}

function renderProfitability(prof) {
  const avgMargin = prof.store_summary?.store_avg_net_margin_pct;
  document.getElementById("store-margin-badge").textContent = `Store Avg Net Margin: ${fmtPct(avgMargin)}`;

  const below = prof.class_a_below_avg_margin || [];
  if (below.length) {
    showInlineAlert(
      "query7-alert",
      "warn",
      `Class A Margin Leakage — High-revenue products below store avg net margin (${fmtPct(avgMargin)}): ` +
        below.map((b) => `${b.product_name} (${fmtPct(b.net_margin_pct)}, Waste ${fmtCurrency(b.waste_cost)})`).join(" | ")
    );
  } else {
    hideEl("query7-alert");
  }

  const prods = prof.products || [];
  createChart("profitWastage", "chart-profit-wastage", {
    type: "bar",
    data: {
      labels: prods.map((p) => p.product_name),
      datasets: [
        {
          label: "Net Profit (INR)",
          data: prods.map((p) => p.net_profit),
          backgroundColor: "rgba(15, 118, 110, 0.86)",
          borderColor: "#0F766E",
          borderWidth: 1,
        },
        {
          label: "Waste + Reject Cost (INR)",
          data: prods.map((p) => Number(p.waste_cost || 0) + Number(p.reject_cost || 0)),
          backgroundColor: "rgba(185, 28, 28, 0.82)",
          borderColor: "#B91C1C",
          borderWidth: 1,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        x: { ticks: { maxRotation: 45, minRotation: 25 } },
        y: { beginAtZero: true, title: { display: true, text: "INR" } },
      },
    },
  });

  const belowIds = new Set(below.map((b) => b.product_id));
  document.getElementById("profit-tbody").innerHTML = prods
    .map((p) => {
      const flagged = belowIds.has(p.product_id);
      return `
        <tr class="${flagged ? "row-warn" : ""}">
          <td><strong>${escapeHtml(p.product_name)}</strong>${flagged ? ' <span class="badge badge-amber">Below Avg A</span>' : ""}</td>
          <td>${escapeHtml(p.abc_class)} / ${escapeHtml(p.xyz_class)}</td>
          <td class="num">${fmtCurrency(p.revenue)}</td>
          <td class="num">${fmtCurrency(p.cogs)}</td>
          <td class="num">${fmtCurrency(p.waste_cost)}</td>
          <td class="num">${fmtCurrency(p.reject_cost)}</td>
          <td class="num"><strong>${fmtCurrency(p.net_profit)}</strong></td>
          <td class="num">${fmtPct(p.net_margin_pct)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderAbcXyz(data) {
  const matrix = document.getElementById("abc-xyz-matrix");
  const buckets = {};
  for (const a of ["A", "B", "C"]) {
    for (const x of ["X", "Y", "Z"]) {
      buckets[`${a}${x}`] = [];
    }
  }
  (data.products || []).forEach((p) => {
    const key = `${p.abc_class}${p.xyz_class}`;
    if (buckets[key]) buckets[key].push(p);
  });

  let html = `<div></div><div class="matrix-head">X (Stable)</div><div class="matrix-head">Y (Moderate)</div><div class="matrix-head">Z (Erratic)</div>`;
  for (const a of ["A", "B", "C"]) {
    html += `<div class="matrix-row-head">Class ${a}</div>`;
    for (const x of ["X", "Y", "Z"]) {
      const items = buckets[`${a}${x}`];
      html += `
        <div class="matrix-cell">
          <div class="matrix-cell-title"><span>${a}${x}</span><span>${items.length}</span></div>
          <div class="matrix-items">
            ${
              items.length
                ? items.map((i) => `<span class="matrix-item">${escapeHtml(i.product_name)}</span>`).join("")
                : `<span class="muted small-text">—</span>`
            }
          </div>
        </div>
      `;
    }
  }
  matrix.innerHTML = html;

  document.getElementById("xyz-wastage-tbody").innerHTML = (data.wastage_by_xyz || [])
    .map(
      (r) => `
      <tr>
        <td><strong>Class ${escapeHtml(r.xyz_class)}</strong></td>
        <td class="num">${r.products}</td>
        <td class="num">${fmtCurrency(r.total_waste_cost)}</td>
        <td class="num">${fmtCurrency(r.total_revenue)}</td>
        <td class="num"><strong>${fmtPct(r.waste_pct_of_revenue)}</strong></td>
      </tr>
    `
    )
    .join("");
}

function renderScorecard(scData) {
  const tbody = document.getElementById("scorecard-tbody");
  const rows = scData.scorecard || [];
  if (!rows.length) {
    tbody.innerHTML = `<tr><td colspan="10" class="empty-cell">No supplier scorecard records.</td></tr>`;
    return;
  }
  tbody.innerHTML = rows
    .map((r) => {
      const pctVs = r.pct_vs_mandi;
      const mandiBadge =
        pctVs === null || pctVs === undefined
          ? "—"
          : `<span class="badge ${pctVs > 15 ? "badge-red" : pctVs < 0 ? "badge-green" : "badge-neutral"}">${pctVs > 0 ? "+" : ""}${fmtNum(pctVs, 1)}%</span>`;
      return `
        <tr>
          <td><strong>${escapeHtml(r.supplier_name)}</strong></td>
          <td>${escapeHtml(r.product_name)}</td>
          <td class="num">${fmtPct((r.pct_grade_a || 0) * 100)}</td>
          <td class="num">${fmtPct((r.rejection_rate || 0) * 100)}</td>
          <td class="num">${fmtPct((r.on_time_rate || 0) * 100)}</td>
          <td class="num">${fmtCurrency(r.effective_cost)}</td>
          <td class="num"><strong>${fmtNum(r.score, 1)}</strong></td>
          <td class="num">${fmtPct(r.supplier_wastage_pct)}</td>
          <td class="num">${r.mandi_modal_price !== null && r.mandi_modal_price !== undefined ? fmtCurrency(r.mandi_modal_price) : "—"}</td>
          <td class="num">${mandiBadge}</td>
        </tr>
      `;
    })
    .join("");
}

function renderAuditLog(entries) {
  document.getElementById("audit-count-badge").textContent = `${entries.length} entries`;
  const tbody = document.getElementById("audit-tbody");
  if (!entries.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">No MongoDB audit_log entries yet.</td></tr>`;
    return;
  }
  tbody.innerHTML = entries
    .map(
      (e) => `
      <tr>
        <td>${escapeHtml(formatTimestamp(e.timestamp))}</td>
        <td><code>${escapeHtml(e.actor)}</code></td>
        <td><span class="badge badge-blue">${escapeHtml(e.action)}</span></td>
        <td>${escapeHtml(e.entity)}</td>
        <td><code>${escapeHtml(e.entity_id ?? "—")}</code></td>
        <td class="wrap-cell"><code>${escapeHtml(JSON.stringify(e.details || {}))}</code></td>
      </tr>
    `
    )
    .join("");
}

async function loadAndRenderAnalytics() {
  const seq = ++state.analyticsLoadSeq;
  populateForecastProductSelect();
  const pid = Number(document.getElementById("forecast-product-select").value) || 4;

  const [accuracyData, backtestData, profData, abcXyzData, scorecardData, auditData] = await Promise.all([
    apiFetch("/api/analytics/forecast-accuracy"),
    apiFetch("/api/analytics/backtest"),
    apiFetch("/api/analytics/profitability"),
    apiFetch("/api/analytics/abc-xyz"),
    apiFetch("/api/analytics/supplier-scorecard"),
    apiFetch("/api/audit-log?limit=20"),
  ]);

  if (seq !== state.analyticsLoadSeq) return;
  state.analyticsCache = { accuracyData };

  await renderForecastSeriesChart(pid, accuracyData);
  if (seq !== state.analyticsLoadSeq) return;
  renderBacktest(backtestData);
  renderProfitability(profData);
  renderAbcXyz(abcXyzData);
  renderScorecard(scorecardData);
  renderAuditLog(auditData);
}

// ---------------------------------------------------------------------------
// Global Data Refresh & Initialization
// ---------------------------------------------------------------------------

async function refreshCoreOperationalData() {
  const [products, suppliers, stock, purchaseOrders, suggestions] = await Promise.all([
    apiFetch("/api/products"),
    apiFetch("/api/suppliers"),
    apiFetch("/api/stock"),
    apiFetch("/api/purchase-orders?limit=60"),
    apiFetch("/api/suggestions"),
  ]);

  state.products = products;
  state.suppliers = suppliers;
  state.stock = stock;
  state.purchaseOrders = purchaseOrders;
  state.suggestions = suggestions;

  renderSaleLines();
  renderStockTable();
  renderWastageBatchSelect();
  renderSuppliersTable();
  renderSupplierSelect();
  renderPurchaseOrdersTable();
  renderSuggestionsTable();

  await loadMarkdownCandidates();

  if (state.activeTab === "tab-panel-4") {
    await loadAndRenderAnalytics();
  }
}

function applyAuthenticatedRole(user) {
  state.user = user;
  document.body.dataset.role = user.username;

  const badge = document.getElementById("role-badge");
  badge.textContent = `Role: ${user.role}`;
  badge.className = `badge role-badge role-${user.username}`;

  document.getElementById("login-screen").hidden = true;
  document.getElementById("app-shell").hidden = false;

  if (state.healthData) {
    renderHealthStatus(state.healthData, null);
  }
}

function resetLoginPasswordToggle() {
  const passwordInput = document.getElementById("login-password");
  const toggleBtn = document.getElementById("toggle-password-btn");
  passwordInput.type = "password";
  toggleBtn.setAttribute("aria-pressed", "false");
  toggleBtn.setAttribute("aria-label", "Show password");
  toggleBtn.textContent = "Show";
}

function showLoginScreen() {
  state.user = null;
  state.analyticsCache = null;
  delete document.body.dataset.role;
  clearSession();

  document.getElementById("app-shell").hidden = true;
  document.getElementById("login-screen").hidden = false;
  hideEl("global-alert");
  hideEl("login-error");

  const passwordInput = document.getElementById("login-password");
  passwordInput.value = "";
  passwordInput.setAttribute("aria-invalid", "false");
  passwordInput.removeAttribute("aria-describedby");
  resetLoginPasswordToggle();

  document.getElementById("login-username").focus();
}

async function loadDashboardData() {
  try {
    state.analyticsCache = null;
    await Promise.all([loadHealth(), refreshCoreOperationalData()]);
    await refreshPoLinesForSelectedSupplier();
  } catch (err) {
    showGlobalAlert("error", "Initialization Failed", err.message);
  }
}

async function handleLoginSubmit(e) {
  e.preventDefault();
  hideEl("login-error");

  const usernameEl = document.getElementById("login-username");
  const passwordEl = document.getElementById("login-password");
  const username = usernameEl.value.trim().toLowerCase();
  const password = passwordEl.value;

  if (!password) {
    showInlineAlert("login-error", "error", "Please enter your password.");
    passwordEl.setAttribute("aria-invalid", "true");
    passwordEl.setAttribute("aria-describedby", "login-error");
    passwordEl.focus();
    return;
  }

  const btn = document.getElementById("login-submit-btn");
  setButtonLoading(btn, true, "Signing in...");
  try {
    const authData = await apiFetch("/api/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    passwordEl.setAttribute("aria-invalid", "false");
    passwordEl.removeAttribute("aria-describedby");
    passwordEl.value = "";
    resetLoginPasswordToggle();

    const sessionUser = {
      username: String(authData.username || username).toLowerCase(),
      role: authData.role,
    };
    saveSession(sessionUser);
    applyAuthenticatedRole(sessionUser);
    await loadDashboardData();
  } catch (err) {
    showInlineAlert("login-error", "error", err.message || "Invalid username or password.");
    passwordEl.setAttribute("aria-invalid", "true");
    passwordEl.setAttribute("aria-describedby", "login-error");
    passwordEl.focus();
    passwordEl.select();
  } finally {
    setButtonLoading(btn, false);
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  setupTabs();

  // Auth listeners
  const loginForm = document.getElementById("login-form");
  const passwordInput = document.getElementById("login-password");
  const togglePasswordBtn = document.getElementById("toggle-password-btn");

  loginForm.addEventListener("submit", handleLoginSubmit);
  passwordInput.addEventListener("input", () => {
    if (passwordInput.getAttribute("aria-invalid") === "true") {
      passwordInput.setAttribute("aria-invalid", "false");
      passwordInput.removeAttribute("aria-describedby");
      hideEl("login-error");
    }
  });
  document.getElementById("login-username").addEventListener("change", () => {
    hideEl("login-error");
    passwordInput.setAttribute("aria-invalid", "false");
    passwordInput.removeAttribute("aria-describedby");
  });
  togglePasswordBtn.addEventListener("click", () => {
    const isHidden = passwordInput.type === "password";
    passwordInput.type = isHidden ? "text" : "password";
    togglePasswordBtn.setAttribute("aria-pressed", String(isHidden));
    togglePasswordBtn.setAttribute("aria-label", isHidden ? "Hide password" : "Show password");
    togglePasswordBtn.textContent = isHidden ? "Hide" : "Show";
  });
  document.getElementById("logout-btn").addEventListener("click", showLoginScreen);

  document.getElementById("global-alert-close").addEventListener("click", () => hideEl("global-alert"));
  document.getElementById("refresh-all-btn").addEventListener("click", async () => {
    try {
      await loadHealth();
      await refreshCoreOperationalData();
    } catch (err) {
      showGlobalAlert("error", "Refresh Failed", err.message);
    }
  });

  // Tab 1 listeners
  document.getElementById("add-sale-line-btn").addEventListener("click", () => {
    document.getElementById("sale-lines").appendChild(buildSaleLineRow());
  });
  document.getElementById("sale-form").addEventListener("submit", handleSaleSubmit);
  document.getElementById("expire-now-btn").addEventListener("click", handleExpireNow);
  document.getElementById("wastage-form").addEventListener("submit", handleWastageSubmit);
  document.getElementById("stock-search").addEventListener("input", renderStockTable);

  // Tab 2 listeners
  document.getElementById("po-supplier-select").addEventListener("change", refreshPoLinesForSelectedSupplier);
  document.getElementById("add-po-line-btn").addEventListener("click", async () => {
    const supplierId = Number(document.getElementById("po-supplier-select").value);
    const offered = await getSupplierOfferedProducts(supplierId);
    document.getElementById("po-lines").appendChild(buildPoLineRow(offered));
  });
  document.getElementById("po-form").addEventListener("submit", handlePoSubmit);
  document.getElementById("receipt-po-item-select").addEventListener("change", updateReceiptRemainingHint);
  document.getElementById("receipt-form").addEventListener("submit", handleReceiptSubmit);

  // Tab 3 listeners
  document.getElementById("run-forecast-btn").addEventListener("click", handleRunForecastPipeline);
  document.getElementById("regen-suggestions-btn").addEventListener("click", handleRegenerateSuggestions);

  // Tab 4 listeners
  document.getElementById("forecast-product-select").addEventListener("change", async (e) => {
    const pid = Number(e.target.value);
    if (!pid) return;
    try {
      const acc = state.analyticsCache?.accuracyData || (await apiFetch("/api/analytics/forecast-accuracy"));
      await renderForecastSeriesChart(pid, acc);
    } catch (err) {
      showGlobalAlert("error", "Forecast Chart Error", err.message);
    }
  });

  const existingSession = getStoredSession();
  if (existingSession) {
    applyAuthenticatedRole(existingSession);
    await loadDashboardData();
  } else {
    showLoginScreen();
  }
});
