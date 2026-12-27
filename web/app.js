"use strict";

// 基本DOMヘルパおよび状態管理
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const names = {
  en: "English",
  ja: "日本語",
  "zh-CN": "简体中文",
  "zh-TW": "繁體中文",
  ru: "Русский",
  es: "Español",
  "pt-BR": "Português (Brasil)",
  de: "Deutsch",
  ko: "한국어",
};

let state = null;
let strings = {};
let games = [];
let currentGame = null;
let images = [];
let visibleImages = [];
let shown = 0;
let selected = new Set();
let selectMode = false;
let lastSelectedIndex = -1;
let libraryFilter = "all";
let favoriteFirst = false;
let shotDensity = "medium";
const collapsedDays = new Set();

let viewerIndex = 0;
let zoom = 1;
let actualSize = false;
let panX = 0;
let panY = 0;
let drag = null;
let viewerInfoOpen = false;
let viewerPreloads = [];

let modalAction = null;
let jobRevision = -1;
let jobPromise = null;
let bootstrapStarted = false;
let pendingLanguage = false;
let pendingLibrarySync = false;
let metadataQueued = false;
let showHiddenGames = false;
let detailRequest = 0;
let detailRevision = -1;

let memories = [];
let memoryIndex = 0;
let memoryTimer = null;
let memorySpeed = 5000;
let memoryRequest = 0;
let memoryFrame = 0;
let memoryPreload = null;

let updatePollTimer = null;
let updatePolling = false;
let updateLastSignature = "";
let updateDismissed = "";
let updatePollStartedAt = 0;

let gameCollator = null;
let gameCollatorLanguage = "";

const artMemory = new Map();
const cards = new Map();
const shotNodes = new Map();
const UPDATE_TERMINAL = new Set(["quiet", "current", "empty", "error", "available", "updated", "source_build", "idle"]);

const api = () => window.pywebview.api;
const sleepUi = ms => new Promise(resolve => setTimeout(resolve, ms));
const icon = id => `<svg><use href="#${id}"/></svg>`;

const t = (key, vars = {}) => {
  let value = strings[key] || key;
  Object.entries(vars).forEach(([k, v]) => {
    value = value.replaceAll(`{${k}}`, v);
  });
  return value;
};

// バイト数を人間が読みやすい表記へ変換
function _humanSize(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value < 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  for (let i = 0; i < units.length; i++) {
    if (size < 1024 || i === units.length - 1) {
      return i === 0 ? `${Math.round(size)} B` : `${size.toFixed(1)} ${units[i]}`;
    }
    size /= 1024;
  }
  return "0 B";
}

// タイムアウト付きPythonブリッジ呼び出し
async function bridge(method, ...args) {
  let timer;
  try {
    return await Promise.race([
      api()[method](...args),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error("bridge_timeout")), 12000);
      }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

// ローカル設定の読み書き（Python側API未提供時フォールバック付き）
function readLocalPref(key, fallback) {
  try {
    const raw = localStorage.getItem(`sssm.${key}`);
    return raw == null ? fallback : JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function writeLocalPref(key, value) {
  try {
    localStorage.setItem(`sssm.${key}`, JSON.stringify(value));
  } catch {}
}

function toast(message, error = false) {
  const n = document.createElement("div");
  n.className = "toast" + (error ? " error" : "");
  n.textContent = message;
  $("#toasts").append(n);
  setTimeout(() => n.remove(), 3200);
}

// 起動失敗フォールバック画面
function bootFailure() {
  const splash = $("#splash");
  if (!splash) return;
  splash.classList.remove("hidden", "fade");
  const p = splash.querySelector("p");
  if (p) p.textContent = t("startup_error");
  $("#startup-actions")?.classList.remove("hidden");
}

if (window.SSSMBoot?.strings) {
  strings = window.SSSMBoot.strings;
}

const bootTimer = setTimeout(() => {
  if (!bootstrapStarted) bootFailure();
}, 15000);

window.addEventListener("error", () => {
  if (window.pywebview?.api?.ui_event) api().ui_event("js_error");
  if (!state) bootFailure();
});

window.addEventListener("unhandledrejection", () => {
  if (window.pywebview?.api?.ui_event) api().ui_event("js_error");
  if (!state) bootFailure();
});

// プライバシー・表示用ヘルパ
function isHidden(game) {
  return Boolean(game.hidden || (state?.hidden_appids || []).includes(game.appid));
}

function displayName(game) {
  return state?.streamer_mode && game.source === "manual" ? t("manual_folder_private") : game.name;
}

function displayPath(path, kind) {
  if (!state?.streamer_mode) return path;
  if (kind === "data") return ".\\data";
  if (kind === "cache") return ".\\data\\cache";
  return t(kind === "steam" ? "steam_folder_private" : "manual_folder_private");
}

// 多言語文字列とラベルの適用
function updateAriaLabels() {
  const mappings = [
    ["select-btn", "select"],
    ["open-folder", "open_folder"],
    ["delete-selected", "delete_title"],
    ["settings-btn", "settings"],
    ["detail-back", "back_to_library"],
    ["sort", "sort_games"],
    ["language", "language"],
    ["shot-sort", "sort_recent"],
    ["viewer-zoom-in", "zoom_in"],
    ["viewer-zoom-out", "zoom_out"],
    ["viewer-info-toggle", "image_info"],
    ["viewer-prev", "previous"],
    ["viewer-next", "next"],
    ["viewer-close", "close_view"],
  ];
  for (const [id, key] of mappings) {
    const el = $("#" + id);
    if (el) el.title = el.ariaLabel = t(key);
  }
  for (const home of $$("#home-btn, .section-home")) {
    home.title = home.ariaLabel = t("back_to_library");
  }
  if ($("#memories-btn")) {
    $("#memories-btn").title = $("#memories-btn").ariaLabel = t("memories");
  }
  if ($("#memory-close")) {
    $("#memory-close").ariaLabel = t("close_view");
  }
  if ($("#memory-speed")) {
    $("#memory-speed").ariaLabel = t("memory_speed");
    $$("#memory-speed button").forEach((b, i) => {
      const label = t(["speed_slow", "speed_normal", "speed_fast"][i]);
      b.title = b.ariaLabel = label;
      const active = Number(b.dataset.speed) === memorySpeed;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    });
  }
  updateViewerZoomUi();
}

function applyI18n() {
  if (!state) return;
  document.documentElement.lang = state.language;
  $$("[data-i18n]").forEach(n => {
    n.textContent = t(n.dataset.i18n);
  });
  $$("[data-i18n-placeholder]").forEach(n => {
    n.placeholder = t(n.dataset.i18nPlaceholder);
  });
  renderSummary();
  if (currentGame) renderDetailHeader();
  updateAriaLabels();
}

async function loadLocale(lang) {
  const r = await api().get_locale(lang);
  if (!r.ok) return;
  strings = r.strings;
  state.language = r.language;
  applyI18n();
  document.title = "SSSM";
  stopMemories();
  if (memories.length) showMemory();
  if (currentGame) {
    renderShots(true);
    renderDetailHeader();
    if (!$("#viewer").classList.contains("hidden")) updateViewer();
  }
  renderGames();
}

function populateLanguages() {
  for (const id of ["language", "settings-language"]) {
    const e = $("#" + id);
    if (!e) continue;
    e.innerHTML = "";
    state.locales.forEach(code => e.add(new Option((id === "language" ? "◉ " : "") + names[code], code)));
    e.value = state.language;
  }
}

function applyTheme(theme) {
  state.theme = theme;
  const light = theme === "light" || (theme === "system" && matchMedia("(prefers-color-scheme:light)").matches);
  document.body.classList.toggle("light", light);
  if ($("#theme")) $("#theme").value = theme;
}

function applyShotDensity(density) {
  shotDensity = ["small", "medium", "large"].includes(density) ? density : "medium";
  document.body.dataset.shotDensity = shotDensity;
  $$("#shot-density button").forEach(b => {
    const active = b.dataset.density === shotDensity;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  });
}

function applyFavoriteFirst(enabled) {
  favoriteFirst = Boolean(enabled);
  if ($("#favorite-first")) $("#favorite-first").checked = favoriteFirst;
}

function applyLibraryFilter(filter) {
  libraryFilter = ["all", "favorites", "steam", "manual", "unavailable"].includes(filter) ? filter : "all";
  $$("#library-filter button").forEach(b => {
    const active = b.dataset.filter === libraryFilter;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  });
}

async function setShotDensity(density) {
  applyShotDensity(density);
  writeLocalPref("shot_density", shotDensity);
  if (state) state.shot_density = shotDensity;
  const fn = window.pywebview?.api?.set_shot_density;
  if (typeof fn === "function") {
    try { await bridge("set_shot_density", shotDensity); } catch {}
  }
}

async function setFavoriteFirst(enabled) {
  applyFavoriteFirst(enabled);
  writeLocalPref("favorite_first", favoriteFirst);
  if (state) state.favorite_first = favoriteFirst;
  renderGames();
  const fn = window.pywebview?.api?.set_favorite_first;
  if (typeof fn === "function") {
    try { await bridge("set_favorite_first", favoriteFirst); } catch {}
  }
}

function renderSummary() {
  if (!state) return;
  const visible = games.filter(g => showHiddenGames || !isHidden(g));
  $("#library-summary").textContent = t("library_summary", {
    games: visible.length,
    shots: visible.reduce((sum, g) => sum + g.count, 0),
  });
}

// ゲーム一覧のソート・絞り込み・遅延画像読み込み
const artObserver = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue;
    artObserver.unobserve(entry.target);
    const art = entry.target;
    const key = art.dataset.artKey;
    const appid = art.dataset.appid;
    const show = src => {
      if (!src || !art.isConnected || art.dataset.artKey !== key) return;
      let image = art.querySelector("img");
      if (!image) {
        image = new Image();
        image.alt = "";
        image.onerror = () => {
          image.remove();
          if (window.pywebview?.api?.ui_event) api().ui_event("image_error");
        };
        art.append(image);
      }
      image.src = src;
    };
    if (artMemory.has(key)) {
      show(artMemory.get(key));
      continue;
    }
    bridge("get_artwork", appid, key).then(r => {
      if (r.image) {
        artMemory.set(key, r.image);
        if (artMemory.size > 200) artMemory.delete(artMemory.keys().next().value);
        show(r.image);
      }
    }).catch(() => {});
  }
}, { rootMargin: "300px" });

