// Utilidades de texto, formatação e ícones do Maratoma.

export const STATUS = {
  watching: { label: "Assistindo", short: "Assistindo", color: "var(--orange)", icon: "play" },
  planning: { label: "Na fila", short: "Na fila", color: "var(--blue)", icon: "clock" },
  completed: { label: "Assistido", short: "Assistidos", color: "var(--green)", icon: "check" },
  paused: { label: "Pausado", short: "Pausado", color: "var(--text-2)", icon: "pause" },
  dropped: { label: "Abandonado", short: "Abandonados", color: "var(--danger)", icon: "x" },
};

// Status que dá para escolher na tela do anime.
export const STATUS_TABS = [
  { key: "watching", label: "Assistindo", hash: "assistindo" },
  { key: "planning", label: "Na fila", hash: "fila" },
  { key: "completed", label: "Assistidos", hash: "assistidos" },
];

// Abas do topo: as três listas, o Diário (episódios com data), os abandonados e as Estatísticas.
export const TABS = [
  ...STATUS_TABS.map((t) => ({ ...t, color: STATUS[t.key].color })),
  { key: "diary", label: "Diário", hash: "diario", color: "var(--text)" },
  { key: "dropped", label: "Abandonados", hash: "abandonados", color: STATUS.dropped.color },
  { key: "stats", label: "Estatísticas", hash: "estatisticas", color: "var(--purple)" },
];

// "T2 E10" (ou só "E10" quando não sabemos a temporada).
export function episodeCode(seasonNumber, episode) {
  return seasonNumber ? `T${seasonNumber} E${episode}` : `E${episode}`;
}

// Datas "AAAA-MM-DD" no fuso do aparelho.
export function todayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function parseDay(value) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(value || "");
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : null;
}

const shortDayFmt = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "short" });
const shortDayYearFmt = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "short", year: "numeric" });
const monthFmt = new Intl.DateTimeFormat("pt-BR", { month: "long", year: "numeric" });

// "05 dez" (ou "05 dez 2025" se for de outro ano)
export function formatDay(value, { year = "auto" } = {}) {
  const d = parseDay(value);
  if (!d) return "";
  const withYear = year === true || (year === "auto" && d.getFullYear() !== new Date().getFullYear());
  return (withYear ? shortDayYearFmt : shortDayFmt).format(d).replace(/\./g, "").replace(/ de /g, " ");
}

