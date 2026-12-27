const STORAGE_KEY = "hintavahti_github_settings";

const DEFAULT_SETTINGS = {
  token: "",
  owner: "jmyllyka",
  repo: "hintavahti",
  branch: "main",
};

const state = {
  settings: loadSettings(),
  products: [],
  productsSha: null,
  deals: [],
  busy: false,
};

const els = {
  authStatusPill: document.getElementById("auth-status-pill"),
  authStatusText: document.getElementById("auth-status-text"),
  authBanner: document.getElementById("auth-banner"),
  dealsCountBadge: document.getElementById("deals-count-badge"),
  dealsContainer: document.getElementById("deals-container"),
  productsCountBadge: document.getElementById("products-count-badge"),
  productsContainer: document.getElementById("products-container"),
  refreshBtn: document.getElementById("refresh-btn"),
  openSettingsBtn: document.getElementById("open-settings-btn"),
  bannerLoginBtn: document.getElementById("banner-login-btn"),
  settingsModal: document.getElementById("settings-modal"),
  settingsForm: document.getElementById("settings-form"),
  ghToken: document.getElementById("gh-token"),
  ghOwner: document.getElementById("gh-owner"),
  ghRepo: document.getElementById("gh-repo"),
  ghBranch: document.getElementById("gh-branch"),
  clearTokenBtn: document.getElementById("clear-token-btn"),
  addForm: document.getElementById("add-product-form"),
  addName: document.getElementById("add-name"),
  addUrlField: document.getElementById("add-url-field"),
  addUrl: document.getElementById("add-url"),
  addSearchField: document.getElementById("add-search-field"),
  addSearch: document.getElementById("add-search"),
  addConditionLabel: document.getElementById("add-condition-label"),
  addConditionValue: document.getElementById("add-condition-value"),
  addSubmitBtn: document.getElementById("add-submit-btn"),
  editModal: document.getElementById("edit-modal"),
  editForm: document.getElementById("edit-product-form"),
  editIndex: document.getElementById("edit-index"),
  editName: document.getElementById("edit-name"),
  editUrlField: document.getElementById("edit-url-field"),
  editUrl: document.getElementById("edit-url"),
  editSearchField: document.getElementById("edit-search-field"),
  editSearch: document.getElementById("edit-search"),
  editConditionLabel: document.getElementById("edit-condition-label"),
  editConditionValue: document.getElementById("edit-condition-value"),
  editSubmitBtn: document.getElementById("edit-submit-btn"),
  toastContainer: document.getElementById("toast-container"),
};

function loadSettings() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_SETTINGS };
    const parsed = JSON.parse(raw);
    return {
      token: String(parsed.token || "").trim(),
      owner: String(parsed.owner || DEFAULT_SETTINGS.owner).trim(),
      repo: String(parsed.repo || DEFAULT_SETTINGS.repo).trim(),
      branch: String(parsed.branch || DEFAULT_SETTINGS.branch).trim(),
    };
  } catch {
    return { ...DEFAULT_SETTINGS };
  }
}

function saveSettings(next) {
  state.settings = { ...next };
  localStorage.setItem(STORAGE_KEY, JSON.stringify(state.settings));
}

function utf8ToBase64(text) {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary);
}

function base64ToUtf8(base64) {
  const clean = base64.replace(/\s+/g, "");
  const binary = atob(clean);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new TextDecoder("utf-8").decode(bytes);
}

function showToast(message, type = "info") {
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.textContent = message;
  els.toastContainer.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 4200);
}

function formatEur(value) {
  if (typeof value !== "number" || Number.isNaN(value)) return "-";
  return `${value.toFixed(2).replace(".", ",")} €`;
}

function formatPercent(value) {
  if (typeof value !== "number" || Number.isNaN(value)) return null;
  const formatted = Number.isInteger(value) ? String(value) : value.toFixed(1).replace(".", ",");
  return `${formatted} %`;
}