function sortGames(list, nameOf = g => g.name) {
  const language = state?.language || "en";
  const sort = $("#sort").value;
  if (!gameCollator || gameCollatorLanguage !== language) {
    gameCollator = new Intl.Collator(language, { numeric: true, sensitivity: "base" });
    gameCollatorLanguage = language;
  }
  return list.sort((a, b) => {
    if (favoriteFirst && Boolean(a.favorite) !== Boolean(b.favorite)) {
      return a.favorite ? -1 : 1;
    }
    const primary = sort === "count" ? b.count - a.count : sort === "latest" ? b.latest - a.latest : 0;
    return primary || gameCollator.compare(nameOf(a), nameOf(b)) || gameCollator.compare(a.appid, b.appid);
  });
}

function filteredGames() {
  const term = $("#search").value.trim().toLocaleLowerCase();
  return sortGames(
    games.filter(g => {
      if (!showHiddenGames && isHidden(g)) return false;
      if (libraryFilter === "favorites" && !g.favorite) return false;
      if (libraryFilter === "steam" && g.source !== "steam") return false;
      if (libraryFilter === "manual" && g.source !== "manual") return false;
      if (libraryFilter === "unavailable" && !(g.source === "steam" && g.unavailable)) return false;
      return displayName(g).toLocaleLowerCase().includes(term);
    }),
    displayName,
  );
}

function renderGames() {
  const grid = $("#games-grid");
  const ordered = filteredGames();
  const visible = new Set(ordered.map(g => g.appid));
  const current = new Set(games.filter(g => showHiddenGames || !isHidden(g)).map(g => g.appid));

  for (const [id, card] of cards) {
    if (!current.has(id)) {
      artObserver.unobserve(card.querySelector(".game-art"));
      card.remove();
      cards.delete(id);
    }
  }

  for (const game of games) {
    if (isHidden(game) && !showHiddenGames) continue;
    let card = cards.get(game.appid);
    if (!card) {
      card = document.createElement("article");
      card.className = "game-card";
      card.tabIndex = 0;
      card.dataset.appid = game.appid;
      card.innerHTML = `<div class="game-art"><div class="placeholder" aria-hidden="true"><span class="placeholder-badge">${icon("i-image-off")}</span></div><button class="favorite" type="button">${icon("i-star")}</button></div><div class="game-info"><div class="game-title"></div><div class="game-meta"><span></span><span></span></div></div>`;
      const id = game.appid;
      card.onclick = () => {
        const g = games.find(x => x.appid === id);
        if (g) openDetail(g);
      };
      card.onkeydown = e => {
        if (e.key === "Enter" && e.target === card) card.click();
      };
      card.querySelector(".favorite").onclick = async e => {
        e.stopPropagation();
        const r = await bridge("toggle_favorite", id);
        if (r.ok) {
          games.find(g => g.appid === id).favorite = r.favorite;
          renderGames();
        }
      };
      if (game.source === "steam") {
        const menu = document.createElement("details");
        menu.className = "game-menu";
        menu.innerHTML = '<summary>…</summary><button type="button" class="button secondary"></button>';
        menu.onclick = e => e.stopPropagation();
        menu.querySelector("button").onclick = () => {
          menu.open = false;
          void setHidden(id, true);
        };
        card.append(menu);
      }
      cards.set(id, card);
      grid.append(card);
    }

    card.classList.toggle("hidden", !visible.has(game.appid));
    card.title = displayName(game);

    let badge = card.querySelector(".hidden-badge");
    if (isHidden(game)) {
      if (!badge) {
        badge = document.createElement("small");
        badge.className = "hidden-badge";
        card.querySelector(".game-info").append(badge);
      }
      badge.textContent = t("hidden_badge");
    } else {
      badge?.remove();
    }

    let delisted = card.querySelector(".delisted-badge");
    if (game.source === "steam" && game.unavailable) {
      if (!delisted) {
        delisted = document.createElement("span");
        delisted.className = "delisted-badge";
        card.querySelector(".game-art").append(delisted);
      }
      delisted.textContent = t("delisted_badge");
    } else {
      delisted?.remove();
    }

    const title = card.querySelector(".game-title");
    if (title.textContent !== displayName(game)) title.textContent = displayName(game);
    if (card.querySelector(".game-menu")) {
      card.querySelector("summary").ariaLabel = t("game_options");
      card.querySelector(".game-menu button").textContent = t("hide_game");
    }
    const meta = card.querySelector(".game-meta");
    meta.children[0].textContent = t("screenshot_count", { count: game.count });
    meta.children[1].textContent = game.size;

    const fav = card.querySelector(".favorite");
    fav.classList.toggle("active", Boolean(game.favorite));
    fav.ariaLabel = t("favorite");

    const art = card.querySelector(".game-art");
    if (art.dataset.artKey !== (game.artwork_key || "")) {
      artObserver.unobserve(art);
      art.dataset.artKey = game.artwork_key || "";
      art.dataset.appid = game.appid;
      if (game.artwork_key) {
        artObserver.observe(art);
      } else {
        art.querySelector("img")?.remove();
      }
    }
  }

  // 並び順が変化したカードだけを移動し、既存ノード・画像を再利用する
  ordered.forEach((game, index) => {
    const card = cards.get(game.appid);
    if (grid.children[index] !== card) {
      grid.insertBefore(card, grid.children[index] || null);
    }
  });

  const empty = $("#library-empty");
  empty.classList.toggle("hidden", visible.size > 0);
  if (!visible.size) {
    const searching = Boolean($("#search").value.trim()) || libraryFilter !== "all";
    const noSteam = !state.steam_path && !state.manual_folders.length;
    $("#empty-title").textContent = searching ? t("no_results") : noSteam ? t("steam_not_found") : t("no_games");
    $("#empty-body").textContent = searching ? t("try_search") : noSteam ? t("steam_not_found_body") : t("no_games_body");
    const actions = $("#empty-actions");
    actions.innerHTML = "";
    if (noSteam && !searching) {
      const b = document.createElement("button");
      b.className = "button primary";
      b.innerHTML = icon("i-folder") + `<span>${t("choose_steam")}</span>`;
      b.onclick = chooseSteam;
      actions.append(b);
    }
  }
}

