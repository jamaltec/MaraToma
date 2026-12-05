// Maratona: tela principal (lista, detalhe, busca, menu).
import { api, ApiError } from "./api.js";
import { qrSvg } from "./qr.js";
import * as U from "./util.js";

const $ = (sel, root = document) => root.querySelector(sel);
const esc = U.escapeHtml;

// ---------------------------------------------------------------- preferências (só neste aparelho)

const prefs = {
  get(key, fallback) {
    try {
      const raw = localStorage.getItem(`maratona:${key}`);
      return raw === null ? fallback : JSON.parse(raw);
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(`maratona:${key}`, JSON.stringify(value));
    } catch {
      /* navegador sem armazenamento: tudo bem */
    }
  },
};

const SORTS = {
  watching: [
    ["recent", "Recentes"],
    ["remaining", "Perto do fim"],
    ["title", "A–Z"],
  ],
  planning: [
    ["recent", "Recentes"],
    ["short", "Mais curtos"],
    ["title", "A–Z"],
  ],
  completed: [
    ["recent", "Recentes"],
    ["rating", "Maior nota"],
    ["title", "A–Z"],
  ],
};

function tabFromHash() {
  const hash = decodeURIComponent(location.hash.replace(/^#/, ""));
  const tab = U.TABS.find((t) => t.hash === hash || t.key === hash);
  return tab ? tab.key : null;
}

const state = {
  entries: [],
  loaded: false,
  loadError: null,
  sync: null,
  tab: tabFromHash() || "watching",
  lang: prefs.get("lang", "english"),
  sort: prefs.get("sort", {}),
  busy: new Set(),
  bannerDismissed: false,
  search: { query: "", results: null, loading: false, error: null, hint: "" },
  detail: null, // { animeId, seed, data, loading, synopsisOpen }
  menuView: "main",
  serverInfo: null,
};

// ---------------------------------------------------------------- utilidades da lista

const entryById = (id) => state.entries.find((e) => e.id === id);
const entryByAnime = (animeId) => state.entries.find((e) => e.animeId === animeId);
const title = (anime) => U.displayTitle(anime, state.lang);
const statusLabel = (s) => (U.STATUS[s] ? U.STATUS[s].label : s || "");

function upsertEntry(entry) {
  if (!entry) return;
  const i = state.entries.findIndex((e) => e.id === entry.id);
  if (i >= 0) state.entries[i] = entry;
  else state.entries.unshift(entry);
}

function removeEntryLocal(id) {
  state.entries = state.entries.filter((e) => e.id !== id);
}

function remainingEpisodes(entry) {
  const eps = entry.anime.episodes;
  return eps ? Math.max(0, eps - entry.progress) : 9999;
}

function sortEntries(list, tab, key) {
  const t = (e) => title(e.anime).toLowerCase();
  const recentOf = (e) => (tab === "completed" ? e.completedAt || e.updatedAt : e.updatedAt) || "";
  const recent = (a, b) => recentOf(b).localeCompare(recentOf(a));
  const compare = {
    recent,
    title: (a, b) => t(a).localeCompare(t(b), "pt-BR"),
    rating: (a, b) => (b.rating || 0) - (a.rating || 0) || recent(a, b),
    remaining: (a, b) => remainingEpisodes(a) - remainingEpisodes(b) || recent(a, b),
    short: (a, b) => (U.totalMinutes(a.anime) || 1e9) - (U.totalMinutes(b.anime) || 1e9) || recent(a, b),
  }[key] || recent;
  return [...list].sort(compare);
}

function currentSort() {
  const options = SORTS[state.tab];
  const saved = state.sort[state.tab];
  return options.some(([k]) => k === saved) ? saved : options[0][0];
}

// ---------------------------------------------------------------- camadas + botão voltar do Android

const layers = [];

function pushLayer(name, close) {
  layers.push({ name, close });
  history.pushState({ maratonaLayer: layers.length }, "");
}

function closeLayer(name) {
  const top = layers[layers.length - 1];
  if (top && top.name === name) history.back();
}

function hasLayer(name) {
  return layers.some((l) => l.name === name);
}

window.addEventListener("popstate", () => {
  const top = layers.pop();
  if (top) top.close();
});

if (history.state && history.state.maratonaLayer) history.replaceState(null, "");

// ---------------------------------------------------------------- capas

function coverHtml(anime, { badge = "" } = {}) {
  const name = title(anime);
  const cover = anime.cover || {};
  const color = U.safeColor(cover.color, name);
  const src = cover.local || cover.url;
  const fallback = cover.local && cover.url ? cover.url : "";
  const img = src
    ? `<img src="${esc(src)}" alt="" loading="lazy" decoding="async"${fallback ? ` data-fallback="${esc(fallback)}"` : ""}>`
    : "";
  return `<span class="cover" style="--cover-color:${color}"><span class="cover-fallback">${esc(name)}</span>${img}${badge}</span>`;
}

// Capa local falhou -> tenta a do AniList -> fica o quadro colorido com o título.
document.addEventListener(
  "error",
  (event) => {
    const img = event.target;
    if (!(img instanceof HTMLImageElement) || !img.closest(".cover")) return;
    const fallback = img.dataset.fallback;
    if (fallback) {
      delete img.dataset.fallback;
      img.src = fallback;
    } else {
      img.remove();
    }
  },
  true,
);

// ---------------------------------------------------------------- abas, estatísticas e grade

function renderTabs() {
  const counts = { watching: 0, planning: 0, completed: 0 };
  for (const e of state.entries) if (e.status in counts) counts[e.status] += 1;
  $("#tabs").innerHTML = U.TABS.map((t) => {
    const selected = t.key === state.tab;
    return `<button type="button" class="tab" role="tab" data-action="tab" data-tab="${t.key}"
      aria-selected="${selected}" style="--tab-color:${U.STATUS[t.key].color}">
      ${esc(t.label)} <span class="count">${state.loaded ? counts[t.key] : "·"}</span></button>`;
  }).join("");
}

function renderStats(list) {
  const el = $("#stats");
  if (!state.loaded) {
    el.textContent = "";
    return;
  }
  const n = list.length;
  const sep = '<span class="sep">·</span>';
  let html = "";
  if (state.tab === "watching") {
    const left = list.reduce((sum, e) => sum + U.remainingMinutes(e), 0);
    html = `<strong>${n}</strong> em andamento`;
    if (left) html += `${sep}faltam <strong>${U.formatMinutes(left)}</strong>`;
  } else if (state.tab === "planning") {
    const total = list.reduce((sum, e) => sum + U.totalMinutes(e.anime), 0);
    html = `<strong>${n}</strong> na fila`;
    if (total) html += `${sep}<strong>${U.formatMinutes(total)}</strong> de maratona`;
  } else {
    const watched = state.entries.reduce((sum, e) => sum + (e.progress || 0) * (e.anime.duration || 0), 0);
    const rated = list.filter((e) => e.rating);
    html = `<strong>${n}</strong> ${n === 1 ? "assistido" : "assistidos"}`;
    if (watched) html += `${sep}<strong>${U.formatMinutes(watched)}</strong> vistas`;
    if (rated.length) {
      const avg = rated.reduce((s, e) => s + e.rating, 0) / rated.length;
      html += `${sep}média <strong>${avg.toFixed(1).replace(".", ",")}★</strong>`;
    }
  }
  el.innerHTML = html;
}

function renderSortSelect() {
  const value = currentSort();
  $("#sort-select").innerHTML = SORTS[state.tab]
    .map(([k, label]) => `<option value="${k}"${k === value ? " selected" : ""}>${esc(label)}</option>`)
    .join("");
}

function cardHtml(entry) {
  const a = entry.anime;
  const name = title(a);
  const eps = a.episodes;
  const p = entry.progress || 0;
  let meta = "";
  if (entry.status === "watching") {
    const pct = eps ? Math.min(100, (p / eps) * 100) : 0;
    const left = U.formatMinutes(U.remainingMinutes(entry));
    const busy = state.busy.has(entry.id);
    meta = `
      <div class="progress"><span style="width:${pct.toFixed(1)}%"></span></div>
      <div class="card-progress">
        <span class="ep">Ep ${p}${eps ? `<small>/${eps}</small>` : ""}</span>
        <button type="button" class="plus-one" data-action="plus-one" data-id="${entry.id}"${busy ? " disabled" : ""}
          aria-label="Vi o episódio ${p + 1} de ${esc(name)}">+1</button>
      </div>
      ${left ? `<div class="card-meta"><span class="muted">faltam ${left}</span></div>` : ""}`;
  } else if (entry.status === "completed") {
    meta = `<div class="card-meta">${
      entry.rating
        ? `<span class="stars-text" aria-label="${esc(U.formatRatingText(entry.rating))}">${U.formatStars(entry.rating)}</span>`
        : '<span class="muted">☆ dar nota</span>'
    }</div>`;
  } else {
    const bits = [];
    if (eps) bits.push(U.plural(eps, "ep", "eps"));
    const total = U.formatMinutes(U.totalMinutes(a));
    if (total) bits.push(total);
    meta = `<div class="card-meta"><span class="muted">${esc(bits.join(" · "))}</span></div>`;
  }
  return `<article class="card" data-entry="${entry.id}">
    <button type="button" class="card-open" data-action="open" data-anime="${a.id}" aria-label="Abrir ${esc(name)}">${coverHtml(a)}</button>
    <h3 class="card-title" title="${esc(name)}">${esc(name)}</h3>
    ${meta}
  </article>`;
}

const EMPTY = {
  watching: {
    title: "Nada em andamento",
    text: "Escolha um anime da fila e aperte +1 quando ver o primeiro episódio.",
    button: '<button type="button" class="btn primary" data-action="tab" data-tab="planning">Ver a fila</button>',
  },
  planning: {
    title: "Fila vazia",
    text: "Busque um anime lá em cima para guardar para depois.",
    button: '<button type="button" class="btn primary" data-action="focus-search">Buscar anime</button>',
  },
  completed: {
    title: "Nenhum assistido ainda",
    text: "Quando você chegar no último episódio, o anime aparece aqui.",
    button: '<button type="button" class="btn" data-action="tab" data-tab="watching">Ver Assistindo</button>',
  },
};

function renderList() {
  renderTabs();
  renderSortSelect();
  const grid = $("#grid");
  if (!state.loaded) {
    if (state.loadError) {
      grid.innerHTML = `<div class="empty"><h2>Não consegui carregar a lista</h2><p>${esc(state.loadError)}</p>
        <button type="button" class="btn primary" data-action="reload">Tentar de novo</button></div>`;
    } else {
      grid.innerHTML = Array.from({ length: 6 }, () =>
        '<div class="card skeleton"><span class="cover"></span><span class="card-title"></span></div>').join("");
    }
    renderStats([]);
    return;
  }
  const list = sortEntries(
    state.entries.filter((e) => e.status === state.tab),
    state.tab,
    currentSort(),
  );
  renderStats(list);
  if (!list.length) {
    const e = EMPTY[state.tab];
    grid.innerHTML = `<div class="empty"><h2>${e.title}</h2><p>${e.text}</p>${e.button}</div>`;
    return;
  }
  grid.innerHTML = list.map(cardHtml).join("");
}

function renderBanner() {
  const box = $("#sync-banner");
  const sync = state.sync || {};
  const pending = state.entries.some((e) => e.anime.pendingSync || !e.anime.fetched);
  let html = "";
  if (sync.running && pending) {
    html = '<div class="banner"><span class="spinner"></span><span>Buscando capas e dados no AniList…</span></div>';
  } else if (sync.lastError && !state.bannerDismissed) {
    html = `<div class="banner warn"><span>${esc(sync.lastError)} Usando os dados já salvos.</span>
      <button type="button" class="link-btn" data-action="sync">Tentar de novo</button>
      <button type="button" data-action="dismiss-banner" aria-label="Fechar aviso">${U.icon("close", 16)}</button></div>`;
  }
  box.innerHTML = html;
  box.hidden = !html;
}

function setTab(tab) {
  if (!SORTS[tab]) return;
  state.tab = tab;
  const hash = U.TABS.find((t) => t.key === tab).hash;
  history.replaceState(history.state, "", `#${hash}`);
  if (!$("#search-view").hidden) closeLayer("search");
  renderList();
  window.scrollTo({ top: 0 });
}

// ---------------------------------------------------------------- carregar a lista

let syncTimer = null;

async function loadLibrary() {
  clearTimeout(syncTimer);
  try {
    const data = await api.library();
    state.entries = data.entries || [];
    state.sync = data.sync || null;
    state.loaded = true;
    state.loadError = null;
  } catch (err) {
    if (!state.loaded) state.loadError = err.message;
    else toast(err.message, { kind: "error" });
  }
  renderList();
  renderBanner();
  const typing = document.activeElement && document.activeElement.matches("#sheet-panel input");
  if (state.detail && !$("#sheet").hidden && !typing) renderDetail();
  if (state.sync && state.sync.running) syncTimer = setTimeout(loadLibrary, 2500);
}

// ---------------------------------------------------------------- toasts e confete

function toast(message, { kind = "", action = null, duration = 3500 } = {}) {
  const box = $("#toasts");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.setAttribute("role", kind === "error" ? "alert" : "status");
  const text = document.createElement("span");
  text.textContent = message;
  el.append(text);
  let timer = null;
  const dismiss = () => {
    clearTimeout(timer);
    el.classList.add("leaving");
    setTimeout(() => el.remove(), 220);
  };
  if (action) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = action.label;
    btn.addEventListener("click", () => {
      dismiss();
      action.run();
    });
    el.append(btn);
  }
  box.append(el);
  while (box.children.length > 3) box.firstElementChild.remove();
  timer = setTimeout(dismiss, action ? Math.max(duration, 6000) : duration);
  return dismiss;
}

function confetti() {
  if (U.prefersReducedMotion()) return;
  const canvas = $("#confetti");
  const ctx = canvas.getContext("2d");
  const w = window.innerWidth;
  const h = window.innerHeight;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const colors = ["#ff8000", "#40bcf4", "#00e054", "#ffffff", "#ffd23f"];
  const parts = Array.from({ length: 150 }, (_, i) => ({
    x: w / 2 + (Math.random() - 0.5) * 120,
    y: h * 0.65,
    vx: (Math.random() - 0.5) * 14,
    vy: -Math.random() * 15 - 7,
    size: 5 + Math.random() * 6,
    rot: Math.random() * Math.PI,
    vr: (Math.random() - 0.5) * 0.35,
    color: colors[i % colors.length],
  }));
  const start = performance.now();
  const total = 2300;
  function frame(now) {
    const t = now - start;
    ctx.clearRect(0, 0, w, h);
    ctx.globalAlpha = Math.max(0, 1 - t / total);
    for (const p of parts) {
      p.vy += 0.38;
      p.vx *= 0.985;
      p.x += p.vx;
      p.y += p.vy;
      p.rot += p.vr;
      ctx.save();
      ctx.translate(p.x, p.y);
      ctx.rotate(p.rot);
      ctx.fillStyle = p.color;
      ctx.fillRect(-p.size / 2, -p.size / 4, p.size, p.size / 2);
      ctx.restore();
    }
    if (t < total) requestAnimationFrame(frame);
    else ctx.clearRect(0, 0, w, h);
  }
  requestAnimationFrame(frame);
}

// ---------------------------------------------------------------- mudanças na lista

function undoTo(before) {
  return {
    label: "Desfazer",
    run: () => changeEntry(before.id, { status: before.status, progress: before.progress, rating: before.rating }, { silent: true }),
  };
}

function celebrate(entry, flags, before) {
  const name = title(entry.anime);
  if (flags.completed) {
    confetti();
    toast(`🎉 Terminou ${name}! Que nota você dá?`, {
      kind: "win",
      duration: 7000,
      action: { label: "Dar nota", run: () => openDetail(entry.animeId) },
    });
    return true;
  }
  if (flags.started) {
    toast(`▶ ${name} foi para Assistindo. Bom episódio!`, { kind: "win", action: undoTo(before) });
    return true;
  }
  return false;
}

async function changeEntry(entryId, patch, { silent = false, optimistic = null } = {}) {
  const entry = entryById(entryId);
  if (!entry) return null;
  const before = { ...entry };
  if (optimistic) {
    upsertEntry({ ...entry, ...optimistic });
    refreshViews();
  }
  try {
    const res = await api.update(entryId, patch);
    upsertEntry(res.entry);
    refreshViews();
    refreshDetailHistory(res.entry.animeId);
    if (!silent) celebrate(res.entry, res.flags || {}, before);
    return res;
  } catch (err) {
    upsertEntry(before);
    refreshViews();
    toast(err.message, { kind: "error" });
    if (err instanceof ApiError && err.status === 404) loadLibrary();
    return null;
  }
}

async function plusOne(entryId) {
  const entry = entryById(entryId);
  if (!entry || state.busy.has(entryId)) return;
  const eps = entry.anime.episodes;
  if (eps && entry.progress >= eps) return;
  state.busy.add(entryId);
  const before = { ...entry };
  const res = await changeEntry(entryId, { progressDelta: 1 }, {
    silent: true,
    optimistic: { progress: entry.progress + 1 },
  });
  state.busy.delete(entryId);
  refreshViews();
  if (!res) return;
  const card = document.querySelector(`.card[data-entry="${entryId}"] .plus-one`);
  if (card) card.classList.add("pop");
  if (!celebrate(res.entry, res.flags || {}, before)) {
    const e = res.entry;
    const total = e.anime.episodes ? ` de ${e.anime.episodes}` : "";
    toast(`✓ Ep ${e.progress}${total} de ${title(e.anime)}`, { action: undoTo(before) });
  }
}

async function addToList(animeId, status, { seed = null } = {}) {
  try {
    const res = await api.add(animeId, status);
    upsertEntry(res.entry);
    markSearchResult(animeId, res.entry);
    markRelation(animeId, res.entry);
    refreshViews();
    refreshDetailHistory(animeId);
    const name = title(res.entry.anime || seed || {});
    if (status === "completed") confetti();
    toast(`✓ ${name} em ${U.STATUS[status].short}`, {
      kind: "win",
      action: { label: "Desfazer", run: () => removeEntry(res.entry.id, { undo: false }) },
    });
    return res.entry;
  } catch (err) {
    toast(err.message, { kind: "error" });
    if (err instanceof ApiError && err.status === 409) loadLibrary();
    return null;
  }
}

async function removeEntry(entryId, { undo = true } = {}) {
  const entry = entryById(entryId);
  if (!entry) return;
  try {
    const res = await api.remove(entryId);
    const snap = res.removed || entry;
    removeEntryLocal(entryId);
    markSearchResult(entry.animeId, null);
    markRelation(entry.animeId, null);
    refreshViews();
    if (undo) {
      toast(`${title(entry.anime)} saiu da lista`, {
        action: {
          label: "Desfazer",
          run: async () => {
            try {
              const r = await api.add(snap.animeId, snap.status, { progress: snap.progress, rating: snap.rating });
              upsertEntry(r.entry);
              markSearchResult(snap.animeId, r.entry);
              refreshViews();
            } catch (err) {
              toast(err.message, { kind: "error" });
            }
          },
        },
      });
    }
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

function refreshViews() {
  renderList();
  if (!$("#search-view").hidden) renderResults();
  if (state.detail && !$("#sheet").hidden) renderDetail();
}

// ---------------------------------------------------------------- busca

const searchInput = $("#search-input");
let searchAbort = null;

function openSearchView() {
  if ($("#search-view").hidden) {
    $("#search-view").hidden = false;
    $("#list-view").hidden = true;
    pushLayer("search", hideSearchView);
  }
}

function hideSearchView() {
  if (searchAbort) searchAbort.abort();
  runSearch.cancel();
  searchInput.value = "";
  $("#search-clear").hidden = true;
  state.search = { query: "", results: null, loading: false, error: null, hint: "" };
  $("#search-view").hidden = true;
  $("#list-view").hidden = false;
  renderList();
}

const runSearch = U.debounce(async (q) => {
  if (searchAbort) searchAbort.abort();
  searchAbort = new AbortController();
  try {
    const data = await api.search(q, searchAbort.signal);
    if (q !== state.search.query) return;
    state.search.results = data.results || [];
    state.search.error = null;
  } catch (err) {
    if (err && err.name === "AbortError") return;
    if (q !== state.search.query) return;
    state.search.results = null;
    state.search.error = searchErrorText(err);
  }
  state.search.loading = false;
  renderResults();
}, 350);

function searchErrorText(err) {
  if (err instanceof ApiError) {
    if (err.status === 503) return "Sem internet ou o AniList está fora do ar. Tente de novo em instantes.";
    if (err.status === 429) return "Muitas buscas seguidas. Espere um minutinho e tente de novo.";
  }
  return err.message || "Não consegui buscar agora.";
}

function onSearchInput() {
  const q = searchInput.value.trim();
  $("#search-clear").hidden = !searchInput.value;
  if (!q) {
    if (!$("#search-view").hidden) closeLayer("search");
    return;
  }
  openSearchView();
  state.search.query = q;
  if (q.length < 2) {
    runSearch.cancel();
    state.search.loading = false;
    state.search.hint = "Digite pelo menos 2 letras.";
    renderResults();
    return;
  }
  state.search.hint = "";
  state.search.loading = true;
  renderResults();
  runSearch(q);
}

function resultActions(item) {
  const entry = entryByAnime(item.id) || item.entry;
  if (entry) {
    return `<button type="button" class="chip status-${entry.status}" data-action="open" data-anime="${item.id}">
      ${U.icon(U.STATUS[entry.status]?.icon || "check", 13)} ${esc(statusLabel(entry.status))}</button>`;
  }
  return `
    <button type="button" class="btn small" data-action="add" data-status="planning" data-anime="${item.id}">${U.icon("plus", 15)} Fila</button>
    <button type="button" class="btn small ghost" data-action="add" data-status="watching" data-anime="${item.id}">Assistindo</button>
    <button type="button" class="btn small ghost" data-action="add" data-status="completed" data-anime="${item.id}">Já vi</button>`;
}

function renderResults() {
  const box = $("#results");
  const s = state.search;
  $("#search-heading").textContent = s.query ? `Resultados para “${s.query}”` : "Resultados";
  if (s.hint) {
    box.innerHTML = `<p class="notice">${esc(s.hint)}</p>`;
    return;
  }
  if (s.loading && !s.results) {
    box.innerHTML = '<p class="notice loading-line" style="justify-content:center"><span class="spinner"></span> Buscando no AniList…</p>';
    return;
  }
  if (s.error) {
    box.innerHTML = `<p class="notice">${esc(s.error)}</p>`;
    return;
  }
  if (!s.results || !s.results.length) {
    box.innerHTML = '<p class="notice">Nada encontrado. Tente o nome em inglês ou em japonês (romaji).</p>';
    return;
  }
  box.innerHTML = s.results
    .map((item) => {
      const bits = [item.seasonYear, U.formatLabel(item.format), item.episodes ? U.plural(item.episodes, "ep", "eps") : ""]
        .filter(Boolean);
      const alt = U.secondaryTitle(item, state.lang);
      return `<div class="result">
        <button type="button" class="result-open" data-action="open" data-anime="${item.id}">
          ${coverHtml(item)}
          <span class="result-text">
            <p class="result-title">${esc(title(item))}</p>
            ${alt ? `<p class="result-sub">${esc(alt)}</p>` : ""}
            <p class="result-sub">${esc(bits.join(" · "))}</p>
          </span>
        </button>
        <div class="result-actions">${resultActions(item)}</div>
      </div>`;
    })
    .join("");
}

function markSearchResult(animeId, entry) {
  const item = (state.search.results || []).find((r) => r.id === animeId);
  if (item) item.entry = entry ? { id: entry.id, status: entry.status, progress: entry.progress } : null;
}

function searchSeed(animeId) {
  return (state.search.results || []).find((r) => r.id === animeId) || null;
}

// ---------------------------------------------------------------- detalhe

let lastFocus = null;

function relationToAnime(rel) {
  return {
    id: rel.id,
    title: { romaji: rel.title_romaji, english: rel.title_english, native: rel.title_native },
    cover: { url: rel.cover_url, color: rel.cover_color, local: null },
    format: rel.format,
    episodes: rel.episodes,
    seasonYear: rel.season_year,
    status: rel.status,
  };
}

function markRelation(animeId, entry) {
  const rels = state.detail?.data?.anime?.relations;
  if (!rels) return;
  for (const rel of rels) {
    if (rel.id === animeId) rel.entry = entry ? { id: entry.id, status: entry.status, progress: entry.progress } : null;
  }
}

function openDetail(animeId, seed = null) {
  const sheet = $("#sheet");
  const known = entryByAnime(animeId);
  state.detail = {
    animeId,
    seed: seed || known?.anime || searchSeed(animeId),
    data: null,
    loading: true,
    synopsisOpen: false,
  };
  if (sheet.hidden) {
    lastFocus = document.activeElement;
    sheet.hidden = false;
    document.body.classList.add("locked");
    pushLayer("sheet", hideDetail);
  }
  $("#sheet-panel").scrollTop = 0;
  renderDetail();
  $("#sheet-panel").focus({ preventScroll: true });
  loadDetail(animeId);
}

async function loadDetail(animeId) {
  try {
    const data = await api.anime(animeId);
    if (!state.detail || state.detail.animeId !== animeId) return;
    state.detail.data = data;
    if (data.entry && !entryByAnime(animeId)) upsertEntry(data.entry);
  } catch (err) {
    if (!state.detail || state.detail.animeId !== animeId) return;
    state.detail.error = err.message;
  }
  state.detail.loading = false;
  renderDetail();
}

// Depois de uma mudança, recarrega o histórico do anime aberto (rápido: os dados já estão no banco).
const refreshDetailHistory = U.debounce((animeId) => {
  if (state.detail && state.detail.animeId === animeId && !state.detail.loading) loadDetail(animeId);
}, 600);

function hideDetail() {
  $("#sheet").hidden = true;
  if ($("#menu").hidden) document.body.classList.remove("locked");
  state.detail = null;
  $("#sheet-panel").innerHTML = "";
  if (lastFocus && document.contains(lastFocus)) lastFocus.focus({ preventScroll: true });
}

function starsHtml(value) {
  const v = value || 0;
  const star = (i) => {
    const fill = Math.max(0, Math.min(1, v - i)) * 100;
    return `<span class="star"><svg class="bg" viewBox="0 0 24 24" aria-hidden="true"><path d="${U.STAR_PATH}"/></svg>` +
      `<span class="fill" style="width:${fill}%"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${U.STAR_PATH}"/></svg></span></span>`;
  };
  return `<div class="stars" role="slider" tabindex="0" aria-label="Sua nota" aria-valuemin="0" aria-valuemax="5"
    aria-valuenow="${v}" aria-valuetext="${esc(U.formatRatingText(v))}" data-value="${v}">${[0, 1, 2, 3, 4].map(star).join("")}</div>`;
}

function paintStars(el, value) {
  el.querySelectorAll(".star .fill").forEach((fill, i) => {
    fill.style.width = `${Math.max(0, Math.min(1, value - i)) * 100}%`;
  });
  const label = el.parentElement.querySelector(".rating-label");
  if (label) label.textContent = U.formatRatingText(value);
}

function eventText(ev) {
  const d = ev.data || {};
  switch (ev.kind) {
    case "added":
      return d.seed ? `Entrou na lista em ${statusLabel(d.status)}` : `Adicionou em ${statusLabel(d.status)}`;
    case "status":
      return `${statusLabel(d.from)} → ${statusLabel(d.to)}`;
    case "progress":
      if (d.to > d.from) return d.to - d.from === 1 ? `Viu o ep ${d.to}` : `Viu os eps ${d.from + 1} a ${d.to}`;
      return d.to === 0 ? "Zerou o progresso" : `Voltou para o ep ${d.to}`;
    case "rating":
      return d.to ? `Nota ${U.formatStars(d.to)}` : "Tirou a nota";
    case "removed":
      return "Saiu da lista";
    default:
      return ev.kind;
  }
}

function detailMetaHtml(a) {
  const bits = [];
  const season = [U.seasonLabel(a.season), a.seasonYear].filter(Boolean).join(" ");
  if (season) bits.push(season);
  if (a.format) bits.push(U.formatLabel(a.format));
  if (a.episodes) bits.push(a.duration ? `${U.plural(a.episodes, "ep", "eps")} × ${a.duration} min` : U.plural(a.episodes, "ep", "eps"));
  else if (a.duration) bits.push(`${a.duration} min/ep`);
  if (a.status && a.status !== "FINISHED") bits.push(U.airingLabel(a.status));
  return bits.map(esc).join('<span class="sep">·</span>');
}

function renderDetail() {
  const d = state.detail;
  if (!d) return;
  const panel = $("#sheet-panel");
  const scroll = panel.scrollTop;
  const data = d.data;
  const anime = (data && data.anime) || d.seed || { id: d.animeId, title: {}, cover: {} };
  const entry = entryByAnime(d.animeId) || null;
  const name = title(anime);
  const alt = U.secondaryTitle(anime, state.lang);
  const studios = (anime.studios || []).slice(0, 2);
  const genres = (anime.genres || []).slice(0, 5);
  const eps = anime.episodes || entry?.anime?.episodes || null;

  let html = `<div class="grabber" aria-hidden="true"></div>
    <button type="button" class="icon-btn layer-close" data-close aria-label="Fechar">${U.icon("close", 20)}</button>
    <div class="detail-hero">
      ${coverHtml(anime)}
      <div class="detail-head">
        <h2 class="detail-title" id="sheet-title">${esc(name)}</h2>
        ${alt ? `<p class="detail-alt">${esc(alt)}</p>` : ""}
        <p class="detail-meta">${detailMetaHtml(anime)}</p>
        ${studios.length ? `<p class="detail-alt">${esc(studios.join(", "))}</p>` : ""}
        ${genres.length ? `<div class="detail-tags">${genres.map((g) => `<span class="chip">${esc(U.genreLabel(g))}</span>`).join("")}</div>` : ""}
      </div>
    </div>
    <div class="detail-body">`;

  if (data && data.warning) html += `<p class="warning-note">${esc(data.warning)}</p>`;
  if (d.error) html += `<p class="warning-note">${esc(d.error)}</p>`;
  if (anime.nextAiring && anime.nextAiring.airingAt) {
    const when = U.formatWhen(new Date(anime.nextAiring.airingAt * 1000).toISOString());
    html += `<p class="warning-note" style="background:rgba(64,188,244,.1);color:var(--blue)">Ep ${esc(anime.nextAiring.episode)} sai ${esc(when)}</p>`;
  }

  // Status
  if (entry) {
    html += `<div class="block"><h3 class="block-title">Na sua lista</h3><div class="segmented">
      ${U.TABS.map((t) => `<button type="button" data-action="set-status" data-status="${t.key}" aria-pressed="${entry.status === t.key}">
        ${U.icon(U.STATUS[t.key].icon, 16)} ${esc(U.STATUS[t.key].label)}</button>`).join("")}
    </div></div>`;
  } else {
    html += `<div class="block"><h3 class="block-title">Adicionar à lista</h3><div class="segmented add">
      <button type="button" data-action="add" data-status="planning" data-anime="${d.animeId}">${U.icon("clock", 16)} Na fila</button>
      <button type="button" data-action="add" data-status="watching" data-anime="${d.animeId}">${U.icon("play", 16)} Assistindo</button>
      <button type="button" data-action="add" data-status="completed" data-anime="${d.animeId}">${U.icon("check", 16)} Já assisti</button>
    </div></div>`;
  }

  // Progresso e nota
  if (entry) {
    const p = entry.progress || 0;
    const pct = eps ? Math.min(100, (p / eps) * 100) : 0;
    const left = U.remainingMinutes(entry);
    let hint;
    if (eps && p >= eps) hint = "Completo ✓";
    else if (eps) hint = `${U.plural(eps - p, "episódio", "episódios")} para o fim${left ? ` · ${U.formatMinutes(left)}` : ""}`;
    else hint = "Total de episódios ainda não definido";
    html += `<div class="block"><h3 class="block-title">Episódios</h3>
      <div class="stepper">
        <button type="button" class="step-btn" data-action="step" data-delta="-1" aria-label="Um episódio a menos"${p <= 0 ? " disabled" : ""}>${U.icon("minus", 22)}</button>
        <div class="stepper-mid">
          <label class="stepper-count">Ep <input class="stepper-input" type="number" inputmode="numeric" min="0"${eps ? ` max="${eps}"` : ""}
            value="${p}" aria-label="Episódio atual" data-action="set-progress">${eps ? `<small>/ ${eps}</small>` : ""}</label>
          <div class="progress${eps && p >= eps ? " done" : ""}"><span style="width:${pct.toFixed(1)}%"></span></div>
          <div class="stepper-hint">${esc(hint)}</div>
        </div>
        <button type="button" class="step-btn plus" data-action="step" data-delta="1" aria-label="Vi mais um episódio"${eps && p >= eps ? " disabled" : ""}>${U.icon("plus", 22)}</button>
      </div></div>
      <div class="block"><h3 class="block-title">Sua nota</h3>
        <div class="rating-row">${starsHtml(entry.rating)}
          <span class="rating-label">${esc(U.formatRatingText(entry.rating))}</span>
          ${entry.rating ? '<button type="button" class="link-btn" data-action="clear-rating">limpar</button>' : ""}
        </div></div>`;
  }

  // Sinopse
  html += '<div class="block"><h3 class="block-title">Sinopse</h3>';
  if (data && data.anime && data.anime.description) {
    const long = data.anime.description.length > 320;
    html += `<p class="synopsis${long && !d.synopsisOpen ? " clamped" : ""}">${esc(data.anime.description)}</p>`;
    if (long) html += `<button type="button" class="link-btn" data-action="toggle-synopsis">${d.synopsisOpen ? "Mostrar menos" : "Ler tudo"}</button>`;
    html += '<p class="lang-note">Texto do AniList (em inglês).</p>';
  } else if (d.loading) {
    html += '<p class="loading-line"><span class="spinner"></span> Carregando do AniList…</p>';
  } else {
    html += '<p class="lang-note">Sem sinopse por enquanto.</p>';
  }
  html += "</div>";

  // Temporadas relacionadas
  const rels = data && data.anime && data.anime.relations;
  if (rels && rels.length) {
    html += `<div class="block"><h3 class="block-title">Temporadas e relacionados</h3><div class="relations">
      ${rels.map((rel) => {
        const ra = relationToAnime(rel);
        const relEntry = entryByAnime(rel.id) || rel.entry;
        const sub = [ra.seasonYear, U.formatLabel(ra.format), ra.episodes ? U.plural(ra.episodes, "ep", "eps") : ""].filter(Boolean).join(" · ");
        const action = relEntry
          ? `<span class="chip status-${relEntry.status}">${esc(statusLabel(relEntry.status))}</span>`
          : `<button type="button" class="btn small" data-action="add" data-status="planning" data-anime="${rel.id}">${U.icon("plus", 15)} Fila</button>`;
        return `<div class="relation">
          <button type="button" class="relation-open" data-action="open-relation" data-anime="${rel.id}">
            ${coverHtml(ra)}
            <span class="relation-text">
              <p class="relation-kind">${esc(U.RELATIONS[rel.relation] || rel.relation)}</p>
              <p class="relation-title">${esc(title(ra))}</p>
              ${sub ? `<p class="relation-sub">${esc(sub)}</p>` : ""}
            </span>
          </button>${action}</div>`;
      }).join("")}
    </div></div>`;
  }

  // Histórico
  const events = (data && data.events) || [];
  if (events.length) {
    html += `<div class="block"><h3 class="block-title">Histórico</h3><ul class="history">
      ${events.slice(0, 15).map((ev) => `<li><span class="when">${esc(U.formatWhen(ev.createdAt))}</span><span>${esc(eventText(ev))}</span></li>`).join("")}
    </ul></div>`;
  }

  // Rodapé
  html += '<div class="detail-footer">';
  html += anime.siteUrl
    ? `<a class="btn ghost small" href="${esc(anime.siteUrl)}" target="_blank" rel="noopener noreferrer">${U.icon("external", 16)} Ver no AniList</a>`
    : "<span></span>";
  if (entry) html += `<button type="button" class="btn danger small" data-action="remove">${U.icon("trash", 16)} Remover da lista</button>`;
  html += "</div></div>";

  panel.innerHTML = html;
  panel.scrollTop = scroll;
}

// Estrelas: tocar, arrastar (meia estrela) e teclado.
const starDrag = { el: null, value: 0, moved: false, startX: 0 };

function starValue(el, clientX) {
  const rect = el.getBoundingClientRect();
  const v = Math.ceil(((clientX - rect.left) / rect.width) * 10) / 2;
  return Math.max(0.5, Math.min(5, v));
}

function commitRating(value) {
  const entry = state.detail && entryByAnime(state.detail.animeId);
  if (!entry) return;
  const rating = value || null;
  if (rating === (entry.rating || null)) {
    renderDetail();
    return;
  }
  changeEntry(entry.id, { rating }, { silent: true, optimistic: { rating } }).then((res) => {
    if (res) toast(rating ? `Nota salva: ${U.formatStars(rating)}` : "Nota removida");
  });
}

function setupStars(panel) {
  panel.addEventListener("pointerdown", (event) => {
    const el = event.target.closest(".stars");
    if (!el || event.button > 0) return;
    starDrag.el = el;
    starDrag.moved = false;
    starDrag.startX = event.clientX;
    starDrag.value = starValue(el, event.clientX);
    el.setPointerCapture(event.pointerId);
    el.classList.add("preview");
    paintStars(el, starDrag.value);
  });
  panel.addEventListener("pointermove", (event) => {
    if (!starDrag.el) return;
    if (Math.abs(event.clientX - starDrag.startX) > 4) starDrag.moved = true;
    starDrag.value = starValue(starDrag.el, event.clientX);
    paintStars(starDrag.el, starDrag.value);
  });
  const finish = (event, cancel) => {
    const el = starDrag.el;
    if (!el) return;
    starDrag.el = null;
    el.classList.remove("preview");
    const current = Number(el.dataset.value) || 0;
    if (cancel) {
      paintStars(el, current);
      return;
    }
    let value = starDrag.value;
    if (!starDrag.moved && value === current) value = 0; // tocar na mesma nota tira a nota
    commitRating(value);
  };
  panel.addEventListener("pointerup", (e) => finish(e, false));
  panel.addEventListener("pointercancel", (e) => finish(e, true));
  panel.addEventListener("keydown", (event) => {
    const el = event.target.closest && event.target.closest(".stars");
    if (!el) return;
    const current = Number(el.dataset.value) || 0;
    let next = null;
    if (event.key === "ArrowRight" || event.key === "ArrowUp") next = Math.min(5, current + 0.5);
    else if (event.key === "ArrowLeft" || event.key === "ArrowDown") next = Math.max(0, current - 0.5);
    else if (event.key === "Home" || event.key === "Delete" || event.key === "Backspace") next = 0;
    else if (event.key === "End") next = 5;
    else if (/^[0-5]$/.test(event.key)) next = Number(event.key);
    if (next === null) return;
    event.preventDefault();
    commitRating(next);
    requestAnimationFrame(() => {
      const again = $("#sheet-panel .stars");
      if (again) again.focus();
    });
  });
}

// ---------------------------------------------------------------- menu

function openMenu(view = "main") {
  const menu = $("#menu");
  state.menuView = view;
  if (menu.hidden) {
    lastFocus = document.activeElement;
    menu.hidden = false;
    document.body.classList.add("locked");
    pushLayer("menu", hideMenu);
  }
  renderMenu();
  $("#menu-panel").focus({ preventScroll: true });
  if (!state.serverInfo) {
    api.serverInfo().then((info) => {
      state.serverInfo = info;
      if (!$("#menu").hidden) renderMenu();
    }).catch(() => {});
  }
}

function hideMenu() {
  $("#menu").hidden = true;
  if ($("#sheet").hidden) document.body.classList.remove("locked");
  $("#menu-panel").innerHTML = "";
  if (lastFocus && document.contains(lastFocus)) lastFocus.focus({ preventScroll: true });
}

function phoneUrl() {
  const info = state.serverInfo;
  const host = location.hostname;
  const isLocal = host === "localhost" || host === "127.0.0.1" || host === "[::1]";
  if (!isLocal) return { url: location.origin, others: [] };
  const lan = (info && info.lanUrls) || [];
  return { url: lan[0] || null, others: lan.slice(1, 3) };
}

function renderMenu() {
  const panel = $("#menu-panel");
  const info = state.serverInfo;
  if (state.menuView === "phone") {
    const { url, others } = phoneUrl();
    let body;
    if (!info && !url) {
      body = '<p class="loading-line" style="justify-content:center"><span class="spinner"></span> Descobrindo o endereço…</p>';
    } else if (!url) {
      body = '<p class="notice">Não achei o IP deste PC na rede. Confira se ele está no Wi-Fi ou no cabo e abra este menu de novo.</p>';
    } else {
      let svg = "";
      try {
        svg = qrSvg(url);
      } catch {
        svg = "";
      }
      body = `<div class="qr-box">${svg}</div>
        <p><span class="qr-url" id="qr-url">${esc(url)}</span></p>
        <button type="button" class="btn small" data-action="copy-url" data-url="${esc(url)}">${U.icon("copy", 15)} Copiar endereço</button>
        <ol class="qr-steps">
          <li>Deixe o celular no <strong>mesmo Wi-Fi</strong> deste PC.</li>
          <li>Aponte a câmera para o código e toque no link.</li>
          <li>Não abriu? No PC, libere o Python no Firewall do Windows em <strong>Redes privadas</strong>.</li>
          <li>Dica: no navegador do celular, use “Adicionar à tela inicial”.</li>
        </ol>
        ${others.length ? `<p class="qr-other">Outros endereços: ${others.map(esc).join(" · ")}</p>` : ""}`;
    }
    panel.innerHTML = `<div class="grabber" aria-hidden="true"></div>
      <button type="button" class="icon-btn layer-close" data-close aria-label="Fechar">${U.icon("close", 20)}</button>
      <h2 class="menu-title">Abrir no celular</h2>
      <div class="qr-wrap">${body}
        <button type="button" class="btn ghost block" data-action="menu-back">${U.icon("back", 16)} Voltar</button>
      </div>`;
    return;
  }
  const notFound = (state.sync && state.sync.notFound) || [];
  const syncing = state.sync && state.sync.running;
  panel.innerHTML = `<div class="grabber" aria-hidden="true"></div>
    <button type="button" class="icon-btn layer-close" data-close aria-label="Fechar">${U.icon("close", 20)}</button>
    <h2 class="menu-title">Opções</h2>
    <ul class="menu-list">
      <li><button type="button" class="menu-item" data-action="phone">${U.icon("phone")}
        <span>Abrir no celular<span class="menu-sub">QR Code para a rede de casa</span></span></button></li>
      <li><button type="button" class="menu-item" data-action="toggle-lang" aria-label="Trocar idioma dos títulos">${U.icon("text")}
        <span>Títulos</span>
        <span class="toggle" aria-hidden="true"><span class="${state.lang === "english" ? "on" : ""}">Inglês</span><span class="${state.lang === "romaji" ? "on" : ""}">Romaji</span></span>
      </button></li>
      <li><button type="button" class="menu-item" data-action="sync"${syncing ? " disabled" : ""}>${U.icon("refresh")}
        <span>Atualizar dados do AniList<span class="menu-sub">${syncing ? "Atualizando agora…" : "Capas, episódios novos e sinopses"}</span></span></button></li>
      <li class="menu-sep" role="separator"></li>
      <li><a class="menu-item" href="/api/export" download>${U.icon("download")}
        <span>Exportar backup<span class="menu-sub">Baixa um arquivo .json com a sua lista</span></span></a></li>
      <li><button type="button" class="menu-item" data-action="import">${U.icon("upload")}
        <span>Importar backup<span class="menu-sub">Junta com a lista atual, sem apagar nada</span></span></button></li>
    </ul>
    ${notFound.length ? `<p class="menu-foot">Não encontrei no AniList: ${notFound.map(esc).join(", ")}.</p>` : ""}
    <p class="menu-foot">Maratona${info ? ` v${esc(info.version)}` : ""} · dados de anime do AniList</p>`;
}

async function startSync() {
  try {
    await api.sync();
    state.bannerDismissed = false;
    toast("Atualizando com o AniList…");
    setTimeout(loadLibrary, 600);
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

async function importFile(file) {
  if (!file) return;
  let payload;
  try {
    payload = JSON.parse(await file.text());
  } catch {
    toast("Esse arquivo não é um backup do Maratona.", { kind: "error" });
    return;
  }
  try {
    const res = await api.importBackup(payload);
    const c = res.imported || {};
    toast(`Backup importado: ${c.added || 0} novos, ${c.updated || 0} atualizados.`, { kind: "win" });
    loadLibrary();
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    toast("Endereço copiado ✓");
    return;
  } catch {
    /* sem área de transferência (http na rede): seleciona o texto */
  }
  const el = $("#qr-url");
  if (el) {
    const range = document.createRange();
    range.selectNodeContents(el);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
    toast("Endereço selecionado. Copie com Ctrl+C.");
  }
}

// ---------------------------------------------------------------- cliques (delegação)

document.addEventListener("click", (event) => {
  const closer = event.target.closest("[data-close]");
  if (closer) {
    if (closer.closest("#sheet")) closeLayer("sheet");
    else if (closer.closest("#menu")) closeLayer("menu");
    return;
  }
  const el = event.target.closest("[data-action]");
  if (!el || el.matches("input")) return;
  const action = el.dataset.action;
  const animeId = el.dataset.anime ? Number(el.dataset.anime) : null;
  const detailEntry = state.detail ? entryByAnime(state.detail.animeId) : null;

  switch (action) {
    case "tab":
      setTab(el.dataset.tab);
      break;
    case "open":
      openDetail(animeId);
      break;
    case "open-relation": {
      const rel = (state.detail?.data?.anime?.relations || []).find((r) => r.id === animeId);
      openDetail(animeId, rel ? relationToAnime(rel) : null);
      break;
    }
    case "plus-one":
      plusOne(Number(el.dataset.id));
      break;
    case "add":
      el.disabled = true;
      addToList(animeId, el.dataset.status, { seed: searchSeed(animeId) || state.detail?.seed }).finally(() => {
        el.disabled = false;
      });
      break;
    case "set-status":
      if (detailEntry && detailEntry.status !== el.dataset.status) {
        const before = { ...detailEntry };
        changeEntry(detailEntry.id, { status: el.dataset.status }, { silent: true }).then((res) => {
          if (res && !celebrate(res.entry, res.flags || {}, before)) {
            toast(`Movido para ${U.STATUS[res.entry.status].short}`, { action: undoTo(before) });
          }
        });
      }
      break;
    case "step":
      if (detailEntry) {
        const delta = Number(el.dataset.delta);
        if (delta > 0) plusOne(detailEntry.id);
        else changeEntry(detailEntry.id, { progressDelta: delta }, { optimistic: { progress: Math.max(0, detailEntry.progress + delta) } });
      }
      break;
    case "clear-rating":
      commitRating(0);
      break;
    case "toggle-synopsis":
      state.detail.synopsisOpen = !state.detail.synopsisOpen;
      renderDetail();
      break;
    case "remove":
      if (detailEntry) {
        closeLayer("sheet");
        removeEntry(detailEntry.id);
      }
      break;
    case "focus-search":
      searchInput.focus();
      break;
    case "reload":
      loadLibrary();
      break;
    case "dismiss-banner":
      state.bannerDismissed = true;
      renderBanner();
      break;
    case "sync":
      if (!$("#menu").hidden) closeLayer("menu");
      startSync();
      break;
    case "phone":
      state.menuView = "phone";
      renderMenu();
      break;
    case "menu-back":
      state.menuView = "main";
      renderMenu();
      break;
    case "toggle-lang":
      state.lang = state.lang === "english" ? "romaji" : "english";
      prefs.set("lang", state.lang);
      renderMenu();
      refreshViews();
      break;
    case "import":
      $("#import-file").click();
      break;
    case "copy-url":
      copyText(el.dataset.url);
      break;
    default:
      break;
  }
});

// ---------------------------------------------------------------- ligar tudo

function init() {
  $("#search-icon").innerHTML = U.icon("search", 18);
  $("#search-clear").innerHTML = U.icon("close", 16);
  $("#menu-btn").innerHTML = U.icon("more", 22);

  searchInput.addEventListener("input", onSearchInput);
  $("#search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const q = searchInput.value.trim();
    if (q.length >= 2) {
      runSearch.cancel();
      state.search.query = q;
      state.search.loading = true;
      runSearch(q);
    }
    searchInput.blur();
  });
  $("#search-clear").addEventListener("click", () => {
    if (!$("#search-view").hidden) closeLayer("search");
    else hideSearchView();
    searchInput.focus();
  });

  $("#menu-btn").addEventListener("click", () => openMenu());
  $(".logo").addEventListener("click", (e) => {
    e.preventDefault();
    setTab("watching");
  });
  $("#sort-select").addEventListener("change", (e) => {
    state.sort[state.tab] = e.target.value;
    prefs.set("sort", state.sort);
    renderList();
  });
  $("#import-file").addEventListener("change", (e) => {
    importFile(e.target.files[0]);
    e.target.value = "";
  });

  const panel = $("#sheet-panel");
  setupStars(panel);
  panel.addEventListener("change", (event) => {
    if (!event.target.matches(".stepper-input")) return;
    const entry = state.detail && entryByAnime(state.detail.animeId);
    if (!entry) return;
    const value = Math.max(0, parseInt(event.target.value, 10) || 0);
    if (value === entry.progress) return;
    const before = { ...entry };
    changeEntry(entry.id, { progress: value }, { silent: true }).then((res) => {
      if (res && !celebrate(res.entry, res.flags || {}, before)) toast(`✓ Agora no ep ${res.entry.progress}`, { action: undoTo(before) });
    });
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.matches(".stepper-input")) event.target.blur();
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      const top = layers[layers.length - 1];
      if (top) {
        event.preventDefault();
        closeLayer(top.name);
      }
    } else if (event.key === "/" && document.activeElement === document.body) {
      event.preventDefault();
      searchInput.focus();
    }
  });

  window.addEventListener("hashchange", () => {
    const tab = tabFromHash();
    if (tab && tab !== state.tab) setTab(tab);
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.loaded) loadLibrary();
  });

  if (!tabFromHash()) history.replaceState(history.state, "", `#${U.TABS[0].hash}`);
  renderList();
  loadLibrary();
}

init();