// "Dezembro de 2026"
export function monthLabel(value) {
  const d = parseDay(value);
  if (!d) return "";
  const text = monthFmt.format(d);
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const FORMATS = {
  TV: "Série",
  TV_SHORT: "Série curta",
  MOVIE: "Filme",
  SPECIAL: "Especial",
  OVA: "OVA",
  ONA: "ONA (web)",
  MUSIC: "Clipe",
};

const AIRING = {
  FINISHED: "Finalizado",
  RELEASING: "Em lançamento",
  NOT_YET_RELEASED: "Ainda não lançado",
  CANCELLED: "Cancelado",
  HIATUS: "Em hiato",
};

const SEASONS = { WINTER: "Inverno", SPRING: "Primavera", SUMMER: "Verão", FALL: "Outono" };

const GENRES = {
  Action: "Ação",
  Adventure: "Aventura",
  Comedy: "Comédia",
  Drama: "Drama",
  Ecchi: "Ecchi",
  Fantasy: "Fantasia",
  Horror: "Terror",
  "Mahou Shoujo": "Garota mágica",
  Mecha: "Mecha",
  Music: "Música",
  Mystery: "Mistério",
  Psychological: "Psicológico",
  Romance: "Romance",
  "Sci-Fi": "Ficção científica",
  "Slice of Life": "Cotidiano",
  Sports: "Esportes",
  Supernatural: "Sobrenatural",
  Thriller: "Suspense",
};

export const RELATIONS = {
  PREQUEL: "Anterior",
  SEQUEL: "Continuação",
  PARENT: "História principal",
  SIDE_STORY: "História paralela",
  SPIN_OFF: "Spin-off",
  ALTERNATIVE: "Versão alternativa",
  SUMMARY: "Resumo",
  SPECIALS: "Especiais",
};

// Animes (AniList) ou séries (TMDB). Cada temporada de série é um "anime" com mediaType "tv".
export const MEDIA = {
  anime: { label: "Animes", one: "anime", source: "AniList" },
  tv: { label: "Séries", one: "série", source: "TMDB" },
};
// Comentário rápido do episódio, do melhor para o pior (as chaves batem com store.REACTIONS).
export const REACTIONS = [
  { key: "cinema", emoji: "🎬", label: "ABSOLUTE CINEMA" },
  { key: "valeu", emoji: "🔥", label: "Valeu cada minuto" },
  { key: "cumpriu", emoji: "👍", label: "Cumpriu seu papel" },
  { key: "desejar", emoji: "😕", label: "Deixou a desejar" },
  { key: "perdi", emoji: "🗑️", label: "Perdi meu tempo" },
];
export const reactionOf = (key) => REACTIONS.find((r) => r.key === key) || null;
export const reactionText = (key) => {
  const r = reactionOf(key);
  return r ? `${r.emoji} ${r.label}` : "";
};

export const isTv = (item) => !!item && item.mediaType === "tv";

export const formatLabel = (f) => FORMATS[f] || f || "";
export const airingLabel = (s) => AIRING[s] || "";
export const seasonLabel = (s) => SEASONS[s] || "";
export const genreLabel = (g) => GENRES[g] || g;

export function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// Cor segura para usar em style="" (só aceita #rgb/#rrggbb).
export function safeColor(color, fallbackSeed = "") {
  if (typeof color === "string" && /^#[0-9a-f]{3}([0-9a-f]{3})?$/i.test(color)) return color;
  let hash = 0;
  for (const ch of String(fallbackSeed)) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return `hsl(${hash % 360} 35% 38%)`;
}

// 82.6 -> "82,6"
export const decimal = (n) => String(n ?? 0).replace(".", ",");

export function plural(n, singular, pluralForm) {
  return `${n} ${n === 1 ? singular : pluralForm}`;
}

export function displayTitle(anime, lang = "english") {
  const t = (anime && anime.title) || {};
  // Séries: english = nome em português, romaji = inglês (a opção Inglês/Romaji é só para anime).
  if (isTv(anime)) return t.english || t.romaji || t.native || "Sem título";
  const primary = lang === "romaji" ? t.romaji || t.english : t.english || t.romaji;
  return primary || t.native || "Sem título";
}

export function secondaryTitle(anime, lang = "english") {
  const t = (anime && anime.title) || {};
  const main = displayTitle(anime, lang);
  if (isTv(anime)) {
    const other = [t.romaji, t.native].find((x) => x && x.toLowerCase() !== main.toLowerCase());
    return other || "";
  }
  const other = lang === "romaji" ? t.english : t.romaji;
  if (other && other.toLowerCase() !== main.toLowerCase()) return other;
  return t.native && t.native !== main ? t.native : "";
}

// Minutos -> "45 min", "~1h30", "~9h"
export function formatMinutes(total) {
  if (!total || total <= 0) return "";
  if (total < 60) return `${Math.round(total)} min`;
  if (total >= 180) return `~${Math.round(total / 60)}h`;
  let h = Math.floor(total / 60);
  let m = Math.round((total % 60) / 15) * 15;
  if (m === 60) {
    h += 1;
    m = 0;
  }
  return m ? `~${h}h${String(m).padStart(2, "0")}` : `~${h}h`;
}

export function totalMinutes(anime) {
  if (!anime || !anime.episodes || !anime.duration) return 0;
  return anime.episodes * anime.duration;
}

export function remainingMinutes(entry) {
  const a = entry.anime || {};
  if (!a.episodes || !a.duration) return 0;
  return Math.max(0, a.episodes - (entry.progress || 0)) * a.duration;
}

export function formatStars(rating) {
  if (!rating) return "";
  const full = Math.floor(rating);
  return "★".repeat(full) + (rating - full >= 0.5 ? "½" : "");
}

export function formatRatingText(rating) {
  if (!rating) return "sem nota";
  const n = String(rating).replace(".", ",");
  return `${n} ${rating === 1 ? "estrela" : "estrelas"}`;
}

const dayFmt = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "short" });
const dayYearFmt = new Intl.DateTimeFormat("pt-BR", { day: "2-digit", month: "short", year: "numeric" });
const timeFmt = new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit" });