// スナップショット同期とリアルタイムPushイベント受信
function applySnapshot(r) {
  if (state && r.hidden_appids) state.hidden_appids = r.hidden_appids;
  if ($("#live-status")) $("#live-status").textContent = t(r.live_status || "live_starting");
  if (!r.games) return;
  const previous = new Map(games.map(g => [g.appid, g]));
  const first = games.length === 0;
  if (!first && r.games.some(g => !previous.has(g.appid) && g.source === "steam")) {
    metadataQueued = true;
  }
  games = r.games;
  jobRevision = r.revision;
  state.accounts = r.accounts || state.accounts;
  state.selected_account = r.selected_account ?? state.selected_account;
  state.steam_path = r.steam_path ?? state.steam_path;
  renderGames();
  renderSummary();
  renderAccounts();
  if (currentGame) {
    const updated = games.find(g => g.appid === currentGame.appid);
    if (!updated || (isHidden(updated) && !showHiddenGames)) {
      closeViewer();
      closeDetail();
      return;
    }
    currentGame = updated;
    renderDetailHeader();
    if (updated.shot_revision !== detailRevision) void syncDetail();
  }
  if ($("#hidden-list")) renderHidden();
}

async function handleLibraryChangedEvent() {
  if (!state) return;
  if (jobPromise) {
    pendingLibrarySync = true;
    return;
  }
  try {
    const r = await bridge("operation_status", jobRevision);
    applySnapshot(r);
    if (metadataQueued && !r.status?.running && !jobPromise) {
      metadataQueued = false;
      void refreshMetadata(true);
    }
  } catch {}
}

function handleThumbnailReadyEvent(payload) {
  const appid = String(payload.appid || "");
  const filename = payload.filename;
  const thumbUri = payload.thumb_uri;
  if (!currentGame || currentGame.appid !== appid || !filename || !thumbUri) return;
  const target = images.find(s => s.filename === filename);
  if (target) target.thumb_uri = thumbUri;
  const visTarget = visibleImages.find(s => s.filename === filename);
  if (visTarget) visTarget.thumb_uri = thumbUri;
  const node = shotNodes.get(filename);
  const img = node?.querySelector("img");
  if (img && img.getAttribute("src") !== thumbUri) {
    img.src = thumbUri;
  }
}

window.sssmOnEvent = payload => {
  if (!payload || typeof payload !== "object") return;
  if (payload.type === "library_changed") {
    void handleLibraryChangedEvent(payload);
  } else if (payload.type === "thumbnail_ready") {
    handleThumbnailReadyEvent(payload);
  }
};

// 詳細ビュー：ソート・フィルタ・折りたたみ・範囲選択・ホバー操作
function sortedShots(list) {
  const oldest = $("#shot-sort").value === "oldest";
  return [...list].sort((a, b) => (oldest ? 1 : -1) * (a.timestamp - b.timestamp) || a.filename.localeCompare(b.filename));
}

function dayIsoKey(shot) {
  const d = new Date(shot.timestamp * 1000);
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function computeVisibleShots() {
  const term = ($("#shot-filter")?.value || "").trim().toLocaleLowerCase();
  if (!term) {
    visibleImages = images;
    return;
  }
  visibleImages = images.filter(shot =>
    shot.filename.toLocaleLowerCase().includes(term) || dayIsoKey(shot).includes(term),
  );
}

function renderDetailHeader() {
  if (!currentGame) return;
  $("#detail-name").textContent = displayName(currentGame);
  $("#detail-meta").textContent = t("screenshot_count", { count: images.length }) + ` · ${currentGame.size}`;
}

async function copyShot(filename) {
  if (!currentGame) return;
  try {
    const r = await bridge("copy_image", currentGame.appid, filename);
    toast(t(r.ok ? "copied" : "copy_failed"), !r.ok);
  } catch {
    toast(t("copy_failed"), true);
  }
}

async function revealShot(filename) {
  if (!currentGame) return;
  const fn = window.pywebview?.api?.reveal_image;
  if (typeof fn !== "function") {
    toast(t("reveal_failed"), true);
    return;
  }
  try {
    const r = await bridge("reveal_image", currentGame.appid, filename);
    if (!r?.ok) toast(t("reveal_failed"), true);
  } catch {
    toast(t("reveal_failed"), true);
  }
}

function handleShotClick(indexInVisible, shot, node, event) {
  if (!selectMode) {
    openViewer(indexInVisible);
    return;
  }
  if (event.shiftKey && lastSelectedIndex >= 0 && lastSelectedIndex < visibleImages.length) {
    const from = Math.min(lastSelectedIndex, indexInVisible);
    const to = Math.max(lastSelectedIndex, indexInVisible);
    const mark = !selected.has(shot.filename);
    for (let k = from; k <= to; k++) {
      const targetName = visibleImages[k].filename;
      if (mark) selected.add(targetName);
      else selected.delete(targetName);
      const targetNode = shotNodes.get(targetName);
      if (targetNode) {
        targetNode.classList.toggle("selected", mark);
        const check = targetNode.querySelector(".shot-check");
        if (check) check.style.display = mark ? "grid" : "none";
      }
    }
    lastSelectedIndex = indexInVisible;
    updateSelection();
    return;
  }
  toggleSelected(shot.filename, node);
  lastSelectedIndex = indexInVisible;
}

function renderShots(reset = false) {
  const grid = $("#shots-grid");
  if (reset) {
    computeVisibleShots();
    grid.replaceChildren();
    shown = 0;
  }
  const empty = $("#shots-empty");
  empty.classList.toggle("hidden", visibleImages.length > 0);
  if (!visibleImages.length) {
    const filteredOut = images.length > 0 && Boolean($("#shot-filter")?.value.trim());
    empty.querySelector("h2").textContent = t(filteredOut ? "no_matching_shots" : "no_screenshots");
    empty.querySelector("p").textContent = t(filteredOut ? "try_search" : "no_screenshots_body");
  }

  const end = Math.min(shown + 120, visibleImages.length);
  for (let i = shown; i < end; i++) {
    const shot = visibleImages[i];
    const day = dayIsoKey(shot);
    let group = grid.lastElementChild;
    if (!group || group.dataset.day !== day) {
      group = document.createElement("section");
      group.className = "date-group" + (collapsedDays.has(day) ? " collapsed" : "");
      group.dataset.day = day;
      const heading = document.createElement("h2");
      heading.tabIndex = 0;
      heading.setAttribute("role", "button");
      heading.setAttribute("aria-expanded", String(!collapsedDays.has(day)));
      heading.setAttribute("aria-label", t("toggle_date_group"));
      const labelSpan = document.createElement("span");
      labelSpan.textContent = new Intl.DateTimeFormat(state.language, { dateStyle: "long" }).format(new Date(shot.timestamp * 1000));
      const toggleSpan = document.createElement("span");
      toggleSpan.className = "date-group-toggle";
      toggleSpan.innerHTML = icon("i-chevron");
      heading.append(labelSpan, toggleSpan);
      const toggleCollapse = () => {
        const nextCollapsed = !group.classList.contains("collapsed");
        group.classList.toggle("collapsed", nextCollapsed);
        heading.setAttribute("aria-expanded", String(!nextCollapsed));
        if (nextCollapsed) collapsedDays.add(day);
        else collapsedDays.delete(day);
      };
      heading.onclick = toggleCollapse;
      heading.onkeydown = e => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          toggleCollapse();
        }
      };
      const inner = document.createElement("div");
      inner.className = "shots-grid day-shots";
      group.append(heading, inner);
      grid.append(group);
    }

    let node = shotNodes.get(shot.filename);
    if (!node) {
      node = document.createElement("div");
      node.className = "shot";
      node.dataset.filename = shot.filename;
      const img = new Image();
      img.loading = "lazy";
      img.alt = shot.filename;
      const quick = document.createElement("div");
      quick.className = "shot-quick";
      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "shot-quick-btn";
      copyBtn.innerHTML = icon("i-copy");
      copyBtn.onclick = e => {
        e.stopPropagation();
        void copyShot(shot.filename);
      };
      const revealBtn = document.createElement("button");
      revealBtn.type = "button";
      revealBtn.className = "shot-quick-btn";
      revealBtn.innerHTML = icon("i-locate");
      revealBtn.onclick = e => {
        e.stopPropagation();
        void revealShot(shot.filename);
      };
      quick.append(copyBtn, revealBtn);
      node.append(img, quick);
      shotNodes.set(shot.filename, node);
    }

    const quickBtns = node.querySelectorAll(".shot-quick-btn");
    if (quickBtns[0]) quickBtns[0].title = quickBtns[0].ariaLabel = t("copy");
    if (quickBtns[1]) quickBtns[1].title = quickBtns[1].ariaLabel = t("reveal_in_explorer");

    const img = node.querySelector("img");
    const uri = shot.thumb_uri || shot.uri;
    if (img.getAttribute("src") !== uri) img.src = uri;
    node.dataset.index = String(i);
    node.classList.toggle("selected", selected.has(shot.filename));

    let check = node.querySelector(".shot-check");
    if (selectMode && !check) {
      check = document.createElement("span");
      check.className = "shot-check";
      check.innerHTML = icon("i-check");
      node.append(check);
    }
    if (check) check.style.display = selectMode && selected.has(shot.filename) ? "grid" : "none";
    node.onclick = event => handleShotClick(i, shot, node, event);
    group.lastElementChild.append(node);
  }
  shown = end;
}

