// Cliente da API local do Maratoma (mesmo endereço do site).

export class ApiError extends Error {
  constructor(message, status = 0, data = null) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

async function request(method, url, body, { signal } = {}) {
  const options = { method, headers: { Accept: "application/json" }, signal };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(url, options);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    throw new ApiError("Não consegui falar com o servidor. A janela do Maratoma está aberta no PC?", 0);
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    throw new ApiError((data && data.error) || `Erro ${response.status}`, response.status, data);
  }
  return data;
}

export const api = {
  library: () => request("GET", "/api/library"),
  anime: (id) => request("GET", `/api/anime/${id}`),
  search: (q, type, signal) =>
    request("GET", `/api/search?q=${encodeURIComponent(q)}&type=${type === "tv" ? "tv" : "anime"}`, undefined, { signal }),
  openShow: (showId) => request("POST", `/api/tv/${showId}/open`, {}),
  tmdbStatus: () => request("GET", "/api/settings/tmdb"),
  tmdbSave: (key) => request("POST", "/api/settings/tmdb", { key }),
  tmdbDelete: () => request("DELETE", "/api/settings/tmdb"),
  add: (animeId, status, extra = {}) => request("POST", "/api/entries", { animeId, status, ...extra }),
  update: (entryId, patch) => request("PATCH", `/api/entries/${entryId}`, patch),
  remove: (entryId) => request("DELETE", `/api/entries/${entryId}`),
  sync: () => request("POST", "/api/sync", { force: true }),
  serverInfo: () => request("GET", "/api/server-info"),
  importBackup: (payload) => request("POST", "/api/import", payload),
  episodes: (animeId) => request("GET", `/api/anime/${animeId}/episodes`),
  franchise: (animeId) => request("GET", `/api/anime/${animeId}/franchise`),
  markWatches: (animeId, episodes, watchedOn, reaction = null) =>
    request("POST", `/api/anime/${animeId}/watches`, { episodes, watchedOn, ...(reaction ? { reaction } : {}) }),
  editWatch: (watchId, patch) => request("PATCH", `/api/watches/${watchId}`, patch),
  deleteWatch: (watchId) => request("DELETE", `/api/watches/${watchId}`),
  diary: (offset = 0) => request("GET", `/api/diary?offset=${offset}`),
  stats: (media, period) =>
    request("GET", `/api/stats?media=${encodeURIComponent(media)}&period=${encodeURIComponent(period)}`),
  undo: (token) => request("POST", "/api/undo", { token }),
  // Jellyfin (beta): o que você terminou de assistir e ainda não avaliou.
  jellyfinPending: () => request("GET", "/api/jellyfin/pending"),
  jellyfinRate: (id, body) => request("POST", `/api/jellyfin/pending/${id}`, { action: "rate", ...body }),
  jellyfinDismiss: (id) => request("POST", `/api/jellyfin/pending/${id}`, { action: "dismiss" }),
};
