// Maratoma: tela principal (lista, detalhe, busca, menu).
import { api, ApiError } from "./api.js";
import { qrSvg } from "./qr.js";
import * as U from "./util.js";

const $ = (sel, root = document) => root.querySelector(sel);
const esc = U.escapeHtml;

// ---------------------------------------------------------------- preferências (só neste aparelho)

const prefs = {
  get(key, fallback) {
    try {
      // "maratona:" = nome antigo do app; vale até a preferência ser salva de novo.
      let raw = localStorage.getItem(`maratoma:${key}`);
      if (raw === null) raw = localStorage.getItem(`maratona:${key}`);
      return raw === null ? fallback : JSON.parse(raw);
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      localStorage.setItem(`maratoma:${key}`, JSON.stringify(value));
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
  dropped: [
    ["recent", "Recentes"],
    ["title", "A–Z"],
  ],
  diary: [["recent", "Recentes"]],
};

const EP_PAGE = 100; // episódios mostrados por vez em séries longas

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
  // Animes ou séries: vale para Na fila, Assistidos e a busca. Assistindo e Diário mostram os dois.
  media: prefs.get("media", "anime") === "tv" ? "tv" : "anime",
  sort: prefs.get("sort", {}),
  busy: new Set(),
  bannerDismissed: false,
  search: { query: "", results: null, loading: false, error: null, hint: "" },
  detail: null, // { animeId, seed, data, loading, synopsisOpen, episodes, franchise, view, ... }
  diary: { items: [], loaded: false, loading: false, error: null, hasMore: false, nextOffset: 0, stale: true },
  // Estatísticas: o recorte escolhido fica salvo neste aparelho.
  insights: {
    media: ["all", "anime", "tv"].includes(prefs.get("statsMedia", "all")) ? prefs.get("statsMedia", "all") : "all",
    period: String(prefs.get("statsPeriod", "all")),
    data: null, loading: false, error: null, stale: true, req: 0,
  },
  editor: null, // { kind: "watch" | "gap", ... }
  menuView: "main",
  serverInfo: null,
  tmdb: null, // { configured, source, hint }
  tmdbSaving: false,
  // Jellyfin (beta): avaliações pendentes de quando você termina de assistir.
  jellyfin: { items: [], snoozed: new Set(), loading: false },
};

const MEDIA_TABS = new Set(["planning", "completed"]);
const mediaOf = (anime) => (U.isTv(anime) ? "tv" : "anime");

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
  // Em Assistidos vale a data em que terminou; sem data (ex.: "Já vi") vai para o fim.
  const recentOf = (e) => (tab === "completed" ? e.completedAt : e.updatedAt) || "";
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
  history.pushState({ maratomaLayer: layers.length }, "");
}

function closeLayer(name) {
  const top = layers[layers.length - 1];
  if (top && top.name === name) history.back();
}

// Fecha a camada do topo e só depois roda `fn` (o "voltar" do navegador é assíncrono).
function closeLayerThen(name, fn) {
  const top = layers[layers.length - 1];
  if (!top || top.name !== name) {
    fn();
    return;
  }
  window.addEventListener("popstate", () => setTimeout(fn, 0), { once: true });
  history.back();
}

function hasLayer(name) {
  return layers.some((l) => l.name === name);
}

window.addEventListener("popstate", () => {
  const top = layers.pop();
  if (top) top.close();
});