function toggleSelected(filename, item) {
  if (selected.has(filename)) selected.delete(filename);
  else selected.add(filename);
  item.classList.toggle("selected", selected.has(filename));
  const c = item.querySelector(".shot-check");
  if (c) c.style.display = selected.has(filename) ? "grid" : "none";
  updateSelection();
}

function updateSelection() {
  $("#detail-view").classList.toggle("selecting", selectMode);
  $("#select-btn").classList.toggle("active", selectMode);
  $("#select-all-btn").classList.toggle("hidden", !selectMode);
  $("#clear-selection-btn").classList.toggle("hidden", !selectMode);
  $("#delete-selected").classList.toggle("hidden", !selectMode);
  $("#delete-selected span").textContent = t("delete_selected", { count: selected.size });
}

function toggleSelect() {
  selectMode = !selectMode;
  selected.clear();
  lastSelectedIndex = -1;
  renderShots(true);
  updateSelection();
}

function selectAllShots() {
  if (!selectMode) return;
  visibleImages.forEach(s => selected.add(s.filename));
  renderShots(true);
  updateSelection();
}

function clearShotSelection() {
  selected.clear();
  lastSelectedIndex = -1;
  renderShots(true);
  updateSelection();
}

async function openDetail(game) {
  if (isHidden(game) && !showHiddenGames) return;
  currentGame = game;
  selected.clear();
  selectMode = false;
  lastSelectedIndex = -1;
  collapsedDays.clear();
  if ($("#shot-filter")) $("#shot-filter").value = "";
  shotNodes.clear();
  detailRevision = -1;
  $("#detail-view").classList.remove("hidden");
  $("#library-view").classList.add("hidden");
  $("#shots-scroll").scrollTop = 0;
  await syncDetail(true);
}

function closeDetail() {
  $("#detail-view").classList.add("hidden");
  $("#library-view").classList.remove("hidden");
  currentGame = null;
}

async function syncDetail(initial = false) {
  if (!currentGame) return;
  const id = currentGame.appid;
  const request = ++detailRequest;
  const scroll = $("#shots-scroll");
  const top = scroll.scrollTop;
  const anchor = top > 0
    ? [...$("#shots-grid").querySelectorAll(".shot")].find(n => n.getBoundingClientRect().bottom > scroll.getBoundingClientRect().top)
    : null;
  const anchorTop = anchor?.getBoundingClientRect().top;
  const currentFile = visibleImages[viewerIndex]?.filename;
  try {
    const r = await bridge("list_screenshots", id);
    if (request !== detailRequest || currentGame?.appid !== id || !r.ok) return;
    const limit = Math.max(120, shown);
    images = sortedShots(r.images);
    const filenames = new Set(images.map(s => s.filename));
    for (const name of selected) if (!filenames.has(name)) selected.delete(name);
    for (const [name, node] of shotNodes) {
      if (!filenames.has(name)) {
        node.remove();
        shotNodes.delete(name);
      }
    }
    if (r.removed || !r.game) {
      games = games.filter(g => g.appid !== id);
      renderGames();
      renderSummary();
      closeViewer();
      closeDetail();
      return;
    }
    if (r.game) {
      currentGame = r.game;
      const n = games.findIndex(g => g.appid === id);
      if (n >= 0) games[n] = r.game;
      detailRevision = r.game.shot_revision;
      renderGames();
      renderSummary();
    }
    renderShots(true);
    while (shown < Math.min(limit, visibleImages.length)) renderShots();
    if (anchor?.isConnected && anchorTop != null) {
      scroll.scrollTop = top + anchor.getBoundingClientRect().top - anchorTop;
    } else if (!initial) {
      scroll.scrollTop = top;
    }
    viewerIndex = Math.max(0, visibleImages.findIndex(s => s.filename === currentFile));
    lastSelectedIndex = -1;
    if (!$("#viewer").classList.contains("hidden")) updateViewer();
    renderDetailHeader();
    updateSelection();
  } catch {
    toast(t("load_failed"), true);
  }
}

// ライトボックスビューア：ズーム・パン・プリロード・情報パネル
function openViewer(index) {
  viewerIndex = Math.max(0, Math.min(index, visibleImages.length - 1));
  resetTransform();
  updateViewer();
  $("#viewer").classList.remove("hidden");
}

function closeViewer() {
  $("#viewer").classList.add("hidden");
  viewerInfoOpen = false;
  $("#viewer-details")?.classList.add("hidden");
  $("#viewer-info-toggle")?.classList.remove("active");
  resetTransform();
}

function preloadViewerNeighbors() {
  if (visibleImages.length < 2) {
    viewerPreloads = [];
    return;
  }
  const prev = visibleImages[(viewerIndex - 1 + visibleImages.length) % visibleImages.length];
  const next = visibleImages[(viewerIndex + 1) % visibleImages.length];
  viewerPreloads = [prev, next].map(shot => {
    const pre = new Image();
    pre.src = shot.uri;
    return pre;
  });
}

function renderViewerMetadata(shot) {
  if (!shot) return;
  const img = $("#viewer-image");
  const resolution = img.naturalWidth && img.naturalHeight ? `${img.naturalWidth} × ${img.naturalHeight}` : "—";
  const sizeText = shot.size != null ? _humanSize(shot.size) : "—";
  const capturedText = new Date(shot.timestamp * 1000).toLocaleString(state.language);
  const parts = [
    `${viewerIndex + 1} / ${visibleImages.length}`,
    resolution !== "—" ? resolution : null,
    sizeText !== "—" ? sizeText : null,
    capturedText,
    state.streamer_mode ? null : shot.filename,
  ].filter(Boolean);
  $("#viewer-info").textContent = parts.join("  ·  ");

  const details = $("#viewer-details");
  if (details) {
    const rows = [
      [t("resolution"), resolution],
      [t("file_size"), sizeText],
      [t("captured_at"), capturedText],
      [t("filename"), state.streamer_mode ? "••••••" : shot.filename],
    ];
    details.replaceChildren();
    for (const [label, val] of rows) {
      const row = document.createElement("div");
      row.className = "viewer-details-row";
      const sm = document.createElement("small");
      sm.textContent = label;
      const st = document.createElement("strong");
      st.textContent = val;
      row.append(sm, st);
      details.append(row);
    }
  }
}

function updateViewer() {
  if (!visibleImages.length) {
    closeViewer();
    return;
  }
  viewerIndex = Math.max(0, Math.min(viewerIndex, visibleImages.length - 1));
  const shot = visibleImages[viewerIndex];
  const img = $("#viewer-image");
  img.onload = () => renderViewerMetadata(shot);
  img.src = shot.uri;
  renderViewerMetadata(shot);
  preloadViewerNeighbors();
}

function moveViewer(delta) {
  if (!visibleImages.length) return;
  viewerIndex = (viewerIndex + delta + visibleImages.length) % visibleImages.length;
  resetTransform();
  updateViewer();
}