function formatTimestamp(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return iso;
  return dt.toLocaleString("fi-FI", {
    day: "numeric",
    month: "numeric",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function getDomain(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

function updateAuthUI() {
  const hasToken = Boolean(state.settings.token);
  els.authStatusPill.classList.toggle("status-connected", hasToken);
  els.authStatusPill.classList.toggle("status-disconnected", !hasToken);
  els.authStatusText.textContent = hasToken
    ? `${state.settings.owner}/${state.settings.repo}`
    : "Ei GitHub-avainta";
  els.authBanner.classList.toggle("hidden", hasToken);
}

function githubHeaders() {
  const headers = {
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
  };
  if (state.settings.token) {
    headers.Authorization = `Bearer ${state.settings.token}`;
  }
  return headers;
}

async function fetchRepoJson(path) {
  const { owner, repo, branch, token } = state.settings;

  if (token) {
    const url = `https://api.github.com/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/contents/${path}?ref=${encodeURIComponent(branch)}`;
    const resp = await fetch(url, {
      headers: githubHeaders(),
      cache: "no-store",
    });

    if (resp.status === 404 && path === "deals.json") {
      return { data: [], sha: null };
    }
    if (!resp.ok) {
      const errBody = await resp.json().catch(() => ({}));
      throw new Error(errBody.message || `GitHub API -virhe (${resp.status})`);
    }
    const payload = await resp.json();
    const decoded = base64ToUtf8(payload.content || "");
    return {
      data: JSON.parse(decoded),
      sha: payload.sha || null,
    };
  }

  // Julkinen luku-fallback (esim. jos repositorio on julkinen tai ajetaan paikallisesti HTTP-palvelimella)
  const localResp = await fetch(`./${path}`, { cache: "no-store" });
  if (!localResp.ok) {
    throw new Error("Kirjaudu GitHub-avaimella nähdäksesi tiedot.");
  }
  return {
    data: await localResp.json(),
    sha: null,
  };
}

async function saveProductsToGitHub(nextProducts, commitMessage) {
  const { owner, repo, branch, token } = state.settings;
  if (!token) {
    openSettingsModal();
    throw new Error("Syötä ensin GitHub Personal Access Token asetuksiin.");
  }

  if (!state.productsSha) {
    const latest = await fetchRepoJson("products.json");
    state.productsSha = latest.sha;
  }

  const content = `${JSON.stringify(nextProducts, null, 2)}\n`;
  const url = `https://api.github.com/repos/${encodeURIComponent(owner)}/${encodeURIComponent(repo)}/contents/products.json`;

  const doPut = async (sha) => {
    const resp = await fetch(url, {
      method: "PUT",
      headers: {
        ...githubHeaders(),
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        message: commitMessage,
        content: utf8ToBase64(content),
        sha,
        branch,
      }),
    });
    return resp;
  };

  let resp = await doPut(state.productsSha);
  if (resp.status === 409) {
    // Haetaan tuore sha ristiriitatilanteessa ja yritetään kerran uudelleen
    const latest = await fetchRepoJson("products.json");
    state.productsSha = latest.sha;
    resp = await doPut(state.productsSha);
  }

  if (!resp.ok) {
    const errBody = await resp.json().catch(() => ({}));
    throw new Error(errBody.message || `Tallennus epäonnistui (${resp.status})`);
  }

  const result = await resp.json();
  state.productsSha = result.content?.sha || state.productsSha;
  state.products = nextProducts;
}

function renderDeals() {
  const deals = Array.isArray(state.deals) ? state.deals : [];
  els.dealsCountBadge.textContent = `${deals.length} ${deals.length === 1 ? "tarjous" : "tarjousta"}`;
  els.dealsContainer.innerHTML = "";

  if (deals.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.innerHTML = state.settings.token
      ? "<strong>Ei aktiivisia tarjouksia tällä hetkellä</strong>Seurattavien tuotteiden hinnat eivät vielä täytä asetettuja tavoiterajoja."
      : "<strong>Tarjouksia ei voitu ladata</strong>Syötä GitHub-avain nähdäksesi ajantasaiset tarjoukset.";
    els.dealsContainer.appendChild(empty);
    return;
  }

  for (const deal of deals) {
    const card = document.createElement("article");
    card.className = "deal-card";

    const top = document.createElement("div");
    top.className = "deal-top";

    const badgeRow = document.createElement("div");
    badgeRow.className = "deal-badge-row";

    const badge = document.createElement("span");
    badge.className = "discount-badge";
    const pct = formatPercent(deal.discount_percent);
    badge.textContent = pct ? `-${pct}` : "Tavoitehinta!";

    const time = document.createElement("span");
    time.className = "deal-time";
    time.textContent = formatTimestamp(deal.checked_at);

    badgeRow.append(badge, time);

    const title = document.createElement("h3");
    title.className = "deal-title";
    title.textContent = deal.name || "Tuote";

    const storeText = deal.store || getDomain(deal.url);
    let storeBadge = null;
    if (storeText) {
      storeBadge = document.createElement("span");
      storeBadge.className = "deal-store";
      storeBadge.textContent = `Kauppa: ${storeText}`;
    }

    const prices = document.createElement("div");
    prices.className = "deal-prices";

    const current = document.createElement("span");
    current.className = "price-current";
    current.textContent = formatEur(deal.current_price);
    prices.appendChild(current);

    if (typeof deal.compare_price === "number" && deal.compare_price > deal.current_price) {
      const compare = document.createElement("span");
      compare.className = "price-compare";
      compare.textContent = formatEur(deal.compare_price);
      prices.appendChild(compare);
    }

    top.append(badgeRow, title);
    if (storeBadge) top.append(storeBadge);
    top.append(prices);

    const link = document.createElement("a");
    link.className = "btn btn-deal btn-full";
    link.href = deal.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = "Siirry kauppaan";

    card.append(top, link);
    els.dealsContainer.appendChild(card);
  }
}

function formatProductTargets(product) {
  const parts = [];
  if (typeof product.target_discount_percent === "number") {
    parts.push(`Alennus ≥ ${formatPercent(product.target_discount_percent)}`);
  }
  if (typeof product.target_price === "number") {
    parts.push(`Tavoitehinta ≤ ${formatEur(product.target_price)}`);
  }
  return parts.length ? parts.join(" · ") : "Ei rajaa asetettu";
}

function renderProducts() {
  const products = Array.isArray(state.products) ? state.products : [];
  els.productsCountBadge.textContent = `${products.length} ${products.length === 1 ? "tuote" : "tuotetta"}`;
  els.productsContainer.innerHTML = "";

  if (products.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.innerHTML = state.settings.token
      ? "<strong>Seurantalista on tyhjä</strong>Lisää ensimmäinen kosmetiikkatuote yllä olevalla lomakkeella."
      : "<strong>Tuotteita ei voitu ladata</strong>Syötä GitHub-avain ladataksesi ja muokataksesi tuoteluetteloa.";
    els.productsContainer.appendChild(empty);
    return;
  }

  products.forEach((product, index) => {
    const item = document.createElement("article");
    item.className = "product-item";

    const info = document.createElement("div");
    info.className = "product-info";

    const title = document.createElement("h3");
    title.className = "product-name";
    title.textContent = product.name || "Nimetön tuote";

    const meta = document.createElement("div");
    meta.className = "product-meta";

    const isSearch = Boolean(product.search_query && !product.url);
    const modePill = document.createElement("span");
    modePill.className = `mode-pill ${isSearch ? "mode-pill-search" : "mode-pill-url"}`;
    modePill.textContent = isSearch ? "Hakusanahaku" : "Suora linkki";

    const targetPill = document.createElement("span");
    targetPill.className = "target-pill";
    targetPill.textContent = formatProductTargets(product);

    meta.append(modePill, targetPill);

    if (isSearch) {
      const querySpan = document.createElement("span");
      querySpan.className = "search-query-text";
      querySpan.textContent = `Haku: "${product.search_query}" (Suomeen toimittavat kaupat)`;
      meta.append(querySpan);
    } else if (product.url) {
      const link = document.createElement("a");
      link.className = "product-link";
      link.href = product.url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = getDomain(product.url);
      link.title = product.url;
      meta.append(link);
    }

    info.append(title, meta);

    const actions = document.createElement("div");
    actions.className = "product-actions";

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn btn-secondary btn-sm";
    editBtn.textContent = "Muokkaa";
    editBtn.addEventListener("click", () => openEditModal(index));

    const deleteBtn = document.createElement("button");
    deleteBtn.type = "button";
    deleteBtn.className = "btn btn-danger-ghost btn-sm";
    deleteBtn.textContent = "Poista";
    deleteBtn.addEventListener("click", () => handleDeleteProduct(index));

    actions.append(editBtn, deleteBtn);
    item.append(info, actions);
    els.productsContainer.appendChild(item);
  });
}

async function refreshAll({ silent = false } = {}) {
  if (state.busy) return;
  state.busy = true;
  els.refreshBtn.disabled = true;

  try {
    const [dealsRes, productsRes] = await Promise.all([
      fetchRepoJson("deals.json"),
      fetchRepoJson("products.json"),
    ]);

    state.deals = Array.isArray(dealsRes.data) ? dealsRes.data : [];
    state.products = Array.isArray(productsRes.data) ? productsRes.data : [];
    state.productsSha = productsRes.sha;

    renderDeals();
    renderProducts();

    if (!silent) {
      showToast("Tiedot päivitetty.", "success");
    }
  } catch (err) {
    renderDeals();
    renderProducts();
    if (!silent || state.settings.token) {
      showToast(err.message || "Tietojen haku epäonnistui.", "error");
    }
  } finally {
    state.busy = false;
    els.refreshBtn.disabled = false;
  }
}

function updateTrackingFields(radioName, urlFieldEl, urlInputEl, searchFieldEl, searchInputEl, nameInputEl) {
  const checked = document.querySelector(`input[name="${radioName}"]:checked`);
  const mode = checked ? checked.value : "url";
  const isSearch = mode === "search";

  urlFieldEl.classList.toggle("hidden", isSearch);
  urlInputEl.disabled = isSearch;
  urlInputEl.required = !isSearch;

  searchFieldEl.classList.toggle("hidden", !isSearch);
  searchInputEl.disabled = !isSearch;
  searchInputEl.required = false; // Jos tyhjä, käytetään Tuotteen nimi -kenttää

  if (nameInputEl) {
    nameInputEl.placeholder = isSearch
      ? "esim. Diesel D-Vider farkut"
      : "esim. Biotherm Aquapower Gel 75ml (Lyko)";
  }
}

function updateConditionInput(radioName, labelEl, inputEl) {
  const checked = document.querySelector(`input[name="${radioName}"]:checked`);
  const mode = checked ? checked.value : "discount";
  if (mode === "price") {
    labelEl.textContent = "Tavoitehinta (€)";
    inputEl.min = "0.01";
    inputEl.max = "99999";
    inputEl.step = "0.01";
    inputEl.placeholder = "49.90";
  } else {
    labelEl.textContent = "Vaadittu alennus (%)";
    inputEl.min = "1";
    inputEl.max = "99";
    inputEl.step = "0.5";
    inputEl.placeholder = "40";
  }
}

function buildProductObject(name, trackingMode, urlValue, searchValue, conditionType, rawValue) {
  const value = Number(rawValue);
  const trimmedName = name.trim();
  if (!trimmedName) {
    throw new Error("Syötä tuotteen nimi.");
  }

  const product = { name: trimmedName };

  if (trackingMode === "search") {
    const query = searchValue.trim() || trimmedName;
    if (query.length < 2) {
      throw new Error("Syötä hakusana (vähintään 2 merkkiä).");
    }
    product.search_query = query;
  } else {
    const trimmedUrl = urlValue.trim();
    try {
      const parsed = new URL(trimmedUrl);
      if (!["http:", "https:"].includes(parsed.protocol)) {
        throw new Error();
      }
    } catch {
      throw new Error("Syötä kelvollinen URL-osoite (https://...).");
    }
    product.url = trimmedUrl;
  }

  if (!Number.isFinite(value) || value <= 0) {
    throw new Error("Syötä kelvollinen raja-arvo.");
  }

  if (conditionType === "discount") {
    if (value >= 100) {
      throw new Error("Alennusprosentin tulee olla välillä 1–99 %.");
    }
    product.target_discount_percent = Math.round(value * 10) / 10;
  } else {
    product.target_price = Math.round(value * 100) / 100;
  }

  return product;
}

async function handleAddProduct(event) {
  event.preventDefault();
  if (!state.settings.token) {
    openSettingsModal();
    showToast("Syötä ensin GitHub-avain asetuksiin.", "error");
    return;
  }

  const trackingMode = document.querySelector('input[name="add-tracking-mode"]:checked')?.value || "url";
  const conditionMode = document.querySelector('input[name="add-condition-type"]:checked')?.value || "discount";
  let newProduct;
  try {
    newProduct = buildProductObject(
      els.addName.value,
      trackingMode,
      els.addUrl.value,
      els.addSearch.value,
      conditionMode,
      els.addConditionValue.value
    );
  } catch (err) {
    showToast(err.message, "error");
    return;
  }

  els.addSubmitBtn.disabled = true;
  try {
    const nextProducts = [...state.products, newProduct];
    await saveProductsToGitHub(nextProducts, `feat: lisää tuote ${newProduct.name}`);
    els.addForm.reset();
    updateTrackingFields("add-tracking-mode", els.addUrlField, els.addUrl, els.addSearchField, els.addSearch, els.addName);
    updateConditionInput("add-condition-type", els.addConditionLabel, els.addConditionValue);
    renderProducts();
    showToast("Tuote lisätty ja tallennettu GitHubiin.", "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    els.addSubmitBtn.disabled = false;
  }
}

function openEditModal(index) {
  const product = state.products[index];
  if (!product) return;

  els.editIndex.value = String(index);
  els.editName.value = product.name || "";

  const isSearch = Boolean(product.search_query && !product.url);
  const trackingVal = isSearch ? "search" : "url";
  const trackingRadio = document.querySelector(`input[name="edit-tracking-mode"][value="${trackingVal}"]`);
  if (trackingRadio) trackingRadio.checked = true;
  updateTrackingFields("edit-tracking-mode", els.editUrlField, els.editUrl, els.editSearchField, els.editSearch, els.editName);
  els.editUrl.value = product.url || "";
  els.editSearch.value = product.search_query || "";

  const isPrice = product.target_price != null && product.target_discount_percent == null;
  const radioVal = isPrice ? "price" : "discount";
  const radio = document.querySelector(`input[name="edit-condition-type"][value="${radioVal}"]`);
  if (radio) radio.checked = true;

  updateConditionInput("edit-condition-type", els.editConditionLabel, els.editConditionValue);
  els.editConditionValue.value = isPrice
    ? String(product.target_price)
    : String(product.target_discount_percent ?? 40);

  els.editModal.showModal();
}

async function handleEditProduct(event) {
  event.preventDefault();
  const index = Number(els.editIndex.value);
  if (!Number.isInteger(index) || index < 0 || index >= state.products.length) {
    return;
  }

  const trackingMode = document.querySelector('input[name="edit-tracking-mode"]:checked')?.value || "url";
  const conditionMode = document.querySelector('input[name="edit-condition-type"]:checked')?.value || "discount";
  let updated;
  try {
    updated = buildProductObject(
      els.editName.value,
      trackingMode,
      els.editUrl.value,
      els.editSearch.value,
      conditionMode,
      els.editConditionValue.value
    );
  } catch (err) {
    showToast(err.message, "error");
    return;
  }

  els.editSubmitBtn.disabled = true;
  try {
    const nextProducts = state.products.map((item, idx) => (idx === index ? updated : item));
    await saveProductsToGitHub(nextProducts, `chore: päivitä tuote ${updated.name}`);
    els.editModal.close();
    renderProducts();
    showToast("Tuotteen muutokset tallennettu.", "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    els.editSubmitBtn.disabled = false;
  }
}

async function handleDeleteProduct(index) {
  const product = state.products[index];
  if (!product) return;

  const confirmed = window.confirm(`Poistetaanko tuote "${product.name}" seurantalistalta?`);
  if (!confirmed) return;

  try {
    const nextProducts = state.products.filter((_, idx) => idx !== index);
    await saveProductsToGitHub(nextProducts, `chore: poista tuote ${product.name}`);
    renderProducts();
    showToast("Tuote poistettu.", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

function openSettingsModal() {
  els.ghToken.value = state.settings.token;
  els.ghOwner.value = state.settings.owner;
  els.ghRepo.value = state.settings.repo;
  els.ghBranch.value = state.settings.branch;
  els.settingsModal.showModal();
}

function bindEvents() {
  els.refreshBtn.addEventListener("click", () => refreshAll());
  els.openSettingsBtn.addEventListener("click", openSettingsModal);
  els.bannerLoginBtn.addEventListener("click", openSettingsModal);

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = document.getElementById(btn.getAttribute("data-close-modal"));
      if (target) target.close();
    });
  });

  els.settingsForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    saveSettings({
      token: els.ghToken.value.trim(),
      owner: els.ghOwner.value.trim() || DEFAULT_SETTINGS.owner,
      repo: els.ghRepo.value.trim() || DEFAULT_SETTINGS.repo,
      branch: els.ghBranch.value.trim() || DEFAULT_SETTINGS.branch,
    });
    updateAuthUI();
    els.settingsModal.close();
    await refreshAll();
  });

  els.clearTokenBtn.addEventListener("click", () => {
    saveSettings({
      ...state.settings,
      token: "",
    });
    els.ghToken.value = "";
    state.productsSha = null;
    state.deals = [];
    state.products = [];
    updateAuthUI();
    renderDeals();
    renderProducts();
    els.settingsModal.close();
    showToast("GitHub-avain poistettu selaimesta.", "info");
  });

  document.querySelectorAll('input[name="add-tracking-mode"]').forEach((radio) => {
    radio.addEventListener("change", () =>
      updateTrackingFields("add-tracking-mode", els.addUrlField, els.addUrl, els.addSearchField, els.addSearch, els.addName)
    );
  });

  document.querySelectorAll('input[name="edit-tracking-mode"]').forEach((radio) => {
    radio.addEventListener("change", () =>
      updateTrackingFields("edit-tracking-mode", els.editUrlField, els.editUrl, els.editSearchField, els.editSearch, els.editName)
    );
  });

  document.querySelectorAll('input[name="add-condition-type"]').forEach((radio) => {
    radio.addEventListener("change", () =>
      updateConditionInput("add-condition-type", els.addConditionLabel, els.addConditionValue)
    );
  });

  document.querySelectorAll('input[name="edit-condition-type"]').forEach((radio) => {
    radio.addEventListener("change", () =>
      updateConditionInput("edit-condition-type", els.editConditionLabel, els.editConditionValue)
    );
  });

  els.addForm.addEventListener("submit", handleAddProduct);
  els.editForm.addEventListener("submit", handleEditProduct);
}

bindEvents();
updateAuthUI();
updateTrackingFields("add-tracking-mode", els.addUrlField, els.addUrl, els.addSearchField, els.addSearch, els.addName);
updateConditionInput("add-condition-type", els.addConditionLabel, els.addConditionValue);
refreshAll({ silent: true });