export function formatWhen(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const now = new Date();
  const startOfDay = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diffDays = Math.round((startOfDay(now) - startOfDay(d)) / 86400000);
  if (diffDays === 0) return `hoje, ${timeFmt.format(d)}`;
  if (diffDays === 1) return `ontem, ${timeFmt.format(d)}`;
  const text = d.getFullYear() === now.getFullYear() ? dayFmt.format(d) : dayYearFmt.format(d);
  return text.replace(/\./g, "");
}

export function debounce(fn, ms) {
  let timer = null;
  const wrapped = (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
  wrapped.cancel = () => clearTimeout(timer);
  return wrapped;
}

export const prefersReducedMotion = () =>
  window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// Ícones (SVG simples, traço = currentColor)
const PATHS = {
  search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>',
  more: '<circle cx="5" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.6" fill="currentColor" stroke="none"/>',
  close: '<path d="M6 6l12 12M18 6L6 18"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  minus: '<path d="M5 12h14"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  play: '<path d="M8 5.5v13l10.5-6.5z" fill="currentColor" stroke-linejoin="round"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  pause: '<path d="M9 6v12M15 6v12"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  external: '<path d="M14 5h5v5M19 5l-8 8"/><path d="M18 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h4"/>',
  trash: '<path d="M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12"/>',
  phone: '<rect x="7" y="3" width="10" height="18" rx="2"/><path d="M11 17.5h2"/>',
  refresh: '<path d="M19 12a7 7 0 1 1-2.05-4.95"/><path d="M19 4.5V9h-4.5"/>',
  download: '<path d="M12 4v11M7.5 10.5L12 15l4.5-4.5M5 19h14"/>',
  upload: '<path d="M12 15V4M7.5 8.5L12 4l4.5 4.5M5 19h14"/>',
  text: '<path d="M5 7V5h14v2M12 5v14M9 19h6"/>',
  info: '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5M12 8h.01"/>',
  copy: '<rect x="9" y="9" width="10" height="10" rx="2"/><path d="M5 15V6a1 1 0 0 1 1-1h9"/>',
  sparkle: '<path d="M12 4l1.8 4.6L18.5 10l-4.7 1.6L12 16l-1.8-4.4L5.5 10l4.7-1.4z" fill="currentColor" stroke="none"/>',
  calendar: '<rect x="4" y="5.5" width="16" height="14.5" rx="2"/><path d="M4 10h16M8.5 3.5v4M15.5 3.5v4"/>',
  circle: '<circle cx="12" cy="12" r="8.5"/>',
  checkCircle: '<circle cx="12" cy="12" r="9" fill="currentColor" stroke="none"/><path d="M7.8 12.3l2.9 2.9 5.5-5.6" stroke="#10151a" stroke-width="2.3"/>',
  chart: '<path d="M5 20V11M12 20V5M19 20v-6"/>',
  checkAll: '<path d="M3 12.5l4 4L15 8.5"/><path d="M11.5 15.5l1 1L21 8"/>',
};

export function icon(name, size = 20, extraClass = "") {
  const body = PATHS[name] || "";
  return `<svg class="icon ${extraClass}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`;
}

export const STAR_PATH =
  "M12 2.6l2.9 6.1 6.6.8-4.9 4.6 1.3 6.6L12 17.4l-5.9 3.3 1.3-6.6-4.9-4.6 6.6-.8z";