function jumpViewer(index) {
  if (!visibleImages.length) return;
  viewerIndex = Math.max(0, Math.min(index, visibleImages.length - 1));
  resetTransform();
  updateViewer();
}

function isFitState() {
  return !actualSize && Math.abs(zoom - 1) < 0.01;
}

function updateViewerZoomUi() {
  const label = $("#viewer-zoom-label");
  if (label) label.textContent = `${Math.round(zoom * 100)}%`;
  const fitBtn = $("#viewer-zoom-fit");
  if (fitBtn) {
    fitBtn.textContent = t(isFitState() ? "zoom_100" : "zoom_fit");
    fitBtn.classList.toggle("active", !isFitState());
  }
}

function resetTransform() {
  zoom = 1;
  actualSize = false;
  panX = 0;
  panY = 0;
  transformViewer();
}

function toggleActualOrFit() {
  if (isFitState()) {
    actualSize = true;
    zoom = 1;
    panX = 0;
    panY = 0;
    transformViewer();
  } else {
    resetTransform();
  }
}

function stepZoom(delta) {
  actualSize = false;
  zoom = Math.max(0.25, Math.min(6, Number((zoom + delta).toFixed(2))));
  if (Math.abs(zoom - 1) < 0.05) {
    zoom = 1;
    panX = 0;
    panY = 0;
  }
  transformViewer();
}

function toggleViewerDetails() {
  viewerInfoOpen = !viewerInfoOpen;
  $("#viewer-details")?.classList.toggle("hidden", !viewerInfoOpen);
  $("#viewer-info-toggle")?.classList.toggle("active", viewerInfoOpen);
}

function transformViewer() {
  const stage = $("#viewer-stage");
  const img = $("#viewer-image");
  if (stage) {
    stage.classList.toggle("actual-size", actualSize);
    stage.classList.toggle("pannable", actualSize || zoom > 1);
  }
  if (img) {
    img.style.transform = `translate(calc(-50% + ${panX}px), calc(-50% + ${panY}px)) scale(${zoom})`;
  }
  updateViewerZoomUi();
}

// 思い出スライドショー
function stopMemories() {
  if (memoryTimer) clearInterval(memoryTimer);
  memoryTimer = null;
  if ($("#memory-play")) $("#memory-play").textContent = t("play");
}

function showMemory() {
  const shot = memories[memoryIndex];
  if (!shot) return;
  const frame = ++memoryFrame;
  const preloaded = memoryPreload?.src === shot.uri ? memoryPreload : new Image();
  const show = () => {
    if (frame !== memoryFrame || $("#memories-view").classList.contains("hidden")) return;
    $("#memory-image").src = shot.uri;
    $("#memory-month").textContent = new Intl.DateTimeFormat(state.language, { year: "numeric", month: "long" }).format(new Date(shot.timestamp * 1000));
    $("#memory-caption").textContent =
      (games.find(g => g.appid === shot.appid)?.name || shot.name) +
      " · " +
      new Intl.DateTimeFormat(state.language, { dateStyle: "long" }).format(new Date(shot.timestamp * 1000));
    $("#memory-count").textContent = `${memoryIndex + 1} / ${memories.length}`;
    memoryPreload = new Image();
    memoryPreload.src = memories[(memoryIndex + 1) % memories.length].uri;
  };
  preloaded.onload = show;
  preloaded.onerror = () => {
    if (frame === memoryFrame) $("#memory-caption").textContent = t("load_failed");
  };
  if (preloaded.src !== shot.uri) preloaded.src = shot.uri;
  if (preloaded.complete && preloaded.naturalWidth) show();
}

async function openMemories() {
  const request = ++memoryRequest;
  stopMemories();
  $("#memories-view").classList.remove("hidden");
  $("#memory-caption").textContent = t("memories_loading");
  try {
    const r = await bridge("get_memories");
    if (request !== memoryRequest) return;
    memories = (r.images || []).filter(s => !(state.hidden_appids || []).includes(s.appid));
    memoryIndex = 0;
    $("#memory-empty").classList.toggle("hidden", memories.length > 0);
    $("#memory-image").classList.toggle("hidden", !memories.length);
    for (const b of $$("#memory-controls button")) b.disabled = !memories.length;
    if (memories.length) {
      showMemory();
    } else {
      $("#memory-caption").textContent = "";
      $("#memory-count").textContent = "";
    }
  } catch {
    toast(t("load_failed"), true);
  }
}

function closeMemories() {
  stopMemories();
  memoryRequest++;
  memoryFrame++;
  memoryPreload = null;
  $("#memories-view").classList.add("hidden");
  $("#memory-image").removeAttribute("src");
  $("#memory-month").textContent = "";
  memories = [];
}

// モーダル・削除・設定UI
function confirmAction(title, body, action, danger = t("confirm")) {
  $("#modal-title").textContent = title;
  $("#modal-body").textContent = body;
  $("#modal-confirm").textContent = danger;
  modalAction = action;
  $("#modal").classList.remove("hidden");
}

function closeModal() {
  $("#modal").classList.add("hidden");
  modalAction = null;
}

function requestDelete(files) {
  if (!files.length || !currentGame) return;
  confirmAction(
    t("delete_title"),
    t("delete_body", { count: files.length }),
    async () => {
      const r = await api().delete_images(currentGame.appid, files);
      if (r.ok) {
        const gone = new Set(files);
        images = images.filter(i => !gone.has(i.filename));
        for (const f of files) {
          selected.delete(f);
          shotNodes.get(f)?.remove();
          shotNodes.delete(f);
        }
        renderShots(true);
        renderDetailHeader();
        updateSelection();
        toast(t("moved_recycle", { count: r.deleted }));
        if (r.removed || images.length === 0) {
          const removedId = currentGame.appid;
          games = games.filter(g => g.appid !== removedId);
          renderGames();
          renderSummary();
          closeViewer();
          closeDetail();
        } else {
          if (currentGame) {
            currentGame.count = images.length;
            const idx = games.findIndex(g => g.appid === currentGame.appid);
            if (idx >= 0) games[idx].count = images.length;
            renderGames();
            renderSummary();
          }
          if (!$("#viewer").classList.contains("hidden")) {
            viewerIndex = Math.min(viewerIndex, Math.max(0, visibleImages.length - 1));
            updateViewer();
          }
        }
      } else {
        toast(t("delete_failed"), true);
      }
    },
    t("move_recycle"),
  );
}

async function setHidden(appid, hidden) {
  const r = await bridge("set_game_hidden", appid, hidden);
  if (!r.ok) {
    toast(t("operation_error"), true);
    return;
  }
  state.hidden_appids = r.hidden_appids;
  for (const g of games) g.hidden = r.hidden_appids.includes(g.appid);
  if (currentGame && isHidden(currentGame)) {
    detailRequest++;
    closeViewer();
    closeDetail();
  }
  closeMemories();
  renderGames();
  renderSummary();
  renderHidden();
  toast(t(hidden ? "game_hidden" : "game_restored"));
}

function renderHidden() {
  const list = $("#hidden-list");
  if (!list) return;
  list.replaceChildren();
  const ids = state?.hidden_appids || [];
  if (!ids.length) {
    list.textContent = t("hidden_empty");
    return;
  }
  for (const id of ids) {
    const row = document.createElement("div");
    row.className = "folder-item";
    const name = document.createElement("span");
    name.textContent = games.find(g => g.appid === id)?.name || "AppID " + id;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button secondary";
    button.textContent = t("restore_game");
    button.onclick = () => void setHidden(id, false);
    row.append(name, button);
    list.append(row);
  }
}

function renderAccounts() {
  const select = $("#account");
  if (!select) return;
  select.replaceChildren();
  if (!state.accounts.length) {
    select.add(new Option(t("not_detected"), ""));
  } else {
    state.accounts.forEach((a, i) =>
      select.add(new Option(state.streamer_mode ? `${t("steam_user")} ${i + 1}` : `${a.name} · ${a.id}`, a.id)),
    );
  }
  select.value = state.selected_account || "";
}