if (history.state && history.state.maratomaLayer) history.replaceState(null, "");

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
  const counts = { watching: 0, planning: 0, completed: 0, dropped: 0 };
  for (const e of state.entries) if (e.status in counts) counts[e.status] += 1;
  $("#tabs").innerHTML = U.TABS.map((t) => {
    const selected = t.key === state.tab;
    let count = state.loaded ? counts[t.key] : "·";
    if (t.key === "diary") count = state.diary.loaded ? `${state.diary.items.length}${state.diary.hasMore ? "+" : ""}` : "";
    if (t.key === "stats") count = "";
    return `<button type="button" class="tab" role="tab" data-action="tab" data-tab="${t.key}"
      aria-selected="${selected}" style="--tab-color:${t.color}">
      ${t.key === "diary" ? U.icon("calendar", 15) : t.key === "stats" ? U.icon("chart", 15) : ""}${esc(t.label)}${count !== "" ? ` <span class="count">${count}</span>` : ""}</button>`;
  }).join("");
  // No celular as abas rolam para o lado: a escolhida fica sempre à vista.
  requestAnimationFrame(() => {
    const bar = $("#tabs");
    const sel = bar.querySelector(".tab[aria-selected='true']");
    if (!sel || bar.scrollWidth <= bar.clientWidth) return;
    const b = bar.getBoundingClientRect();
    const s = sel.getBoundingClientRect();
    if (s.right > b.right) bar.scrollLeft += s.right - b.right + 8;
    else if (s.left < b.left) bar.scrollLeft -= b.left - s.left + 8;
  });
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
  } else if (state.tab === "dropped") {
    html = `<strong>${n}</strong> ${n === 1 ? "abandonado" : "abandonados"}`;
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

function mediaSwitchHtml(counts = null) {
  return Object.entries(U.MEDIA).map(([key, m]) =>
    `<button type="button" data-action="media" data-media="${key}" aria-pressed="${state.media === key}">${esc(m.label)}${
      counts ? ` <span class="count">${counts[key] || 0}</span>` : ""}</button>`).join("");
}

function renderMediaSwitch() {
  const el = $("#media-switch");
  const show = MEDIA_TABS.has(state.tab) && state.loaded;
  el.hidden = !show;
  if (!show) return;
  const counts = { anime: 0, tv: 0 };
  for (const e of state.entries) if (e.status === state.tab) counts[mediaOf(e.anime)] += 1;
  el.innerHTML = mediaSwitchHtml(counts);
}

function setMedia(media) {
  if (!U.MEDIA[media] || media === state.media) return;
  state.media = media;
  prefs.set("media", media);
  if (!$("#search-view").hidden) {
    renderSearchMedia();
    if (state.search.query.length >= 2) {
      state.search.results = null;
      state.search.loading = true;
      state.search.error = null;
      renderResults();
      runSearch.cancel();
      runSearch(state.search.query);
    }
  } else {
    renderList();
  }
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
  // Séries mostram sempre a temporada (T1 também); animes, a partir da T2.
  const showBadge = U.isTv(a) ? a.seasonNumber >= 1 : a.seasonNumber >= 2;
  const badge = showBadge ? `<span class="badge" aria-hidden="true">T${a.seasonNumber}</span>` : "";
  return `<article class="card" data-entry="${entry.id}">
    <button type="button" class="card-open" data-action="open" data-anime="${a.id}" aria-label="Abrir ${esc(name)}">${coverHtml(a, { badge })}</button>
    <h3 class="card-title" title="${esc(name)}">${esc(name)}</h3>
    ${meta}
  </article>`;
}

const EMPTY = {
  watching: {
    title: "Nada em andamento",
    text: "Escolha algo da fila e aperte +1 quando ver o primeiro episódio.",
    button: '<button type="button" class="btn primary" data-action="tab" data-tab="planning">Ver a fila</button>',
  },
  planning: {
    title: "Fila vazia",
    text: "Busque um anime lá em cima para guardar para depois.",
    button: '<button type="button" class="btn primary" data-action="focus-search">Buscar anime</button>',
  },
  "planning-tv": {
    title: "Nenhuma série na fila",
    text: "Busque uma série lá em cima para guardar para depois.",
    button: '<button type="button" class="btn primary" data-action="focus-search">Buscar série</button>',
  },
  "completed-tv": {
    title: "Nenhuma série assistida ainda",
    text: "Quando você terminar uma temporada, ela aparece aqui.",
    button: '<button type="button" class="btn" data-action="tab" data-tab="watching">Ver Assistindo</button>',
  },
  dropped: {
    title: "Nada abandonado",
    text: "Desistiu de algo? Abra o anime ou a série e toque em Abandonar. Ele sai de Assistindo e fica guardado aqui.",
    button: '<button type="button" class="btn" data-action="tab" data-tab="watching">Ver Assistindo</button>',
  },
  completed: {
    title: "Nenhum assistido ainda",
    text: "Quando você chegar no último episódio, o anime aparece aqui.",
    button: '<button type="button" class="btn" data-action="tab" data-tab="watching">Ver Assistindo</button>',
  },
};

function renderList() {
  renderTabs();
  renderMediaSwitch();
  const isDiary = state.tab === "diary";
  const isInsights = state.tab === "stats";
  $(".sort").hidden = isDiary || isInsights;
  $("#grid").hidden = isDiary || isInsights;
  $("#diary").hidden = !isDiary;
  $("#insights").hidden = !isInsights;
  if (isDiary) {
    renderDiary();
    return;
  }
  if (isInsights) {
    renderInsights();
    return;
  }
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
  const byMedia = MEDIA_TABS.has(state.tab);
  const list = sortEntries(
    state.entries.filter((e) => e.status === state.tab && (!byMedia || mediaOf(e.anime) === state.media)),
    state.tab,
    currentSort(),
  );
  renderStats(list);
  if (!list.length) {
    const e = (byMedia && state.media === "tv" && EMPTY[`${state.tab}-tv`]) || EMPTY[state.tab];
    grid.innerHTML = `<div class="empty"><h2>${e.title}</h2><p>${e.text}</p>${e.button}</div>`;
    return;
  }
  grid.innerHTML = list.map(cardHtml).join("");
}

// ---------------------------------------------------------------- Diário (episódios com data)

function diaryRowHtml(item) {
  const a = item.anime || {};
  const name = title(a);
  const code = U.episodeCode(a.seasonNumber, item.episode);
  const epTitle = item.episodeTitle ? ` · ${item.episodeTitle}` : "";
  const badge = `<span class="ep-badge" aria-hidden="true">E${item.episode}</span>`;
  return `<li class="diary-row">
    <button type="button" class="diary-open" data-action="edit-watch" data-watch="${item.id}"
      aria-label="${esc(`${name}, ${code}${epTitle}, ${U.formatDay(item.watchedOn, { year: true })}. Editar`)}">
      <span class="diary-cover">${coverHtml(a, { badge })}</span>
      <span class="diary-text">
        <span class="diary-title">${esc(name)}</span>
        <span class="diary-ep">${esc(code + epTitle)}</span>
        ${item.rating || item.reaction ? `<span class="diary-meta">${item.rating ? `<span class="diary-stars">${U.formatStars(item.rating)}</span>` : ""}${item.reaction ? `<span class="diary-reaction r-${esc(item.reaction)}">${esc(U.reactionText(item.reaction))}</span>` : ""}</span>` : ""}
      </span>
      <span class="diary-date">${esc(U.formatDay(item.watchedOn))}</span>
    </button>
  </li>`;
}

function renderDiary() {
  const box = $("#diary");
  const dy = state.diary;
  const stats = $("#stats");
  if (dy.stale && !dy.loading) loadDiary();

  if (!dy.loaded) {
    stats.textContent = "";
    box.innerHTML = dy.error
      ? `<div class="empty"><h2>Não consegui abrir o Diário</h2><p>${esc(dy.error)}</p>
          <button type="button" class="btn primary" data-action="diary-reload">Tentar de novo</button></div>`
      : '<p class="loading-line" style="justify-content:center;padding:30px 0"><span class="spinner"></span> Abrindo o Diário…</p>';
    return;
  }

  // Estatística do mês: episódios e horas.
  const month = U.todayStr().slice(0, 7);
  const thisMonth = dy.items.filter((i) => (i.watchedOn || "").startsWith(month));
  const minutes = thisMonth.reduce((s, i) => s + (i.anime?.duration || 0), 0);
  const sep = '<span class="sep">·</span>';
  stats.innerHTML = `<strong>${thisMonth.length}</strong> ${thisMonth.length === 1 ? "episódio" : "episódios"} este mês` +
    (minutes ? `${sep}<strong>${U.formatMinutes(minutes)}</strong>` : "");

  if (!dy.items.length) {
    box.innerHTML = `<div class="empty"><h2>Seu Diário está vazio</h2>
      <p>Cada episódio que você marcar aparece aqui, com a data. Aperte +1 num anime ou série que está assistindo.</p>
      <button type="button" class="btn primary" data-action="tab" data-tab="watching">Ver Assistindo</button></div>`;
    return;
  }

  const groups = [];
  for (const item of dy.items) {
    const key = (item.watchedOn || "").slice(0, 7);
    let g = groups[groups.length - 1];
    if (!g || g.key !== key) {
      g = { key, label: U.monthLabel(item.watchedOn), items: [] };
      groups.push(g);
    }
    g.items.push(item);
  }
  box.innerHTML = groups.map((g) => `<section class="diary-month">
      <h2 class="diary-month-title">${U.icon("calendar", 16)}<span>${esc(g.label)}</span>
        <span class="count">${g.items.length}${dy.hasMore && g === groups[groups.length - 1] ? "+" : ""}</span></h2>
      <ul class="diary-list">${g.items.map(diaryRowHtml).join("")}</ul>
    </section>`).join("") +
    (dy.hasMore
      ? `<div class="diary-more"><button type="button" class="btn ghost" data-action="diary-more"${dy.loading ? " disabled" : ""}>Ver mais antigos</button></div>`
      : "");
}

async function loadDiary({ more = false } = {}) {
  const dy = state.diary;
  if (dy.loading) return;
  dy.loading = true;
  dy.stale = false;
  try {
    const data = await api.diary(more ? dy.nextOffset : 0);
    dy.items = more ? dy.items.concat(data.items || []) : data.items || [];
    dy.hasMore = !!data.hasMore;
    dy.nextOffset = data.nextOffset || dy.items.length;
    dy.loaded = true;
    dy.error = null;
  } catch (err) {
    dy.error = err.message;
    if (dy.loaded) toast(err.message, { kind: "error" });
  }
  dy.loading = false;
  if (state.tab === "diary") renderList();
  else renderTabs();
}

function invalidateDiary() {
  state.diary.stale = true;
  if (state.tab === "diary" && !$("#list-view").hidden) loadDiary();
  invalidateInsights();
}

function diaryItem(watchId) {
  return state.diary.items.find((i) => i.id === watchId) || null;
}

// ---------------------------------------------------------------- Estatísticas (só episódios com data)

const INSIGHT_MEDIA = [["all", "Tudo"], ["anime", "Animes"], ["tv", "Séries"]];
const CAL_COLORS = ["var(--cal-0)", "var(--cal-1)", "var(--cal-2)", "var(--cal-3)", "var(--cal-4)"];
const hoursText = (h) => `${U.decimal(h || 0)} h`;
const daysText = (n) => U.plural(n, "dia", "dias");

function insightPeriods(data) {
  const years = (data && data.years) || [];
  return [["month", "Este mês"], ...years.map((y) => [y, y]), ["all", "Desde sempre"]];
}

async function loadInsights() {
  const ins = state.insights;
  const req = ++ins.req;
  ins.loading = true;
  ins.stale = false;
  try {
    const data = await api.stats(ins.media, ins.period);
    if (req !== ins.req) return; // já pediram outro recorte
    ins.data = data;
    ins.error = null;
    // Ano salvo que não existe mais (ex.: apagou os episódios daquele ano): volta para "Desde sempre".
    if (/^\d{4}$/.test(ins.period) && !(data.years || []).includes(ins.period)) {
      setInsightCut({ period: "all" });
      return;
    }
  } catch (err) {
    if (req !== ins.req) return;
    ins.error = err.message;
    if (ins.data) toast(err.message, { kind: "error" });
  }
  ins.loading = false;
  if (state.tab === "stats") renderList();
}

function invalidateInsights() {
  state.insights.stale = true;
  if (state.tab === "stats" && !$("#list-view").hidden) loadInsights();
}

function setInsightCut({ media, period }) {
  const ins = state.insights;
  if (media) {
    ins.media = media;
    prefs.set("statsMedia", media);
  }
  if (period) {
    ins.period = period;
    prefs.set("statsPeriod", period);
  }
  loadInsights();
  renderList();
}

function insightCoverAnime(item) {
  return { title: { english: item.title }, cover: item.cover || {}, mediaType: item.kind === "tv" ? "tv" : "anime" };
}

// Calendário estilo GitHub: colunas = semanas (domingo em cima). Mostra as semanas que cabem na tela.
function calendarHtml(cal) {
  const box = $("#insights");
  const width = Math.max(200, (box && box.clientWidth) || 360) - 34;
  const CELL = 12;
  const GAP = 3;
  const fit = Math.max(8, Math.floor((width + GAP) / (CELL + GAP)));
  const end = new Date(`${cal.end}T12:00:00`);
  const first = new Date(`${cal.start}T12:00:00`);
  first.setDate(first.getDate() - first.getDay()); // volta até o domingo
  const totalWeeks = Math.ceil((end - first) / (7 * 86400000) + 1 / 7);
  const weeks = Math.min(fit, totalWeeks);
  const start = new Date(end);
  start.setDate(start.getDate() - end.getDay() - (weeks - 1) * 7);
  const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const level = (m) => (!m ? 0 : m < 30 ? 1 : m < 60 ? 2 : m < 120 ? 3 : 4);
  const monthShort = new Intl.DateTimeFormat("pt-BR", { month: "short" });
  let cols = "";
  let labels = "";
  const d = new Date(start);
  for (let w = 0; w < weeks; w += 1) {
    let cells = "";
    let label = "";
    for (let i = 0; i < 7; i += 1) {
      const key = iso(d);
      if (d.getDate() === 1) label = monthShort.format(d).replace(".", "");
      if (d > end) {
        cells += '<span class="cal-day future"></span>';
      } else {
        const m = cal.days[key] || 0;
        const tip = `${U.formatDay(key, { year: true })}: ${m ? U.formatMinutes(m).replace("~", "") : "nada"}`;
        cells += `<span class="cal-day" style="background:${CAL_COLORS[level(m)]}" title="${esc(tip)}"></span>`;
      }
      d.setDate(d.getDate() + 1);
    }
    if (w === 0 && !label) label = monthShort.format(start).replace(".", "");
    labels += `<span class="cal-month">${esc(label)}</span>`;
    cols += `<span class="cal-week">${cells}</span>`;
  }
  const months = Math.round(weeks / 4.35);
  const span = weeks >= 52 ? "último ano" : `últimos ${months} meses`;
  return { span, html: `<div class="cal" role="img" aria-label="Calendário dos dias em que você assistiu algo, ${span}">
      <div class="cal-months" aria-hidden="true">${labels}</div><div class="cal-grid">${cols}</div></div>` };
}

function insightRowHtml(item, rank) {
  const kind = item.kind === "tv" ? "Série" : "Anime";
  return `<li><button type="button" class="ins-row" data-action="open" data-anime="${item.animeId}">
      <span class="ins-rank">${rank}</span>
      <span class="ins-cover">${coverHtml(insightCoverAnime(item))}</span>
      <span class="ins-row-text"><span class="ins-row-title">${esc(item.title)}</span>
        <span class="ins-row-meta">${kind} · ${U.plural(item.rated, "episódio avaliado", "episódios avaliados")}</span></span>
      <span class="ins-avg">${U.decimal(Number(item.average).toFixed(1))}★</span>
    </button></li>`;
}

function renderInsights() {
  const box = $("#insights");
  const ins = state.insights;
  const stats = $("#stats");
  stats.innerHTML = "Conta só os episódios com data (os do Diário).";
  if (ins.stale && !ins.loading) loadInsights();

  const pill = (on) => `aria-pressed="${on}"`;
  const media = INSIGHT_MEDIA.map(([k, label]) =>
    `<button type="button" data-action="ins-media" data-media="${k}" ${pill(ins.media === k)}>${label}</button>`).join("");
  const periods = insightPeriods(ins.data).map(([k, label]) =>
    `<button type="button" data-action="ins-period" data-period="${k}" ${pill(ins.period === k)}>${esc(label)}</button>`).join("");
  const controls = `<div class="ins-controls">
      <div class="ins-media" role="group" aria-label="Animes ou séries">${media}</div>
      <div class="ins-periods" role="group" aria-label="Período">${periods}</div>
    </div>`;

  const data = ins.data;
  if (!data) {
    box.innerHTML = controls + (ins.error
      ? `<div class="empty"><h2>Não consegui abrir as Estatísticas</h2><p>${esc(ins.error)}</p>
          <button type="button" class="btn primary" data-action="ins-reload">Tentar de novo</button></div>`
      : '<p class="loading-line" style="justify-content:center;padding:30px 0"><span class="spinner"></span> Somando suas horas…</p>');
    return;
  }

  if (!data.years.length) {
    box.innerHTML = controls + `<div class="empty"><h2>Ainda não tem nada para contar</h2>
      <p>As Estatísticas usam os episódios marcados com data, os mesmos do Diário. Aperte +1 num anime ou série e volte aqui.</p>
      <button type="button" class="btn primary" data-action="tab" data-tab="watching">Ver Assistindo</button></div>`;
    return;
  }

  const t = data.totals;
  let html = controls;

  if (data.retro) {
    const r = data.retro;
    const best = r.bestRated;
    html += `<section class="ins-retro" aria-label="Retrospectiva de ${esc(r.year)}">
        <p class="ins-kicker">Retrospectiva</p>
        <h2>Seu ${esc(r.year)}</h2>
        <div class="ins-retro-grid">
          <div><p class="ins-label">Mês mais intenso</p><p class="ins-big">${esc(r.month.charAt(0).toUpperCase() + r.month.slice(1))}</p>
            <p class="ins-label">${hoursText(r.monthHours)}</p></div>
          <button type="button" class="ins-retro-item" data-action="open" data-anime="${r.mostWatched.animeId}">
            <p class="ins-label">Mais assistido</p><p class="ins-big">${esc(r.mostWatched.title)}</p>
            <p class="ins-label">${U.plural(r.mostWatched.episodes, "episódio", "episódios")}</p></button>
          ${best ? `<button type="button" class="ins-retro-item wide" data-action="open" data-anime="${best.animeId}">
            <p class="ins-label">Melhor avaliado</p><p class="ins-big">${esc(best.title)} <span class="ins-avg">${U.decimal(Number(best.average).toFixed(1))}★</span></p></button>` : ""}
        </div>
      </section>`;
  }

  html += `<section class="ins-totals" aria-label="Totais">
      <div><p class="ins-num">${U.decimal(t.hours)}</p><p class="ins-label">${t.hours === 1 ? "hora assistida" : "horas assistidas"}</p></div>
      <div><p class="ins-num">${t.episodes}</p><p class="ins-label">${t.episodes === 1 ? "episódio visto" : "episódios vistos"}</p></div>
      <div><p class="ins-num">${t.seasonsFinished}</p><p class="ins-label">${t.seasonsFinished === 1 ? "temporada terminada" : "temporadas terminadas"}</p></div>
    </section>`;

  // Ritmo: barras por mês + calendário + dias seguidos.
  const maxMonth = Math.max(1, ...data.months.map((m) => m.hours));
  const thisKey = U.todayStr().slice(0, 7);
  const bars = data.months.map((m) => {
    const h = Math.max(3, Math.round((m.hours / maxMonth) * 120));
    return `<div class="ins-bar${m.key === thisKey ? " now" : ""}" title="${esc(`${m.label}: ${hoursText(m.hours)}`)}">
        <span class="ins-bar-val">${m.hours ? U.decimal(m.hours) : ""}</span>
        <span class="ins-bar-fill${m.hours ? "" : " zero"}" style="height:${h}px"></span>
        <span class="ins-bar-label">${esc(m.label)}</span></div>`;
  }).join("");
  const c = data.compare;
  const cal = calendarHtml(data.calendar);
  const chartBlock = `<section class="ins-block ins-chart">
      <h3 class="ins-h">Ritmo</h3>
      <p class="ins-sub">Horas por mês · <strong>${hoursText(c.thisMonth)}</strong> este mês, <strong>${hoursText(c.lastMonth)}</strong> em ${esc(c.lastMonthName)}</p>
      <div class="ins-bars" role="img" aria-label="Gráfico de horas por mês">${bars}</div>
    </section>`;
  const calBlock = `<section class="ins-block ins-card ins-cal">
      <div class="ins-card-head"><h3>Dias assistindo</h3><span class="ins-label">${cal.span}</span></div>
      ${cal.html}
      <div class="cal-legend" aria-hidden="true">menos ${CAL_COLORS.map((col) => `<span class="cal-day" style="background:${col}"></span>`).join("")} mais</div>
      <div class="ins-streaks">
        <div><p class="ins-mid">${daysText(data.streak.current)}</p><p class="ins-label">sequência atual</p></div>
        <div><p class="ins-mid accent">${daysText(data.streak.best)}</p><p class="ins-label">recorde de dias seguidos</p></div>
      </div>
    </section>`;

  const gmax = Math.max(1, ...data.genres.map((g) => g.hours));
  const genreBlock = `<section class="ins-block ins-genres">
      <h3 class="ins-h">Gêneros mais vistos</h3>
      ${data.genres.length ? `<ul class="ins-glist">${data.genres.map((g) => `<li>
          <div class="ins-g-head"><span>${esc(g.name)}</span><span class="ins-label">${hoursText(g.hours)}</span></div>
          <div class="ins-g-track"><span style="width:${Math.max(2, Math.round((g.hours / gmax) * 100))}%"></span></div></li>`).join("")}</ul>`
        : '<p class="ins-none">Nada nesse período ainda.</p>'}
    </section>`;

  const topBlock = `<section class="ins-block ins-top">
      <h3 class="ins-h">Mais bem avaliados</h3>
      <p class="ins-sub muted">Média das suas notas por episódio (mínimo de 2 avaliados). Temporadas da mesma série contam juntas.</p>
      ${data.top.length ? `<ol class="ins-list">${data.top.map((item, i) => insightRowHtml(item, i + 1)).join("")}</ol>`
        : '<p class="ins-none">Nada avaliado nesse período ainda.</p>'}
    </section>`;

  html += `<div class="ins-layout">${chartBlock}${genreBlock}${calBlock}${topBlock}</div>`;
  box.innerHTML = html;
  box.classList.toggle("is-loading", ins.loading);
}

function renderBanner() {
  const box = $("#sync-banner");
  const sync = state.sync || {};
  const pending = state.entries.some((e) => e.anime.pendingSync || !e.anime.fetched);
  let html = "";
  if (sync.running && pending) {
    html = '<div class="banner"><span class="spinner"></span><span>Buscando capas e dados…</span></div>';
  } else if (sync.lastError && !state.bannerDismissed) {
    html = `<div class="banner warn"><span>${esc(sync.lastError)} Usando os dados já salvos.</span>
      <button type="button" class="link-btn" data-action="sync">Tentar de novo</button>
      <button type="button" data-action="dismiss-banner" aria-label="Fechar aviso">${U.icon("close", 16)}</button></div>`;
  }
  box.innerHTML = html;
  box.hidden = !html;
}

function setTab(tab) {
  if (!U.TABS.some((t) => t.key === tab)) return;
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

// O servidor devolve um "recibo" de cada mudança; mandar de volta desfaz exatamente aquilo.
function undoAction(token) {
  return token ? { label: "Desfazer", run: () => runUndo(token) } : null;
}

async function runUndo(token) {
  try {
    const res = await api.undo(token);
    applyEntryResult(res.animeId, res.entry);
    toast("Desfeito ↺");
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

// Atualiza tudo o que mostra um anime depois de uma mudança no servidor.
function applyEntryResult(animeId, entry) {
  if (entry) upsertEntry(entry);
  else {
    const old = entryByAnime(animeId);
    if (old) removeEntryLocal(old.id);
  }
  markSearchResult(animeId, entry);
  markRelation(animeId, entry);
  invalidateDiary();
  refreshViews();
  refreshDetailHistory(animeId);
}

function celebrate(entry, flags, undo) {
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
  if (flags.started || flags.added) {
    toast(`▶ ${name} foi para Assistindo. Bom episódio!`, { kind: "win", action: undoAction(undo) });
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
    if ("progress" in patch || "progressDelta" in patch || "status" in patch) invalidateDiary();
    refreshViews();
    refreshDetailHistory(res.entry.animeId);
    if (!silent) celebrate(res.entry, res.flags || {}, res.undo);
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
  const res = await changeEntry(entryId, { progressDelta: 1 }, {
    silent: true,
    optimistic: { progress: entry.progress + 1 },
  });
  state.busy.delete(entryId);
  refreshViews();
  if (!res) return;
  const card = document.querySelector(`.card[data-entry="${entryId}"] .plus-one`);
  if (card) card.classList.add("pop");
  if (!celebrate(res.entry, res.flags || {}, res.undo)) {
    const e = res.entry;
    const total = e.anime.episodes ? ` de ${e.anime.episodes}` : "";
    toast(`✓ Ep ${e.progress}${total} de ${title(e.anime)} · no Diário`, { action: undoAction(res.undo) });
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
    toast(`✓ ${name} em ${U.STATUS[status].short}`, { kind: "win", action: undoAction(res.undo) });
    return res.entry;
  } catch (err) {
    toast(err.message, { kind: "error" });
    if (err instanceof ApiError && err.status === 409) loadLibrary();
    return null;
  }
}

async function removeEntry(entryId) {
  const entry = entryById(entryId);
  if (!entry) return;
  try {
    const res = await api.remove(entryId);
    removeEntryLocal(entryId);
    markSearchResult(entry.animeId, null);
    markRelation(entry.animeId, null);
    invalidateDiary();
    refreshViews();
    toast(`${title(entry.anime)} saiu da lista`, { action: undoAction(res.undo) });
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

// ---------------------------------------------------------------- episódios: marcar, desmarcar, editar

function detailEpisodes(animeId) {
  const d = state.detail;
  return d && d.animeId === animeId && d.episodes ? d.episodes : null;
}

function setEpisodeWatches(animeId, watches) {
  const eps = detailEpisodes(animeId);
  if (!eps) return;
  const by = new Map((watches || []).map((w) => [w.episode, w]));
  for (const item of eps.items) item.watch = by.get(item.number) || null;
}

function seasonOf(animeId) {
  const d = state.detail;
  const fromFranchise = d?.franchise?.seasons.find((s) => s.id === animeId)?.number;
  const fromDetail = d && d.animeId === animeId ? (d.data?.anime?.seasonNumber ?? d.seed?.seasonNumber) : null;
  return fromFranchise || fromDetail || entryByAnime(animeId)?.anime?.seasonNumber || null;
}

async function markEpisodes(animeId, numbers, { label = null, watchedOn = U.todayStr(), reaction = null } = {}) {
  const eps = detailEpisodes(animeId);
  if (eps) {
    for (const item of eps.items) if (numbers.includes(item.number) && !item.watch) item.watch = { pending: true };
    renderDetail();
  }
  try {
    const res = await api.markWatches(animeId, numbers, watchedOn, reaction);
    upsertEntry(res.entry);
    markSearchResult(animeId, res.entry);
    markRelation(animeId, res.entry);
    setEpisodeWatches(animeId, res.watches);
    invalidateDiary();
    refreshViews();
    refreshDetailHistory(animeId);
    const flags = res.flags || {};
    if (!celebrate(res.entry, flags, res.undo)) {
      const code = U.episodeCode(seasonOf(animeId), numbers[numbers.length - 1]);
      const where = watchedOn ? "no Diário" : "marcados, sem data";
      const text = label || (numbers.length === 1 ? `✓ ${code} ${watchedOn ? "no Diário" : "marcado, sem data"}` : `✓ ${numbers.length} episódios ${where}`);
      const said = reaction ? ` · ${U.reactionText(reaction)}` : "";
      toast(text + said, { action: undoAction(res.undo) });
    }
  } catch (err) {
    toast(err.message, { kind: "error" });
    if (state.detail && state.detail.animeId === animeId) loadEpisodes(animeId);
  }
}

// Tocou num episódio não visto. Se pulou algum antes, pergunta se marca também.
function onEpisodeTap(number) {
  const d = state.detail;
  const eps = d && d.episodes;
  if (!eps) return;
  const item = eps.items.find((i) => i.number === number);
  if (!item) return;
  if (item.watch && !item.watch.pending) {
    openWatchEditor({
      watch: item.watch,
      animeId: d.animeId,
      anime: d.data?.anime || d.seed,
      episodeTitle: item.title,
      seasonNumber: seasonOf(d.animeId),
    });
    return;
  }
  if (item.watch || item.notAired) return;
  const missing = eps.items.filter((i) => i.number < number && !i.watch && !i.notAired).map((i) => i.number);
  if (missing.length) {
    openEditor({ kind: "gap", animeId: d.animeId, number, missing });
    return;
  }
  askMark({ animeId: d.animeId, number });
}

// Um episódio: pop-up com o comentário rápido (opcional) e a data (Hoje ou outro dia).
function askMark({ animeId, number, replace = false }) {
  const d = state.detail;
  const item = detailEpisodes(animeId)?.items.find((i) => i.number === number);
  const editor = {
    kind: "mark", animeId, number, reaction: null,
    anime: d?.data?.anime || d?.seed || entryByAnime(animeId)?.anime || {},
    episodeTitle: item?.title || null,
    seasonNumber: seasonOf(animeId),
  };
  if (replace && state.editor) {
    state.editor = editor;
    renderEditor();
  } else {
    openEditor(editor);
  }
}

function reactionPickerHtml(selected, action) {
  return `<div class="reactions" role="group" aria-label="O que achou?">${U.REACTIONS.map((r) => `
    <button type="button" class="reaction r-${r.key}${selected === r.key ? " on" : ""}" data-action="${action}"
      data-reaction="${r.key}" aria-pressed="${selected === r.key}">
      <span class="reaction-emoji" aria-hidden="true">${r.emoji}</span><span>${esc(r.label)}</span></button>`).join("")}
  </div>`;
}

// Marcar vários episódios de uma vez: pergunta a data. Só o que tem data entra no Diário.
function askWhen({ count, animeId, onPick, replace = false }) {
  const editor = { kind: "when", count, animeId, onPick, picked: false };
  if (replace && state.editor) {
    state.editor = editor;
    renderEditor();
  } else {
    openEditor(editor);
  }
}

function markWholeSeason() {
  const d = state.detail;
  const eps = d && d.episodes;
  if (!eps) return;
  const todo = eps.items.filter((i) => !i.watch && !i.notAired).map((i) => i.number);
  if (!todo.length) {
    toast("Todos os episódios lançados já estão marcados ✓");
    return;
  }
  const season = seasonOf(d.animeId);
  const mark = (watchedOn) => markEpisodes(d.animeId, todo, {
    watchedOn,
    label: `✓ ${season ? `T${season}` : "Temporada"}: ${U.plural(todo.length, "episódio marcado", "episódios marcados")}${watchedOn ? "" : ", sem data"}`,
  });
  if (todo.length > 1) askWhen({ count: todo.length, animeId: d.animeId, onPick: mark });
  else mark(U.todayStr());
}

async function saveWatch(patch) {
  const ed = state.editor;
  if (!ed || ed.kind !== "watch") return;
  try {
    const res = await api.editWatch(ed.watch.id, patch);
    ed.watch = res.watch;
    const eps = detailEpisodes(ed.animeId);
    if (eps) {
      const item = eps.items.find((i) => i.number === res.watch.episode);
      if (item && item.watch && item.watch.id === res.watch.id) item.watch = res.watch;
    }
    const di = diaryItem(res.watch.id);
    if (di) Object.assign(di, { watchedOn: res.watch.watchedOn, rating: res.watch.rating, reaction: res.watch.reaction });
    if ("watchedOn" in patch) invalidateDiary();
    renderEditor();
    refreshViews();
    toast("watchedOn" in patch ? (res.watch.watchedOn ? "Data salva ✓" : "Tirado do Diário (continua marcado)") :
      "reaction" in patch ? (res.watch.reaction ? U.reactionText(res.watch.reaction) : "Comentário removido") :
      res.watch.rating ? `Nota do episódio: ${U.formatStars(res.watch.rating)}` : "Nota removida");
  } catch (err) {
    toast(err.message, { kind: "error" });
    renderEditor();
  }
}

async function deleteWatch() {
  const ed = state.editor;
  if (!ed || ed.kind !== "watch") return;
  const { watch, animeId, seasonNumber } = ed;
  closeLayer("editor");
  try {
    const res = await api.deleteWatch(watch.id);
    applyEntryResult(res.animeId, res.entry);
    const code = U.episodeCode(seasonNumber, watch.episode);
    toast(watch.active === false ? `${code} apagado do Diário` : `${code} desmarcado`, { action: undoAction(res.undo) });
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

function renderSearchMedia() {
  $("#search-media").innerHTML = mediaSwitchHtml();
  searchInput.placeholder = state.media === "tv" ? "Buscar série" : "Buscar anime";
}

function openSearchView() {
  if ($("#search-view").hidden) {
    renderSearchMedia();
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
  searchInput.placeholder = "Buscar anime ou série";
  $("#search-view").hidden = true;
  $("#list-view").hidden = false;
  renderList();
}

const runSearch = U.debounce(async (q) => {
  if (searchAbort) searchAbort.abort();
  searchAbort = new AbortController();
  try {
    const media = state.media;
    const data = await api.search(q, media, searchAbort.signal);
    if (q !== state.search.query || media !== state.media) return;
    state.search.results = data.results || [];
    state.search.error = null;
    state.search.needsKey = false;
  } catch (err) {
    if (err && err.name === "AbortError") return;
    if (q !== state.search.query) return;
    state.search.results = null;
    state.search.error = searchErrorText(err);
    state.search.needsKey = err instanceof ApiError && err.data?.kind === "no_key";
  }
  state.search.loading = false;
  renderResults();
}, 350);

function searchErrorText(err) {
  if (err instanceof ApiError) {
    if (err.status === 503) {
      return `Sem internet ou o ${U.MEDIA[state.media].source} está fora do ar. Tente de novo em instantes.`;
    }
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
  if (U.isTv(item)) {
    // Série: os botões valem para a T1 (as outras temporadas ficam nas abas da série).
    const entry = item.entry;
    if (entry) {
      return `<button type="button" class="chip status-${entry.status}" data-action="open" data-anime="${entry.animeId}">
        ${U.icon(U.STATUS[entry.status]?.icon || "check", 13)} ${esc(statusLabel(entry.status))}${entry.seasonNumber ? ` · T${entry.seasonNumber}` : ""}</button>`;
    }
    return `
      <button type="button" class="btn small" data-action="add-show" data-status="planning" data-show="${item.showId}">${U.icon("plus", 15)} Fila</button>
      <button type="button" class="btn small ghost" data-action="add-show" data-status="watching" data-show="${item.showId}">Assistindo</button>`;
  }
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
  const source = U.MEDIA[state.media].source;
  if (s.loading && !s.results) {
    box.innerHTML = `<p class="notice loading-line" style="justify-content:center"><span class="spinner"></span> Buscando no ${source}…</p>`;
    return;
  }
  if (s.error) {
    box.innerHTML = `<p class="notice">${esc(s.error)}</p>` + (s.needsKey
      ? '<p style="text-align:center"><button type="button" class="btn primary" data-action="tmdb">Colar a chave do TMDB</button></p>'
      : "");
    return;
  }
  if (!s.results || !s.results.length) {
    box.innerHTML = state.media === "tv"
      ? '<p class="notice">Nada encontrado. Tente o nome em português ou em inglês.</p>'
      : '<p class="notice">Nada encontrado. Tente o nome em inglês ou em japonês (romaji).</p>';
    return;
  }
  box.innerHTML = s.results
    .map((item) => {
      const bits = [item.seasonYear, U.formatLabel(item.format), item.episodes ? U.plural(item.episodes, "ep", "eps") : ""]
        .filter(Boolean);
      const alt = U.secondaryTitle(item, state.lang);
      const opener = U.isTv(item)
        ? `data-action="open-show" data-show="${item.showId}"`
        : `data-action="open" data-anime="${item.id}"`;
      return `<div class="result">
        <button type="button" class="result-open" ${opener}>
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
  const results = state.search.results || [];
  const item = results.find((r) => r.id === animeId && r.id !== null);
  if (item) item.entry = entry ? { id: entry.id, status: entry.status, progress: entry.progress } : null;
  // Série: o resultado é a série inteira; mostra a temporada que entrou (ou some, se saiu).
  const showId = entry?.anime?.showId;
  for (const r of results) {
    if (!U.isTv(r)) continue;
    if (showId && r.showId === showId) {
      r.entry = { id: entry.id, animeId, status: entry.status, progress: entry.progress, seasonNumber: entry.anime.seasonNumber };
    } else if (!entry && r.entry && r.entry.animeId === animeId) {
      r.entry = null;
    }
  }
}

// Série escolhida na busca: o servidor grava as temporadas e diz qual abrir.
async function resolveShow(showId) {
  try {
    return await api.openShow(showId);
  } catch (err) {
    toast(err.message, { kind: "error" });
    return null;
  }
}

async function openShow(showId) {
  const res = await resolveShow(showId);
  if (res) openDetail(res.openId, res.anime);
}

async function addShow(showId, status) {
  const res = await resolveShow(showId);
  if (!res) return null;
  const existing = entryByAnime(res.openId);
  if (existing) {
    openDetail(res.openId, res.anime);
    return existing;
  }
  return addToList(res.openId, status, { seed: res.anime });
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

function openDetail(animeId, seed = null, { franchise = null } = {}) {
  const sheet = $("#sheet");
  const known = entryByAnime(animeId);
  // Trocar de temporada pelas abas mantém as abas na tela (sem piscar).
  const keep = franchise && franchise.seasons.concat(franchise.extras).some((m) => m.id === animeId) ? franchise : null;
  state.detail = {
    animeId,
    seed: seed || known?.anime || searchSeed(animeId),
    data: null,
    loading: true,
    synopsisOpen: false,
    episodes: null,
    episodesError: null,
    franchise: keep,
    view: "main",
    showWatched: false,
    epLimit: EP_PAGE,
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
  if (!keep) loadFranchise(animeId);
}

function loadDetail(animeId) {
  loadDetailMain(animeId);
  loadEpisodes(animeId);
}

async function loadDetailMain(animeId) {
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

async function loadEpisodes(animeId) {
  try {
    const data = await api.episodes(animeId);
    if (!state.detail || state.detail.animeId !== animeId) return;
    state.detail.episodes = data;
    state.detail.episodesError = null;
  } catch (err) {
    if (!state.detail || state.detail.animeId !== animeId) return;
    state.detail.episodesError = err.message;
  }
  renderDetail();
}

async function loadFranchise(animeId) {
  try {
    const data = await api.franchise(animeId);
    if (!state.detail || state.detail.animeId !== animeId) return;
    state.detail.franchise = data;
  } catch {
    return; // sem abas de temporada: a tela funciona igual
  }
  renderDetail();
}

// Depois de uma mudança, recarrega episódios e histórico do anime aberto (rápido: já está no banco).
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

function starsHtml(value, { kind = "entry", label = "Sua nota" } = {}) {
  const v = value || 0;
  const star = (i) => {
    const fill = Math.max(0, Math.min(1, v - i)) * 100;
    return `<span class="star"><svg class="bg" viewBox="0 0 24 24" aria-hidden="true"><path d="${U.STAR_PATH}"/></svg>` +
      `<span class="fill" style="width:${fill}%"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${U.STAR_PATH}"/></svg></span></span>`;
  };
  return `<div class="stars" role="slider" tabindex="0" aria-label="${esc(label)}" aria-valuemin="0" aria-valuemax="5"
    aria-valuenow="${v}" aria-valuetext="${esc(U.formatRatingText(v))}" data-value="${v}" data-kind="${kind}">${[0, 1, 2, 3, 4].map(star).join("")}</div>`;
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

// Abas T1 T2 T3 · Extras (cada temporada é um anime separado no AniList).
function seasonTabsHtml(d) {
  const fr = d.franchise;
  if (!fr || (fr.seasons.length < 2 && !fr.extras.length)) return "";
  const mark = (m) => {
    const st = (entryByAnime(m.id) || m.entry)?.status;
    if (st === "completed") return `<span class="season-mark done" aria-label="assistida">${U.icon("check", 12)}</span>`;
    if (st === "watching") return '<span class="season-mark watching" aria-label="assistindo"></span>';
    if (st === "planning") return '<span class="season-mark planning" aria-label="na fila"></span>';
    return "";
  };
  const tabs = fr.seasons.map((s) => {
    const pressed = d.view === "main" && s.id === d.animeId;
    const label = `Temporada ${s.number}: ${title(s)}`;
    return `<button type="button" class="season-tab" data-action="season-tab" data-anime="${s.id}"
      aria-pressed="${pressed}" aria-label="${esc(label)}" title="${esc(label)}">T${s.number}${mark(s)}</button>`;
  });
  if (fr.extras.length) {
    tabs.push(`<button type="button" class="season-tab" data-action="extras-tab" aria-pressed="${d.view === "extras"}">
      Extras <span class="season-count">${fr.extras.length}</span></button>`);
  }
  return `<div class="season-tabs" role="group" aria-label="Temporadas">${tabs.join("")}</div>`;
}

function memberSub(m) {
  return [m.seasonYear, U.formatLabel(m.format), m.episodes ? U.plural(m.episodes, "ep", "eps") : ""].filter(Boolean).join(" · ");
}

function extrasHtml(d) {
  const fr = d.franchise;
  const rows = fr.extras.map((m) => {
    const st = entryByAnime(m.id) || m.entry;
    const action = st
      ? `<span class="chip status-${st.status}">${esc(statusLabel(st.status))}</span>`
      : `<button type="button" class="btn small" data-action="add" data-status="planning" data-anime="${m.id}">${U.icon("plus", 15)} Fila</button>`;
    const kind = m.relation && U.RELATIONS[m.relation] && !["PREQUEL", "SEQUEL"].includes(m.relation)
      ? U.RELATIONS[m.relation] : U.formatLabel(m.format);
    return `<div class="relation">
      <button type="button" class="relation-open" data-action="open-member" data-anime="${m.id}">
        ${coverHtml(m)}
        <span class="relation-text">
          <p class="relation-kind">${esc(kind)}</p>
          <p class="relation-title">${esc(title(m))}</p>
          <p class="relation-sub">${esc(memberSub(m))}</p>
        </span>
      </button>${action}</div>`;
  }).join("");
  const heading = fr.extras.every((m) => U.isTv(m)) ? "Especiais" : "Filmes, OVAs e especiais";
  return `<div class="block"><h3 class="block-title">${heading}</h3><div class="relations">${rows}</div></div>`;
}

function episodeRowHtml(item, season) {
  const w = item.watch;
  const seen = !!w;
  const name = item.title || `Episódio ${item.number}`;
  const sub = [];
  if (seen && !w.pending) {
    sub.push(`<span class="ep-seen">✓ ${w.watchedOn ? `visto ${esc(U.formatDay(w.watchedOn))}` : "visto"}</span>`);
    if (w.rating) sub.push(`<span class="ep-stars">${U.formatStars(w.rating)}</span>`);
    if (w.reaction) sub.push(`<span class="ep-reaction r-${esc(w.reaction)}">${esc(U.reactionText(w.reaction))}</span>`);
  } else if (item.notAired) {
    const when = item.airingAt ? U.formatWhen(new Date(item.airingAt * 1000).toISOString()) : U.formatDay(item.aired);
    sub.push(when ? `estreia ${esc(when)}` : "ainda não saiu");
  } else if (item.aired) {
    sub.push(esc(U.formatDay(item.aired, { year: true })));
  }
  if (item.filler) sub.push('<span class="ep-tag">filler</span>');
  if (item.recap) sub.push('<span class="ep-tag">recap</span>');
  const code = U.episodeCode(season, item.number);
  const aria = seen ? `${code}, ${name}. Visto. Editar data ou nota` : `${code}, ${name}. Marcar como visto`;
  return `<li class="ep-row${seen ? " seen" : ""}${item.notAired ? " future" : ""}${w && w.pending ? " pending" : ""}">
    <button type="button" class="ep-main" data-action="ep" data-ep="${item.number}" aria-label="${esc(aria)}"${item.notAired && !seen ? " disabled" : ""}>
      <span class="ep-num">${item.number}</span>
      <span class="ep-text">
        <span class="ep-title${item.title ? "" : " untitled"}">${esc(name)}</span>
        ${sub.length ? `<span class="ep-sub">${sub.join('<span class="sep">·</span>')}</span>` : ""}
      </span>
      <span class="ep-check" aria-hidden="true">${U.icon(seen ? "checkCircle" : "circle", 26)}</span>
    </button>
  </li>`;
}

function episodeListHtml(d, season) {
  if (d.episodesError && !d.episodes) {
    return `<p class="warning-note">${esc(d.episodesError)}</p>
      <button type="button" class="link-btn" data-action="episodes-reload">Tentar de novo</button>`;
  }
  const eps = d.episodes;
  if (!eps) return '<p class="loading-line ep-loading"><span class="spinner"></span> Carregando a lista de episódios…</p>';
  const items = eps.items || [];
  if (!items.length) {
    const a = d.data?.anime || d.seed;
    return U.isTv(a)
      ? '<p class="lang-note">O TMDB ainda não informou os episódios desta temporada.</p>'
      : '<p class="lang-note">O AniList ainda não informou os episódios deste anime.</p>';
  }
  const seenCount = items.filter((i) => i.watch).length;
  const aired = items.filter((i) => !i.notAired).length;
  const left = items.filter((i) => !i.watch && !i.notAired).length;
  let html = `<div class="ep-tools">
      <span class="ep-count"><strong>${seenCount}</strong> de ${eps.total || aired} vistos</span>
      ${left ? `<button type="button" class="btn small ghost" data-action="mark-season">${U.icon("checkAll", 16)} Marcar ${season ? `T${season}` : "todos"} como vista</button>` : ""}
    </div>`;

  // Séries longas: esconde o começo já visto e mostra de 100 em 100.
  let start = 0;
  const firstOpen = items.findIndex((i) => !i.watch);
  if (items.length > 60 && !d.showWatched && firstOpen > 5) {
    start = firstOpen;
    html += `<button type="button" class="ep-summary" data-action="show-watched">
      ${U.icon("check", 16)} Eps 1 a ${items[firstOpen - 1].number} vistos <span>mostrar</span></button>`;
  }
  const visible = items.slice(start, start + d.epLimit);
  html += `<ol class="ep-list">${visible.map((i) => episodeRowHtml(i, season)).join("")}</ol>`;
  if (start + d.epLimit < items.length) {
    html += `<button type="button" class="btn ghost block ep-more" data-action="ep-more">Mostrar mais episódios (${items.length - start - d.epLimit})</button>`;
  }
  const notes = [];
  if (eps.warning) notes.push(esc(eps.warning));
  else if (eps.source) notes.push(`Títulos dos episódios: ${esc(eps.source)}.`);
  else if (!items.some((i) => i.title)) notes.push("Ainda sem os títulos dos episódios.");
  if (notes.length) html += `<p class="lang-note">${notes.join(" ")}</p>`;
  return html;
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

  html += seasonTabsHtml(d);
  if (d.view === "extras") {
    html += extrasHtml(d) + "</div>";
    panel.innerHTML = html;
    panel.scrollTop = scroll;
    return;
  }

  if (data && data.warning) html += `<p class="warning-note">${esc(data.warning)}</p>`;
  if (d.error) html += `<p class="warning-note">${esc(d.error)}</p>`;
  const next = anime.nextAiring;
  if (next && (next.airingAt || next.airingDate)) {
    const when = next.airingAt ? U.formatWhen(new Date(next.airingAt * 1000).toISOString()) : U.formatDay(next.airingDate);
    html += `<p class="warning-note" style="background:rgba(64,188,244,.1);color:var(--blue)">Ep ${esc(next.episode)} sai ${esc(when)}</p>`;
  }

  // Status
  if (entry) {
    html += `<div class="block"><h3 class="block-title">Na sua lista</h3><div class="segmented">
      ${U.STATUS_TABS.map((t) => `<button type="button" data-action="set-status" data-status="${t.key}" aria-pressed="${entry.status === t.key}">
        ${U.icon(U.STATUS[t.key].icon, 16)} ${esc(U.STATUS[t.key].label)}</button>`).join("")}
    </div>
    ${entry.status === "dropped"
      ? `<p class="drop-note">${U.icon("x", 14)} Você abandonou${U.isTv(anime) ? " esta temporada" : ""}. Toque em Assistindo para voltar.</p>`
      : `<button type="button" class="drop-btn" data-action="set-status" data-status="dropped">${U.icon("x", 15)} Abandonar</button>`}
    </div>`;
  } else {
    html += `<div class="block"><h3 class="block-title">Adicionar à lista</h3><div class="segmented add">
      <button type="button" data-action="add" data-status="planning" data-anime="${d.animeId}">${U.icon("clock", 16)} Na fila</button>
      <button type="button" data-action="add" data-status="watching" data-anime="${d.animeId}">${U.icon("play", 16)} Assistindo</button>
      <button type="button" data-action="add" data-status="completed" data-anime="${d.animeId}">${U.icon("check", 16)} Já assisti</button>
    </div></div>`;
  }

  // Episódios: contador rápido (+1) e a lista, um por um
  const season = seasonOf(d.animeId);
  html += `<div class="block"><h3 class="block-title">Episódios${season ? ` <span class="block-title-sub">· Temporada ${season}</span>` : ""}</h3>`;
  if (entry) {
    const p = entry.progress || 0;
    const pct = eps ? Math.min(100, (p / eps) * 100) : 0;
    const left = U.remainingMinutes(entry);
    let hint;
    if (eps && p >= eps) hint = "Completo ✓";
    else if (eps) hint = `${U.plural(eps - p, "episódio", "episódios")} para o fim${left ? ` · ${U.formatMinutes(left)}` : ""}`;
    else hint = "Total de episódios ainda não definido";
    html += `
      <div class="stepper">
        <button type="button" class="step-btn" data-action="step" data-delta="-1" aria-label="Um episódio a menos"${p <= 0 ? " disabled" : ""}>${U.icon("minus", 22)}</button>
        <div class="stepper-mid">
          <label class="stepper-count">Ep <input class="stepper-input" type="number" inputmode="numeric" min="0"${eps ? ` max="${eps}"` : ""}
            value="${p}" aria-label="Episódio atual" data-action="set-progress">${eps ? `<small>/ ${eps}</small>` : ""}</label>
          <div class="progress${eps && p >= eps ? " done" : ""}"><span style="width:${pct.toFixed(1)}%"></span></div>
          <div class="stepper-hint">${esc(hint)}</div>
        </div>
        <button type="button" class="step-btn plus" data-action="step" data-delta="1" aria-label="Vi mais um episódio"${eps && p >= eps ? " disabled" : ""}>${U.icon("plus", 22)}</button>
      </div>`;
  }
  html += episodeListHtml(d, season) + "</div>";

  // Nota do anime
  if (entry) {
    html += `<div class="block"><h3 class="block-title">Sua nota</h3>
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
    html += U.isTv(anime) ? '<p class="lang-note">Texto do TMDB.</p>' : '<p class="lang-note">Texto do AniList (em inglês).</p>';
  } else if (d.loading) {
    html += `<p class="loading-line"><span class="spinner"></span> Carregando do ${U.isTv(anime) ? "TMDB" : "AniList"}…</p>`;
  } else {
    html += '<p class="lang-note">Sem sinopse por enquanto.</p>';
  }
  html += "</div>";

  // Relacionados que não são temporada nem extra (spin-off, versão alternativa...)
  const fr = d.franchise;
  const inFranchise = new Set(fr ? fr.seasons.concat(fr.extras).map((m) => m.id) : []);
  const rels = fr && data && data.anime && (data.anime.relations || []).filter((r) => !inFranchise.has(r.id));
  if (rels && rels.length) {
    html += `<div class="block"><h3 class="block-title">Relacionados</h3><div class="relations">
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
    ? `<a class="btn ghost small" href="${esc(anime.siteUrl)}" target="_blank" rel="noopener noreferrer">${U.icon("external", 16)} Ver no ${U.isTv(anime) ? "TMDB" : "AniList"}</a>`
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

// Estrelas do anime (detalhe) ou de um episódio (editor).
function commitStars(el, value) {
  if (el.dataset.kind === "watch") {
    const ed = state.editor;
    const rating = value || null;
    if (!ed || ed.kind !== "watch" || rating === (ed.watch.rating || null)) {
      renderEditor();
      return;
    }
    ed.watch = { ...ed.watch, rating };
    renderEditor();
    saveWatch({ rating });
    return;
  }
  commitRating(value);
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
    commitStars(el, value);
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
    commitStars(el, next);
    requestAnimationFrame(() => {
      const again = panel.querySelector(".stars");
      if (again) again.focus();
    });
  });
}

// ---------------------------------------------------------------- Jellyfin (beta): avaliar ao terminar

// Busca o que você terminou no Jellyfin e abre o pop-up do primeiro que ainda não foi adiado.
// force = veio do link do Telegram (#jellyfin): abre mesmo se você tinha tocado em "Depois".
async function checkJellyfin({ force = false } = {}) {
  const jf = state.jellyfin;
  if (jf.loading) return;
  jf.loading = true;
  try {
    const res = await api.jellyfinPending();
    jf.items = res.items || [];
  } catch {
    return; // servidor antigo ou fora do ar: o pop-up é extra, nunca atrapalha
  } finally {
    jf.loading = false;
  }
  if (force) jf.snoozed.clear();
  if (layers.length) return; // não abre por cima de outra coisa
  const next = jf.items.find((i) => !jf.snoozed.has(i.id));
  if (next) openJellyfin(next);
  else if (force) toast("Nada para avaliar do Jellyfin ✓");
}

function openJellyfin(item) {
  openEditor({
    kind: "jellyfin", item, reaction: null, picking: !item.animeId,
    animeId: item.animeId, episode: item.episode || item.jellyfin.episode || 1,
  });
}

function jellyfinChoices(ed) {
  const order = { watching: 0, paused: 1, planning: 2, completed: 3, dropped: 4 };
  const list = [...state.entries].sort((a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9) ||
    title(a.anime).localeCompare(title(b.anime), "pt-BR"));
  return list.map((e) => {
    const season = e.anime.seasonNumber ? ` · T${e.anime.seasonNumber}` : "";
    return `<option value="${e.animeId}"${e.animeId === ed.animeId ? " selected" : ""}>${esc(title(e.anime) + season)}</option>`;
  }).join("");
}

function jellyfinEditorHtml(ed, close) {
  const it = ed.item;
  const jf = it.jellyfin || {};
  const anime = (ed.animeId === it.animeId ? it.anime : entryByAnime(ed.animeId)?.anime) || null;
  const isMovie = it.kind === "movie";
  const code = isMovie ? "Filme" : U.episodeCode(anime?.seasonNumber || null, ed.episode);
  const epTitle = ed.animeId === it.animeId ? it.episodeTitle : null;
  const name = anime ? title(anime) : jf.seriesName || jf.name || "?";
  const fromJf = isMovie ? jf.name : `${jf.seriesName || ""} · S${jf.season ?? "?"}E${jf.episode ?? "?"}`;
  const today = U.todayStr();
  const already = it.watch && ed.animeId === it.animeId;
  const left = state.jellyfin.items.length;
  const picker = ed.picking ? `
    <div class="field jf-pick">
      <span class="field-label">${it.animeId ? "Qual foi?" : "Não achei na sua lista. Qual foi?"}</span>
      <select id="jf-anime" class="jf-select" aria-label="Anime ou série">
        ${ed.animeId ? "" : `<option value="" selected disabled>Escolha…</option>`}${jellyfinChoices(ed)}
      </select>
      ${isMovie ? "" : `<label class="field-row jf-ep">Episódio
        <input type="number" id="jf-episode" class="date-input" min="1" step="1" value="${ed.episode}"></label>`}
    </div>` : "";
  return `${close}
    <p class="jf-kicker">🍿 Acabou no Jellyfin${left > 1 ? ` · ${left} para avaliar` : ""}</p>
    <h2 class="menu-title" id="editor-title">${esc(code)}${epTitle ? ` · ${esc(epTitle)}` : ""}</h2>
    <p class="editor-sub">${esc(name)}${ed.picking ? "" : ` <button type="button" class="link-btn jf-change" data-action="jf-change">${it.sure ? "Trocar" : "Não é esse? Trocar"}</button>`}</p>
    ${fromJf ? `<p class="editor-sub jf-from">No Jellyfin: ${esc(fromJf)}</p>` : ""}
    <div class="editor-body">
      ${picker}
      <div class="field">
        <span class="field-label">O que achou?</span>
        ${reactionPickerHtml(ed.reaction, "jf-reaction")}
      </div>
      <div class="field">
        ${already ? `<p class="field-hint">Já estava marcado no Maratoma: só salva o comentário.</p>` : `<span class="field-label">Quando você viu?</span>`}
        <button type="button" class="btn primary block" data-action="jf-save" data-when="default"
          ${ed.animeId ? "" : "disabled"}>${already ? "Salvar comentário" : `${U.icon("calendar", 18)} Salvar · ${esc(it.watchedOn === today ? "Hoje" : U.formatDay(it.watchedOn))}`}</button>
        ${already ? "" : `<div class="field-row mark-date-row">
          <input type="date" id="jf-date" class="date-input" max="${today}" min="1950-01-01" aria-label="Outro dia">
          <button type="button" class="btn small" data-action="jf-save" data-when="date" ${ed.animeId ? "" : "disabled"}>Usar este dia</button>
        </div>`}
      </div>
      <div class="editor-actions">
        <button type="button" class="link-btn" data-action="jf-later">Depois</button>
        <span class="spacer"></span>
        <button type="button" class="link-btn" data-action="jf-dismiss">Não avaliar</button>
      </div>
    </div>`;
}

function dropJellyfin(id) {
  state.jellyfin.items = state.jellyfin.items.filter((i) => i.id !== id);
}

// Fecha o pop-up e, se ainda houver outro pendente, abre o próximo.
function nextJellyfin() {
  closeLayerThen("editor", () => {
    const next = state.jellyfin.items.find((i) => !state.jellyfin.snoozed.has(i.id));
    if (next && !layers.length) openJellyfin(next);
  });
}

async function saveJellyfin(when) {
  const ed = state.editor;
  if (!ed || ed.kind !== "jellyfin") return;
  let watchedOn = ed.item.watchedOn;
  if (when === "date") {
    watchedOn = $("#jf-date").value;
    if (!watchedOn) {
      toast("Escolha o dia no calendário primeiro.", { kind: "error" });
      return;
    }
  }
  if (!ed.animeId) {
    toast("Escolha qual anime ou série foi.", { kind: "error" });
    return;
  }
  const body = { animeId: ed.animeId, episode: ed.episode, watchedOn };
  if (ed.reaction) body.reaction = ed.reaction;
  try {
    const res = await api.jellyfinRate(ed.item.id, body);
    upsertEntry(res.entry);
    invalidateDiary();
    refreshViews();
    dropJellyfin(ed.item.id);
    const anime = res.entry?.anime;
    const code = ed.item.kind === "movie" ? "Filme" : U.episodeCode(anime?.seasonNumber || null, res.watch.episode);
    const said = res.watch.reaction ? `${U.reactionText(res.watch.reaction)} · ` : "";
    toast(`${said}${code} ✓`, { action: undoAction(res.undo) });
    nextJellyfin();
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

async function dismissJellyfin() {
  const ed = state.editor;
  if (!ed || ed.kind !== "jellyfin") return;
  try {
    await api.jellyfinDismiss(ed.item.id);
    dropJellyfin(ed.item.id);
    toast("Ok, sem avaliação");
    nextJellyfin();
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

// ---------------------------------------------------------------- editor de episódio (data, nota) e perguntas

let editorFocus = null;

function openEditor(editor) {
  const layer = $("#editor");
  state.editor = editor;
  if (layer.hidden) {
    editorFocus = document.activeElement;
    layer.hidden = false;
    document.body.classList.add("locked");
    pushLayer("editor", hideEditor);
  }
  renderEditor();
  $("#editor-panel").focus({ preventScroll: true });
}

function openWatchEditor({ watch, animeId, anime, episodeTitle, seasonNumber, fromDiary = false }) {
  openEditor({ kind: "watch", watch: { ...watch }, animeId, anime, episodeTitle, seasonNumber, fromDiary });
}

function hideEditor() {
  const cancelled = state.editor && state.editor.kind === "when" && !state.editor.picked;
  $("#editor").hidden = true;
  if ($("#sheet").hidden && $("#menu").hidden) document.body.classList.remove("locked");
  state.editor = null;
  $("#editor-panel").innerHTML = "";
  if (cancelled && state.detail) renderDetail();
  if (editorFocus && document.contains(editorFocus)) editorFocus.focus({ preventScroll: true });
}

function renderEditor() {
  const ed = state.editor;
  const panel = $("#editor-panel");
  if (!ed) return;
  const hadStarFocus = document.activeElement && document.activeElement.matches("#editor-panel .stars");
  const close = `<div class="grabber" aria-hidden="true"></div>
    <button type="button" class="icon-btn layer-close" data-close aria-label="Fechar">${U.icon("close", 20)}</button>`;

  if (ed.kind === "when") {
    const today = U.todayStr();
    panel.innerHTML = `${close}
      <h2 class="menu-title" id="editor-title">Quando você viu?</h2>
      <p class="editor-sub">${esc(U.plural(ed.count, "episódio", "episódios"))}. Só episódio com data aparece no Diário.</p>
      <div class="editor-actions stack">
        <button type="button" class="btn primary block" data-action="when-pick" data-when="today">${U.icon("calendar", 18)} Hoje</button>
        <button type="button" class="btn ghost block" data-action="when-pick" data-when="none">Não lembro (sem data, fora do Diário)</button>
      </div>
      <div class="editor-body">
        <div class="field">
          <label for="when-date">Outro dia</label>
          <div class="field-row">
            <input type="date" id="when-date" class="date-input" max="${today}" min="1950-01-01">
            <button type="button" class="btn small" data-action="when-pick" data-when="date">Usar este dia</button>
          </div>
        </div>
      </div>`;
    return;
  }

  if (ed.kind === "jellyfin") {
    panel.innerHTML = jellyfinEditorHtml(ed, close);
    return;
  }

  if (ed.kind === "mark") {
    const today = U.todayStr();
    const code = U.episodeCode(ed.seasonNumber, ed.number);
    panel.innerHTML = `${close}
      <h2 class="menu-title" id="editor-title">${esc(code)}${ed.episodeTitle ? ` · ${esc(ed.episodeTitle)}` : ""}</h2>
      <p class="editor-sub">${esc(title(ed.anime || {}))}</p>
      <div class="editor-body">
        <div class="field">
          <span class="field-label">O que achou? <span class="field-opt">(opcional)</span></span>
          ${reactionPickerHtml(ed.reaction, "mark-reaction")}
        </div>
        <div class="field">
          <span class="field-label">Quando você viu?</span>
          <button type="button" class="btn primary block" data-action="mark-pick" data-when="today">${U.icon("calendar", 18)} Hoje</button>
          <div class="field-row mark-date-row">
            <input type="date" id="mark-date" class="date-input" max="${today}" min="1950-01-01" aria-label="Outro dia">
            <button type="button" class="btn small" data-action="mark-pick" data-when="date">Usar este dia</button>
          </div>
          <button type="button" class="link-btn" data-action="mark-pick" data-when="none">Não lembro (marca sem data, fora do Diário)</button>
        </div>
      </div>`;
    return;
  }

  if (ed.kind === "gap") {
    const n = ed.number;
    const m = ed.missing;
    const contiguous = m.length === m[m.length - 1] - m[0] + 1;
    const range = m.length === 1 ? `o ep ${m[0]}` : contiguous ? `os eps ${m[0]} a ${m[m.length - 1]}` : `os ${m.length} eps que faltam antes dele`;
    panel.innerHTML = `${close}
      <h2 class="menu-title" id="editor-title">Marcar também ${esc(range)}?</h2>
      <p class="editor-sub">Você marcou o ep ${n}, mas ${m.length === 1 ? "o anterior não está marcado" : "os anteriores não estão marcados"}.</p>
      <div class="editor-actions stack">
        <button type="button" class="btn primary block" data-action="gap-all">${U.icon("checkAll", 18)} Sim, marcar ${m.length + 1} episódios</button>
        <button type="button" class="btn ghost block" data-action="gap-one">Só o ep ${n}</button>
      </div>`;
    return;
  }

  const w = ed.watch;
  const code = U.episodeCode(ed.seasonNumber, w.episode);
  const animeName = title(ed.anime || {});
  const today = U.todayStr();
  panel.innerHTML = `${close}
    <h2 class="menu-title" id="editor-title">${esc(code)}${ed.episodeTitle ? ` · ${esc(ed.episodeTitle)}` : ""}</h2>
    <p class="editor-sub">${esc(animeName)}</p>
    <div class="editor-body">
      <div class="field">
        <label for="watch-date">Assisti em</label>
        <div class="field-row">
          <input type="date" id="watch-date" class="date-input" value="${esc(w.watchedOn || "")}" max="${today}" min="1950-01-01">
          ${w.watchedOn !== today ? '<button type="button" class="btn small ghost" data-action="watch-today">Hoje</button>' : ""}
        </div>
        <p class="field-hint">${w.watchedOn
          ? "Aparece no Diário nesse dia."
          : "Sem data: conta como visto, mas não aparece no Diário."}</p>
      </div>
      <div class="field">
        <span class="field-label">O que achou?</span>
        ${reactionPickerHtml(w.reaction, "watch-reaction")}
      </div>
      <div class="field">
        <span class="field-label">Nota do episódio</span>
        <div class="rating-row">${starsHtml(w.rating, { kind: "watch", label: "Nota do episódio" })}
          <span class="rating-label">${esc(U.formatRatingText(w.rating))}</span></div>
      </div>
      <div class="editor-actions">
        <button type="button" class="btn danger small" data-action="watch-delete">${U.icon("trash", 16)} ${w.active === false ? "Apagar do Diário" : "Desmarcar episódio"}</button>
        ${w.watchedOn ? '<button type="button" class="link-btn" data-action="watch-nodate">tirar a data</button>' : ""}
        <span class="spacer"></span>
        ${ed.fromDiary ? '<button type="button" class="btn small ghost" data-action="watch-open-anime">Abrir anime</button>' : ""}
        <button type="button" class="btn small primary" data-close>Pronto</button>
      </div>
    </div>`;
  if (hadStarFocus) {
    const stars = panel.querySelector(".stars");
    if (stars) stars.focus();
  }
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
  loadTmdbStatus();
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

function tmdbViewHtml() {
  const t = state.tmdb;
  let body;
  if (!t) {
    body = '<p class="loading-line"><span class="spinner"></span> Conferindo…</p>';
  } else if (t.configured) {
    body = `<p class="key-status ok">${U.icon("check", 18)} Chave do TMDB funcionando${t.hint ? ` (${esc(t.hint)})` : ""}.</p>
      <p>Já dá para buscar séries: escolha <strong>Séries</strong> na busca.</p>
      ${t.source === "app" ? '<div class="key-actions"><button type="button" class="btn small danger" data-action="tmdb-delete">Apagar a chave</button></div>'
        : '<p class="field-hint">A chave vem da configuração do servidor (variável de ambiente).</p>'}`;
  } else {
    body = `<p>As séries vêm do <strong>TMDB</strong>, que pede uma chave grátis (uso pessoal):</p>
      <ol>
        <li>Crie uma conta em <strong>themoviedb.org</strong>.</li>
        <li>Abra Configurações → <strong>API</strong> e peça uma chave de uso pessoal.</li>
        <li>Copie a <strong>Chave da API</strong> (ou o Token de leitura) e cole aqui.</li>
      </ol>
      <input class="key-input" id="tmdb-key" type="password" autocomplete="off" spellcheck="false"
        placeholder="Cole a chave aqui" aria-label="Chave do TMDB">
      <div class="key-actions"><button type="button" class="btn primary" data-action="tmdb-save"${state.tmdbSaving ? " disabled" : ""}>
        ${state.tmdbSaving ? "Testando…" : "Salvar chave"}</button></div>
      <p class="field-hint">A chave fica só no servidor de casa e não vai para o GitHub.</p>`;
  }
  return `<div class="grabber" aria-hidden="true"></div>
    <button type="button" class="icon-btn layer-close" data-close aria-label="Fechar">${U.icon("close", 20)}</button>
    <h2 class="menu-title">Séries (TMDB)</h2>
    <div class="key-wrap">${body}
      <button type="button" class="btn ghost block" data-action="menu-back">${U.icon("back", 16)} Voltar</button>
      <p class="field-hint">Este produto usa a API do TMDB, mas não é endossado nem certificado pelo TMDB.</p>
    </div>`;
}

async function loadTmdbStatus() {
  try {
    state.tmdb = await api.tmdbStatus();
  } catch {
    state.tmdb = { configured: false };
  }
  if (!$("#menu").hidden) renderMenu();
}

async function saveTmdbKey() {
  const input = $("#tmdb-key");
  const key = input ? input.value.trim() : "";
  if (!key) {
    toast("Cole a chave do TMDB no campo.", { kind: "error" });
    return;
  }
  state.tmdbSaving = true;
  renderMenu();
  try {
    state.tmdb = await api.tmdbSave(key);
    toast("Chave salva ✓ Já dá para buscar séries.", { kind: "win" });
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
  state.tmdbSaving = false;
  renderMenu();
}

async function deleteTmdbKey() {
  try {
    state.tmdb = await api.tmdbDelete();
    toast("Chave do TMDB apagada.");
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
  renderMenu();
}

function renderMenu() {
  const panel = $("#menu-panel");
  const info = state.serverInfo;
  if (state.menuView === "tmdb") {
    panel.innerHTML = tmdbViewHtml();
    return;
  }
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
      <li><button type="button" class="menu-item" data-action="tmdb">${U.icon("sparkle")}
        <span>Séries (TMDB)<span class="menu-sub">${state.tmdb ? (state.tmdb.configured ? "Chave configurada ✓" : "Falta colar a chave grátis") : "Chave para buscar séries"}</span></span></button></li>
      <li><button type="button" class="menu-item" data-action="sync"${syncing ? " disabled" : ""}>${U.icon("refresh")}
        <span>Atualizar dados<span class="menu-sub">${syncing ? "Atualizando agora…" : "Capas, episódios novos e sinopses (AniList e TMDB)"}</span></span></button></li>
      <li class="menu-sep" role="separator"></li>
      <li><a class="menu-item" href="/api/export" download>${U.icon("download")}
        <span>Exportar backup<span class="menu-sub">Baixa um arquivo .json com a sua lista</span></span></a></li>
      <li><button type="button" class="menu-item" data-action="import">${U.icon("upload")}
        <span>Importar backup<span class="menu-sub">Junta com a lista atual, sem apagar nada</span></span></button></li>
    </ul>
    ${notFound.length ? `<p class="menu-foot">Não encontrei no AniList: ${notFound.map(esc).join(", ")}.</p>` : ""}
    <p class="menu-foot">Maratoma${info ? ` v${esc(info.version)}` : ""} · animes do AniList · séries do TMDB</p>`;
}

async function startSync() {
  try {
    await api.sync();
    state.bannerDismissed = false;
    toast("Atualizando os dados…");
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
    toast("Esse arquivo não é um backup do Maratoma.", { kind: "error" });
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
    if (closer.closest("#editor")) closeLayer("editor");
    else if (closer.closest("#sheet")) closeLayer("sheet");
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
    case "open-show":
      openShow(Number(el.dataset.show));
      break;
    case "add-show":
      el.disabled = true;
      addShow(Number(el.dataset.show), el.dataset.status).finally(() => {
        el.disabled = false;
      });
      break;
    case "media":
      setMedia(el.dataset.media);
      break;
    case "ins-media":
      setInsightCut({ media: el.dataset.media });
      break;
    case "ins-period":
      setInsightCut({ period: el.dataset.period });
      break;
    case "ins-reload":
      state.insights.error = null;
      loadInsights();
      renderList();
      break;
    case "tmdb":
      if ($("#menu").hidden) openMenu("tmdb");
      else {
        state.menuView = "tmdb";
        renderMenu();
      }
      break;
    case "tmdb-save":
      saveTmdbKey();
      break;
    case "tmdb-delete":
      deleteTmdbKey();
      break;
    case "open-relation": {
      const rel = (state.detail?.data?.anime?.relations || []).find((r) => r.id === animeId);
      openDetail(animeId, rel ? relationToAnime(rel) : null);
      break;
    }
    case "plus-one":
      plusOne(Number(el.dataset.id));
      break;
    case "season-tab":
      if (state.detail && (animeId !== state.detail.animeId || state.detail.view !== "main")) {
        if (animeId === state.detail.animeId) {
          state.detail.view = "main";
          renderDetail();
        } else {
          const member = state.detail.franchise?.seasons.find((s) => s.id === animeId) || null;
          openDetail(animeId, member, { franchise: state.detail.franchise });
        }
      }
      break;
    case "extras-tab":
      if (state.detail) {
        state.detail.view = "extras";
        renderDetail();
      }
      break;
    case "open-member": {
      const fr = state.detail?.franchise;
      const member = fr ? fr.seasons.concat(fr.extras).find((m) => m.id === animeId) : null;
      openDetail(animeId, member, { franchise: fr });
      break;
    }
    case "ep":
      onEpisodeTap(Number(el.dataset.ep));
      break;
    case "mark-season":
      markWholeSeason();
      break;
    case "show-watched":
      state.detail.showWatched = true;
      renderDetail();
      break;
    case "ep-more":
      state.detail.epLimit += EP_PAGE;
      renderDetail();
      break;
    case "episodes-reload":
      if (state.detail) loadEpisodes(state.detail.animeId);
      break;
    case "gap-all":
    case "gap-one": {
      const ed = state.editor;
      if (ed && ed.kind === "gap") {
        if (action === "gap-all") {
          const numbers = [...ed.missing, ed.number];
          askWhen({ count: numbers.length, animeId: ed.animeId, replace: true,
            onPick: (watchedOn) => markEpisodes(ed.animeId, numbers, { watchedOn }) });
        } else {
          askMark({ animeId: ed.animeId, number: ed.number, replace: true });
        }
      }
      break;
    }
    case "jf-reaction": {
      const ed = state.editor;
      if (!ed || ed.kind !== "jellyfin") break;
      ed.reaction = ed.reaction === el.dataset.reaction ? null : el.dataset.reaction;
      renderEditor();
      break;
    }
    case "jf-change": {
      const ed = state.editor;
      if (!ed || ed.kind !== "jellyfin") break;
      ed.picking = true;
      renderEditor();
      break;
    }
    case "jf-save":
      saveJellyfin(el.dataset.when);
      break;
    case "jf-later": {
      const ed = state.editor;
      if (ed && ed.kind === "jellyfin") state.jellyfin.snoozed.add(ed.item.id);
      closeLayer("editor");
      break;
    }
    case "jf-dismiss":
      dismissJellyfin();
      break;
    case "mark-reaction": {
      const ed = state.editor;
      if (!ed || ed.kind !== "mark") break;
      ed.reaction = ed.reaction === el.dataset.reaction ? null : el.dataset.reaction;
      renderEditor();
      break;
    }
    case "mark-pick": {
      const ed = state.editor;
      if (!ed || ed.kind !== "mark") break;
      let value = null;
      if (el.dataset.when === "today") value = U.todayStr();
      else if (el.dataset.when === "date") {
        value = $("#mark-date").value;
        if (!value) {
          toast("Escolha o dia no calendário primeiro.", { kind: "error" });
          break;
        }
      }
      closeLayer("editor");
      markEpisodes(ed.animeId, [ed.number], { watchedOn: value, reaction: ed.reaction });
      break;
    }
    case "watch-reaction": {
      const ed = state.editor;
      if (!ed || ed.kind !== "watch") break;
      saveWatch({ reaction: ed.watch.reaction === el.dataset.reaction ? null : el.dataset.reaction });
      break;
    }
    case "when-pick": {
      const ed = state.editor;
      if (!ed || ed.kind !== "when") break;
      let value = null;
      if (el.dataset.when === "today") value = U.todayStr();
      else if (el.dataset.when === "date") {
        value = $("#when-date").value;
        if (!value) {
          toast("Escolha o dia primeiro.", { kind: "error" });
          break;
        }
      }
      ed.picked = true;
      closeLayer("editor");
      ed.onPick(value);
      break;
    }
    case "edit-watch": {
      const item = diaryItem(Number(el.dataset.watch));
      if (item) {
        openWatchEditor({
          watch: item,
          animeId: item.animeId,
          anime: item.anime,
          episodeTitle: item.episodeTitle,
          seasonNumber: item.anime?.seasonNumber,
          fromDiary: true,
        });
      }
      break;
    }
    case "watch-today":
      saveWatch({ watchedOn: U.todayStr() });
      break;
    case "watch-nodate":
      saveWatch({ watchedOn: null });
      break;
    case "watch-delete":
      deleteWatch();
      break;
    case "watch-open-anime": {
      const ed = state.editor;
      if (ed) {
        const target = ed.animeId;
        const seed = ed.anime;
        closeLayerThen("editor", () => openDetail(target, seed));
      }
      break;
    }
    case "diary-more":
      loadDiary({ more: true });
      break;
    case "diary-reload":
      state.diary.error = null;
      loadDiary();
      break;
    case "add":
      el.disabled = true;
      addToList(animeId, el.dataset.status, { seed: searchSeed(animeId) || state.detail?.seed }).finally(() => {
        el.disabled = false;
      });
      break;
    case "set-status":
      if (detailEntry && detailEntry.status !== el.dataset.status) {
        const status = el.dataset.status;
        const entryId = detailEntry.id;
        const go = (extra = {}) => changeEntry(entryId, { status, ...extra }, { silent: true }).then((res) => {
          if (res && !celebrate(res.entry, res.flags || {}, res.undo)) {
            toast(`Movido para ${U.STATUS[res.entry.status].short}`, { action: undoAction(res.undo) });
          }
        });
        const eps = detailEntry.anime.episodes;
        const left = eps ? eps - (detailEntry.progress || 0) : 0;
        if (status === "completed" && left > 1) {
          askWhen({ count: left, animeId: detailEntry.animeId, onPick: (watchedOn) => go({ watchedOn }) });
        } else {
          go();
        }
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
    const save = (extra = {}) => changeEntry(entry.id, { progress: value, ...extra }, { silent: true }).then((res) => {
      if (res && !celebrate(res.entry, res.flags || {}, res.undo)) toast(`✓ Agora no ep ${res.entry.progress}`, { action: undoAction(res.undo) });
    });
    if (value - entry.progress > 1) {
      askWhen({ count: value - entry.progress, animeId: entry.animeId, onPick: (watchedOn) => save({ watchedOn }) });
    } else {
      save();
    }
  });
  panel.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.matches(".stepper-input")) event.target.blur();
  });

  $("#menu-panel").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.target.matches("#tmdb-key")) {
      event.preventDefault();
      saveTmdbKey();
    }
  });

  const editorPanel = $("#editor-panel");
  setupStars(editorPanel);
  editorPanel.addEventListener("change", (event) => {
    const ed0 = state.editor;
    if (ed0 && ed0.kind === "jellyfin" && event.target.matches("#jf-anime, #jf-episode")) {
      if (event.target.id === "jf-anime") ed0.animeId = Number(event.target.value) || null;
      else ed0.episode = Math.max(1, parseInt(event.target.value, 10) || 1);
      renderEditor();
      return;
    }
    if (!event.target.matches("#watch-date")) return;
    const ed = state.editor;
    const value = event.target.value || null;
    if (!ed || ed.kind !== "watch" || value === (ed.watch.watchedOn || null)) return;
    if (value && value > U.todayStr()) {
      toast("A data não pode ser no futuro.", { kind: "error" });
      renderEditor();
      return;
    }
    saveWatch({ watchedOn: value });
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
    if (location.hash === "#jellyfin") {
      history.replaceState(history.state, "", `#${U.TABS.find((t) => t.key === state.tab)?.hash || U.TABS[0].hash}`);
      checkJellyfin({ force: true });
      return;
    }
    const tab = tabFromHash();
    if (tab && tab !== state.tab) setTab(tab);
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (state.loaded) loadLibrary();
    checkJellyfin();
    if (state.diary.loaded) invalidateDiary();
    else invalidateInsights();
  });
  window.addEventListener("resize", U.debounce(() => {
    if (state.tab === "stats" && state.insights.data && !$("#list-view").hidden) renderInsights();
  }, 150));

  // Link do aviso do Telegram: .../#jellyfin abre o pop-up de avaliar.
  const fromJellyfinLink = location.hash === "#jellyfin";
  if (!tabFromHash()) history.replaceState(history.state, "", `#${U.TABS[0].hash}`);
  renderList();
  loadLibrary();
  // Espera a lista carregar (o pop-up usa os nomes dela) e depois confere o Jellyfin a cada minuto.
  setTimeout(() => checkJellyfin({ force: fromJellyfinLink }), 1200);
  setInterval(() => {
    if (document.visibilityState === "visible") checkJellyfin();
  }, 60000);
}

init();