function renderFolders() {
  const e = $("#manual-folders");
  if (!e) return;
  e.innerHTML = "";
  if (!state.manual_folders.length) {
    const p = document.createElement("p");
    p.className = "muted";
    p.textContent = t("no_manual_folders");
    e.append(p);
  }
  state.manual_folders.forEach(folder => {
    const row = document.createElement("div");
    row.className = "folder-item";
    const code = document.createElement("code");
    code.textContent = state.streamer_mode ? displayPath(folder, "manual") : folder;
    const b = document.createElement("button");
    b.type = "button";
    b.className = "icon-button";
    b.innerHTML = icon("i-close");
    b.onclick = async () => {
      const r = await api().remove_screenshot_folder(folder);
      if (r.ok) {
        state.manual_folders = r.folders;
        renderFolders();
        await scan();
      }
    };
    row.append(code, b);
    e.append(row);
  });
}

function renderCache(cache) {
  if (!cache) return;
  state.cache = cache;
  $("#cache-size").textContent = cache.size;
  $("#cache-thumbs").textContent = cache.artwork || 0;
  $("#cache-meta").textContent = cache.metadata;
  $("#cache-updated").textContent = cache.updated ? new Date(cache.updated).toLocaleString(state.language) : t("never");
  $("#cache-path").textContent = ".\\data\\cache";
  $("#cache-path").title = displayPath(cache.path || "", "cache");
  if ($("#cache-details")) {
    $("#cache-details").textContent =
      `${t("files")}: ${cache.files || 0} · ${t("artwork")}: ${cache.artwork || 0} · ${t("webview_data")}: ${cache.webview || "0 B"}\n` +
      Object.entries(cache.languages || {})
        .map(([language, size]) => `${names[language]}: ${size}`)
        .join(" · ");
  }
}

function renderSettings() {
  populateLanguages();
  applyTheme(state.theme);
  $("#data-path").textContent = displayPath(state.data_path, "data");
  $("#version").textContent = state.version;
  if ($("#about-version")) {
    $("#about-version").textContent = (state.version.includes("-beta.") ? "SSSM Public Beta " : "SSSM ") + state.version;
  }
  $("#steam-path").textContent = state.steam_path ? displayPath(state.steam_path, "steam") : t("not_detected");
  if ($("#streamer-mode")) $("#streamer-mode").checked = Boolean(state.streamer_mode);
  renderAccounts();
  renderFolders();
  renderCache(state.cache);
  renderHidden();
}

function openSettings() {
  $("#settings").classList.remove("hidden");
  renderSettings();
}

function closeSettings() {
  $("#settings").classList.add("hidden");
}

async function chooseSteam() {
  const r = await api().choose_steam_folder();
  if (r.ok && !r.cancelled) {
    state = await api().get_initial_state();
    populateLanguages();
    renderSettings();
    await scan(true);
  } else if (!r.ok) {
    toast(t("invalid_steam_folder"), true);
  }
}

// 進捗表示およびバックグラウンドジョブ制御（tests/progress_ui.cjs がここから抽出・実行する）
function setBusy(value) {
  for (const button of $$(".clear-cache,#refresh-thumbs,#refresh-meta,#refresh-art,#rescan-btn,#account,#redetect-steam,#choose-steam,#add-folder,#cache-delete,#force-art")) {
    button.disabled = value;
  }
  $("#progress-cancel").disabled = false;
}

function formatDuration(value) {
  const seconds = Math.max(0, Math.ceil(value));
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return minutes
    ? rest
      ? t("duration_minutes_seconds", { minutes, seconds: rest })
      : t("duration_minutes", { minutes })
    : t("duration_seconds", { seconds });
}

function showProgress(s) {
  $("#progress").classList.remove("hidden");
  $("#progress-label").textContent = t(s.phase);
  if (
    $("#progress").classList.contains("background-job") &&
    ["metadata", "artwork"].includes(s.operation) &&
    !["rate_limited", "retry_wait"].includes(s.phase)
  ) {
    $("#progress-label").textContent = t(s.initial ? "first_prepare" : "background_update");
  }
  $("#progress-count").textContent = s.total ? `${s.completed} / ${s.total} · ${s.percent ?? 0}%` : "…";
  $("#progress-fill").style.width = (s.percent ?? 0) + "%";
  $("#progress-counts").textContent =
    t("counts", { success: s.success || 0, failed: s.failed || 0, cached: s.cached || 0, fallback: s.fallback || 0 }) +
    (s.screenshots != null ? " · " + t("screenshot_count", { count: s.screenshots }) : "");
  $("#progress-eta").textContent = s.total > 0 ? (s.eta == null ? t("calculating") : t("remaining", { time: formatDuration(s.eta) })) : "";
  $("#progress-note").textContent = s.phase === "rate_limited" ? t("rate_limit_body") : s.phase === "retry_wait" ? t("retry_body") : "";
  if (["rate_limited", "retry_wait"].includes(s.phase)) {
    $("#progress-eta").textContent = t("resume_in", { seconds: s.wait_seconds || 0 });
  }
}

async function runJob(operation, force = false, background = false, quiet = false) {
  if (jobPromise) return jobPromise;
  $("#progress").classList.toggle("background-job", background);
  setBusy(true);
  if (!quiet) showProgress({ phase: operation.startsWith("clear") ? "clear" : operation, completed: 0, total: 0 });
  jobPromise = (async () => {
    try {
      const begin = await bridge("begin_operation", operation, state.language, force);
      if (!begin.ok) throw new Error("operation_failed");
      let lastProgress = Date.now();
      let signature = "";
      while (true) {
        const r = await bridge("operation_status", jobRevision);
        applySnapshot(r);
        if (
          r.status.warning ||
          r.status.error ||
          ["rate_limited", "retry_wait"].includes(r.status.phase) ||
          (operation === "metadata" && r.status.completed > (r.status.cached || 0))
        ) {
          quiet = false;
        }
        if (!quiet) showProgress(r.status);
        const sig = JSON.stringify([r.status.phase, r.status.completed, r.revision, r.status.screenshots]);
        if (sig !== signature) {
          signature = sig;
          lastProgress = Date.now();
        }
        if (!r.status.running) {
          $("#progress-cancel").disabled = true;
          const resultText = r.status.offline
            ? t("offline")
            : r.status.issue === "rate_limited"
            ? t("rate_limit_exhausted")
            : r.status.issue || r.status.error
            ? t("operation_error")
            : r.status.cancelled
            ? t("cancelled")
            : t("processed", { count: r.status.completed });
          $("#progress-label").textContent = resultText;
          $("#progress-eta").textContent = "";
          $("#progress-note").textContent = "";
          if (r.status.warning) toast(t(r.status.warning), true);
          else if (!quiet && (operation !== "scan" || r.status.error || r.status.issue)) toast(resultText, Boolean(r.status.error || r.status.issue));
          void bridge("get_initial_state").then(s => renderCache(s.cache)).catch(() => {});
          return r.status;
        }
        if (["rate_limited", "retry_wait", "request_wait"].includes(r.status.phase)) lastProgress = Date.now();
        if (Date.now() - lastProgress > 90000) {
          await bridge("cancel_refresh");
          $("#progress-eta").textContent = t("operation_error");
          toast(t("operation_error"), true);
          return { error: "stalled" };
        }
        await sleepUi(450);
      }
    } catch {
      void bridge("cancel_refresh").catch(() => {});
      $("#progress-eta").textContent = t("operation_error");
      toast(t("operation_error"), true);
      return { error: "bridge" };
    } finally {
      if (!quiet) await sleepUi(1500);
      $("#progress").classList.add("hidden");
      setBusy(false);
      jobPromise = null;
      if (pendingLibrarySync) {
        pendingLibrarySync = false;
        void handleLibraryChangedEvent();
      } else if (metadataQueued) {
        metadataQueued = false;
        void refreshMetadata(true);
      }
    }
  })();
  return jobPromise;
}

// 主要操作ハンドラ
async function scan(showToast = false) {
  const r = await runJob("scan", false, !showToast, !showToast && Boolean(state.cached_library));
  if (!r?.error && !r?.cancelled) {
    if (showToast) toast(t("scan_complete", { count: games.length }));
    // finally側の自動起動と重複してキャンセル再起動しないようフラグをクリアし未実行時のみ起動する
    metadataQueued = false;
    if (!jobPromise) void refreshMetadata(true);
  }
}

async function refreshMetadata(silent = false) {
  if (jobPromise) {
    pendingLanguage = true;
    await bridge("cancel_refresh");
    return;
  }
  do {
    pendingLanguage = false;
    await runJob("metadata", !silent, silent, silent && Boolean(state.cached_library));
  } while (pendingLanguage);
}

async function changeLanguage(language) {
  const r = await bridge("set_language", language);
  if (!r.ok) return;
  await loadLocale(language);
  renderSettings();
  populateLanguages();
  applySnapshot(await bridge("operation_status", -1));
  toast(t("language_changed"));
  if (jobPromise) {
    pendingLanguage = true;
    await bridge("cancel_refresh");
    await jobPromise;
  }
  await refreshMetadata(true);
}

async function refreshThumbnails() {
  await runJob("thumbnails");
  if (currentGame) await openDetail(currentGame);
}

function clearCache(kind) {
  const map = { metadata: "metadata", thumbnails: "thumbnails", all: "all", current: "current", artwork: "artwork" };
  confirmAction(
    t("clear_cache_title"),
    t("clear_cache_body") + " " + t("cache_safe") + (kind === "all" ? " " + t("webview_restart") : ""),
    async () => {
      const result = await runJob("clear_" + map[kind]);
      artMemory.clear();
      if (!result?.error && !result?.cancelled) {
        toast(t("cache_cleared"));
        if (kind === "thumbnails" || kind === "all") await refreshThumbnails();
        await refreshMetadata(true);
      }
    },
    t("clear"),
  );
}

// 更新確認制御（終端状態で即ポーリング停止しアイドル負荷ゼロを維持）
function stopUpdatePoll() {
  if (updatePollTimer) {
    clearInterval(updatePollTimer);
    updatePollTimer = null;
  }
}

async function pollUpdateOnce() {
  if (updatePolling) return;
  updatePolling = true;
  const check = $("#check-updates");
  const statusEl = $("#update-status");
  const notification = $("#update-notice");
  const labels = {
    checking: "update_checking",
    current: "update_current",
    empty: "update_empty",
    error: "update_error",
    downloading: "update_downloading",
    updated: "update_complete",
  };
  try {
    const result = await bridge("update_status");
    const signature = JSON.stringify([result, state?.language]);
    if (updateLastSignature !== signature) {
      updateLastSignature = signature;
      if (check) check.disabled = ["checking", "downloading"].includes(result.status);
      if (statusEl && result.manual && labels[result.status]) {
        statusEl.textContent = t(labels[result.status]);
      }
      if (result.status === "available" && result.version !== updateDismissed) {
        notification.dataset.version = result.version;
        notification.querySelector("strong").textContent = t("update_available", { version: result.version });
        notification.classList.remove("hidden");
        if (statusEl) statusEl.textContent = "";
      }
      if (result.status === "error" && result.manual) toast(t("update_error"), true);
      if (result.status === "updated" && result.manual) toast(t("update_complete"));
    }
    if (UPDATE_TERMINAL.has(result.status) || Date.now() - updatePollStartedAt > 120000) {
      stopUpdatePoll();
      if (check) check.disabled = false;
    }
  } catch {
    stopUpdatePoll();
  } finally {
    updatePolling = false;
  }
}

function startUpdatePoll() {
  updatePollStartedAt = Date.now();
  if (!updatePollTimer) {
    updatePollTimer = setInterval(() => void pollUpdateOnce(), 500);
  }
  void pollUpdateOnce();
}

async function startUpdateCheck(manual) {
  updateLastSignature = "";
  if (manual) updateDismissed = "";
  try {
    await bridge("check_updates", manual);
    startUpdatePoll();
  } catch {}
}

// 全UIイベントのバインド
function bind() {
  $("#startup-retry").onclick = () => location.reload();
  $("#startup-logs").onclick = () => bridge("open_logs_folder").catch(() => {});
  $("#startup-data").onclick = () => bridge("open_data_folder").catch(() => {});
  $("#startup-settings").onclick = () => {
    if (state) {
      $("#splash").classList.add("hidden");
      openSettings();
    }
  };
  $("#startup-exit").onclick = () => bridge("quit_app").catch(() => window.close());

  $("#search").oninput = renderGames;
  $("#sort").value = "name";
  $("#sort").onchange = renderGames;
  $("#rescan-btn").onclick = () => void scan(true);

  $$("#library-filter button").forEach(btn => {
    btn.onclick = () => {
      applyLibraryFilter(btn.dataset.filter);
      renderGames();
    };
  });
  $("#favorite-first").onchange = e => void setFavoriteFirst(e.target.checked);

  const goHome = () => {
    detailRequest++;
    closeViewer();
    closeSettings();
    closeMemories();
    closeDetail();
    $("#library-view").scrollTo({ top: 0, behavior: "smooth" });
  };
  $("#home-btn").onclick = goHome;
  $$(".section-home").forEach(btn => {
    btn.onclick = goHome;
  });

  $("#memories-btn").onclick = openMemories;
  $("#memory-close").onclick = closeMemories;
  $$("#memory-speed button").forEach(button => {
    button.onclick = () => {
      const playing = Boolean(memoryTimer);
      stopMemories();
      memorySpeed = Number(button.dataset.speed);
      updateAriaLabels();
      if (playing) $("#memory-play").click();
    };
  });
  $("#memory-image").onerror = () => {
    $("#memory-caption").textContent = t("load_failed");
  };
  const moveMemory = delta => {
    if (memories.length) {
      memoryIndex = (memoryIndex + delta + memories.length) % memories.length;
      showMemory();
    }
  };
  $("#memory-prev").onclick = () => moveMemory(-1);
  $("#memory-next").onclick = () => moveMemory(1);
  $("#memory-play").onclick = () => {
    if (memoryTimer) {
      stopMemories();
    } else if (memories.length) {
      $("#memory-play").textContent = t("pause");
      memoryTimer = setInterval(() => moveMemory(1), memorySpeed);
    }
  };
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) stopMemories();
  });
  document.addEventListener(
    "keydown",
    e => {
      if (
        !$("#memories-view").classList.contains("hidden") &&
        !/INPUT|TEXTAREA|SELECT/.test(e.target.tagName) &&
        ["Escape", "ArrowLeft", "ArrowRight", " "].includes(e.key)
      ) {
        e.preventDefault();
        e.stopImmediatePropagation();
        if (e.key === "Escape") closeMemories();
        else if (e.key === "ArrowLeft") moveMemory(-1);
        else if (e.key === "ArrowRight") moveMemory(1);
        else $("#memory-play").click();
      }
    },
    true,
  );

  $("#detail-back").onclick = closeDetail;
  $("#shot-filter").oninput = () => {
    // 絞り込みで表示インデックスが変わるため範囲選択の起点をリセットする
    lastSelectedIndex = -1;
    renderShots(true);
    $("#shots-scroll").scrollTop = 0;
  };
  $("#shot-sort").onchange = () => {
    // 並び順変更で表示インデックスが変わるため範囲選択の起点をリセットする
    lastSelectedIndex = -1;
    images = sortedShots(images);
    renderShots(true);
    $("#shots-scroll").scrollTop = 0;
  };
  $$("#shot-density button").forEach(btn => {
    btn.onclick = () => void setShotDensity(btn.dataset.density);
  });
  $("#select-btn").onclick = toggleSelect;
  $("#select-all-btn").onclick = selectAllShots;
  $("#clear-selection-btn").onclick = clearShotSelection;
  $("#delete-selected").onclick = () => requestDelete([...selected]);
  $("#open-folder").onclick = () => api().open_folder(currentGame.appid);

  $("#viewer-close").onclick = closeViewer;
  $("#viewer-prev").onclick = () => moveViewer(-1);
  $("#viewer-next").onclick = () => moveViewer(1);
  $("#viewer-zoom-in").onclick = () => stepZoom(0.25);
  $("#viewer-zoom-out").onclick = () => stepZoom(-0.25);
  $("#viewer-zoom-fit").onclick = toggleActualOrFit;
  $("#viewer-info-toggle").onclick = toggleViewerDetails;
  $("#viewer-copy").onclick = () => {
    const shot = visibleImages[viewerIndex];
    if (shot) void copyShot(shot.filename);
  };
  $("#viewer-reveal").onclick = () => {
    const shot = visibleImages[viewerIndex];
    if (shot) void revealShot(shot.filename);
  };
  $("#viewer-open").onclick = () => {
    const shot = visibleImages[viewerIndex];
    if (shot) api().open_image(currentGame.appid, shot.filename);
  };
  $("#viewer-delete").onclick = () => {
    const shot = visibleImages[viewerIndex];
    if (shot) requestDelete([shot.filename]);
  };
  $("#viewer-stage").onwheel = e => {
    e.preventDefault();
    stepZoom(e.deltaY < 0 ? 0.2 : -0.2);
  };
  $("#viewer-stage").ondblclick = () => {
    if (isFitState()) {
      actualSize = false;
      zoom = 2;
      panX = 0;
      panY = 0;
      transformViewer();
    } else {
      resetTransform();
    }
  };
  $("#viewer-stage").onmousedown = e => {
    if (!actualSize && zoom <= 1) return;
    drag = { x: e.clientX - panX, y: e.clientY - panY };
  };
  window.onmousemove = e => {
    if (drag) {
      panX = e.clientX - drag.x;
      panY = e.clientY - drag.y;
      transformViewer();
    }
  };
  window.onmouseup = () => {
    drag = null;
  };

  $("#settings-btn").onclick = openSettings;
  $("#settings-close").onclick = closeSettings;
  $(".settings-backdrop").onclick = closeSettings;
  $("#language").onchange = e => void changeLanguage(e.target.value);
  $("#settings-language").onchange = e => void changeLanguage(e.target.value);
  $("#theme").onchange = async e => {
    const r = await api().set_theme(e.target.value);
    if (r.ok) {
      applyTheme(r.theme);
      toast(t("settings_saved"));
    }
  };
  $("#open-data").onclick = () => api().open_data_folder();
  $("#open-logs").onclick = () => api().open_logs_folder();
  $("#progress-logs").onclick = () => bridge("open_logs_folder").catch(() => {});
  $("#choose-steam").onclick = chooseSteam;
  $("#redetect-steam").onclick = async () => {
    await api().redetect_steam();
    state = await api().get_initial_state();
    renderSettings();
    await scan(true);
  };
  $("#account").onchange = async e => {
    const r = await api().set_account(e.target.value);
    if (r.ok) {
      state.selected_account = e.target.value;
      await scan(true);
    }
  };
  $("#add-folder").onclick = async () => {
    const r = await api().add_screenshot_folder();
    if (r.ok && !r.cancelled) {
      state.manual_folders = r.folders;
      renderFolders();
      await scan(true);
    }
  };
  $("#streamer-mode").onchange = async e => {
    const r = await bridge("set_streamer_mode", e.target.checked);
    if (r.ok) {
      state.streamer_mode = r.streamer_mode;
      renderSettings();
      renderGames();
      if (currentGame) renderDetailHeader();
      if (!$("#viewer").classList.contains("hidden")) updateViewer();
      $("#toasts").replaceChildren();
    }
  };
  $("#show-hidden-games").onchange = e => {
    showHiddenGames = e.target.checked;
    if (currentGame && isHidden(currentGame) && !showHiddenGames) {
      closeViewer();
      closeDetail();
    }
    renderGames();
    renderSummary();
  };

  $$(".clear-cache").forEach(b => {
    b.onclick = () => clearCache(b.dataset.kind);
  });
  $("#refresh-thumbs").onclick = refreshThumbnails;
  $("#refresh-meta").onclick = () => void refreshMetadata(false);
  $("#refresh-art").onclick = () => void runJob("artwork", true);
  $("#force-art").onclick = () => void runJob("artwork", true);
  $("#cache-delete").onclick = () => {
    confirmAction(t("clear_cache_title"), t("cache_safe"), () => clearCache($("#cache-kind").value), t("next"));
    const select = document.createElement("select");
    select.id = "cache-kind";
    select.className = "control";
    for (const [kind, key] of [
      ["current", "clear_current"],
      ["artwork", "clear_artwork"],
      ["metadata", "clear_metadata"],
      ["all", "clear_all_cache"],
    ]) {
      select.add(new Option(t(key), kind));
    }
    $("#modal-body").append(document.createElement("br"), select);
  };

  $("#progress-cancel").onclick = () => {
    void bridge("cancel_refresh");
    $("#progress-cancel").disabled = true;
  };
  $("#github").onclick = () => api().open_release_notes();
  $("#check-updates").onclick = () => void startUpdateCheck(true);
  $("#update-later").onclick = () => {
    updateDismissed = $("#update-notice").dataset.version || "";
    $("#update-notice").classList.add("hidden");
  };
  $("#update-notes").onclick = () => bridge("open_release_notes").catch(() => {});
  $("#update-now").onclick = async () => {
    const result = await bridge("install_update");
    if (result.status === "source_build") {
      $("#update-status").textContent = t("update_source_build");
      stopUpdatePoll();
    } else if (result.status === "downloading") {
      $("#update-notice").classList.add("hidden");
      startUpdatePoll();
    } else if (result.status === "error") {
      $("#update-status").textContent = t("update_error");
      stopUpdatePoll();
    }
  };

  $$("#settings-nav button").forEach(b => {
    b.onclick = () => {
      $$("#settings-nav button").forEach(x => x.classList.toggle("active", x === b));
      $$("[data-settings-section]").forEach(s => s.classList.toggle("hidden", s.dataset.settingsSection !== b.dataset.section));
      if (b.dataset.section === "cache") {
        void bridge("get_cache_stats").then(r => renderCache(r.cache)).catch(() => {});
      }
      if (b.dataset.section === "privacy") renderHidden();
    };
  });

  $("#modal-cancel").onclick = closeModal;
  $("#modal-confirm").onclick = async () => {
    const action = modalAction;
    closeModal();
    if (action) await action();
  };

  const observer = new IntersectionObserver(
    entries => {
      if (entries[0].isIntersecting && shown < visibleImages.length) renderShots();
    },
    { root: $("#shots-scroll"), rootMargin: "500px" },
  );
  observer.observe($("#shots-sentinel"));

  document.onkeydown = e => {
    const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName);
    if (e.ctrlKey && e.key.toLowerCase() === "k") {
      e.preventDefault();
      $("#search").focus();
      return;
    }
    if (!$("#viewer").classList.contains("hidden") && !typing) {
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        moveViewer(-1);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        moveViewer(1);
      } else if (e.key === "Home") {
        e.preventDefault();
        jumpViewer(0);
      } else if (e.key === "End") {
        e.preventDefault();
        jumpViewer(visibleImages.length - 1);
      } else if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        stepZoom(0.25);
      } else if (e.key === "-") {
        e.preventDefault();
        stepZoom(-0.25);
      } else if (e.key === "0" || e.key.toLowerCase() === "f") {
        e.preventDefault();
        resetTransform();
      } else if (e.key.toLowerCase() === "i") {
        e.preventDefault();
        toggleViewerDetails();
      } else if (e.key === "Escape") {
        closeViewer();
      } else if (e.key === "Delete") {
        const shot = visibleImages[viewerIndex];
        if (shot) requestDelete([shot.filename]);
      } else if (e.ctrlKey && e.key.toLowerCase() === "c") {
        $("#viewer-copy").click();
      }
      return;
    }
    if (e.key === "Escape") {
      if (!$("#modal").classList.contains("hidden")) closeModal();
      else if (!$("#settings").classList.contains("hidden")) closeSettings();
      else if (currentGame) closeDetail();
    }
  };
}

// アプリケーション初期化
async function start() {
  if (bootstrapStarted) return;
  bootstrapStarted = true;
  clearTimeout(bootTimer);
  try {
    bind();
    await bridge("ui_event", "bridge_ready");
    state = await bridge("get_initial_state");
    games = state.games || [];
    applyTheme(state.theme);
    applyShotDensity(state.shot_density ?? readLocalPref("shot_density", "medium"));
    applyFavoriteFirst(state.favorite_first ?? readLocalPref("favorite_first", false));
    applyLibraryFilter("all");
    await loadLocale(state.language);
    populateLanguages();
    renderSettings();
    renderGames();
    renderSummary();
    $("#splash").classList.add("hidden");
    await bridge("ui_event", "render_complete");
    if (state.startup_notice) toast(t(state.startup_notice), true);
    void startUpdateCheck(false);
    await scan();
  } catch {
    bootFailure();
  }
}

window.addEventListener("pywebviewready", () => {
  void start();
});
