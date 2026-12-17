const $ = (id) => document.getElementById(id);
let config = {},
  rows = [],
  sortKey = "",
  sortDir = 1,
  view = "table",
  selected = new Set();
let themeMode = "Dark",
  knownServices = [],
  page = 0,
  totalRows = 0,
  lastState = null,
  urlStateReady = false,
  undoMode = null;
let libraryKind = "video";
const filters = { streaming: false, review: false, duplicates: false };
function scanLabel() {
  return (
    {
      video: "Scan Library",
      music: "Scan Music Library",
      audiobook: "Scan Audiobooks",
      comic: "Scan Comics",
    }[libraryKind] || "Scan Library"
  );
}
function fmtDuration(sec) {
  sec = Math.round(sec || 0);
  if (!sec) return "—";
  const h = Math.floor(sec / 3600),
    m = Math.floor((sec % 3600) / 60),
    s = sec % 60;
  return h
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${m}:${String(s).padStart(2, "0")}`;
}
function proxyArt(u) {
  return u && /^https?:\/\//.test(u)
    ? "/api/artwork?u=" + encodeURIComponent(u)
    : u || "";
}
function providerPills(r, confirmedOnly = true) {
  const list =
    r.music_providers ||
    r.audio_providers ||
    r.comic_providers ||
    r.providers_list ||
    [];
  if (list.length)
    return list
      .filter((p) => !confirmedOnly || p.status === "found")
      .map(
        (p) =>
          `<span class="pill ${p.status === "found" ? "stream" : ""}" title="${esc(p.status)}">${esc(p.name)}${p.status !== "found" ? " ↗" : ""}</span>`,
      )
      .join("");
  return (r.provider_names || [])
    .map((n) => `<span class="pill stream">${esc(n)}</span>`)
    .join("");
}
function bindSortHeaders() {
  document.querySelectorAll("#resultsHead th[data-s]").forEach(
    (th) =>
      (th.onclick = () => {
        const k = th.dataset.s;
        sortDir = sortKey === k ? -sortDir : 1;
        sortKey = k;
        loadResults();
      }),
  );
}
const LIBRARY_VIEWS = {
  video: {
    detailTitle: "Details",
    empty: "No results yet — choose a folder and press <b>Scan Library</b>.",
    noArtwork: "No poster",
    showOverview: true,
    columns: [
      ["matched", "Title"],
      ["type", "Type"],
      ["providers", "Streaming"],
      ["resolution", "Quality"],
      ["change", "Change"],
      ["filepath", "File"],
    ],
    heading: (r) => r.matched || r.title,
    subtitle: (r) =>
      `${esc(r.year || "")} · ${esc(r.type)} · ${esc((r.genres || []).join(", "))}`,
    fields: (r) => [
      ["Providers", (r.provider_names || []).map(esc).join(", ") || "—"],
      ["Cert", esc(r.certification || "—")],
      ["Runtime", esc(r.runtime || "—") + " min"],
    ],
    gridSub: (r) => `${esc(r.type)} · ${esc(r.resolution || "")}`,
    artwork: (r) =>
      r.poster_path ? "https://image.tmdb.org/t/p/w342" + r.poster_path : "",
    cells: (r, c) => [
      `<td>${c.chk}<b>${esc(r.matched || r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year || "")} ${esc((r.genres || []).join(", "))}</span><br>${c.flags}</td>`,
      `<td>${esc(r.type)}</td>`,
      `<td>${c.names || '<span class="muted">—</span>'}</td>`,
      `<td>${esc(r.resolution || "—")} <span class="muted">${esc(r.codec || "")}</span></td>`,
      `<td>${esc(r.change || "")}</td>`,
      `<td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td>`,
    ],
    actions: (
      r,
      i,
    ) => `<button class="btn sm" onclick="openRow(${i})">Open availability</button>
    <button class="btn sm" onclick="openTarget('${q(r.filepath)}','file')">Play file</button>
    <button class="btn sm" onclick="rematch('${q(r.filepath)}','${esc(r.title)}','${esc(r.type)}')">Re-match</button>
    ${r.trailer_key ? `<button class="btn sm" onclick="openTarget('https://www.youtube.com/watch?v=${q(r.trailer_key)}','url')">Trailer</button>` : ""}`,
  },
  music: {
    detailTitle: "Track details",
    empty:
      "No music yet — choose a music folder and press <b>Scan Music Library</b>.",
    noArtwork: "No artwork",
    columns: [
      ["matched", "Track"],
      ["artist", "Artist"],
      ["album", "Album"],
      ["providers", "Platforms"],
      ["duration_sec", "Duration"],
      ["filepath", "File"],
    ],
    heading: (r) => r.title || r.matched,
    subtitle: (r) =>
      `${esc(r.artist || "")} · ${esc(r.album || "")} · ${esc(r.year || "")}`,
    fields: (r) => [
      [
        "Track",
        `${esc(r.track_no || "—")}${r.disc_no ? " · Disc " + esc(r.disc_no) : ""}`,
      ],
      ["Duration", fmtDuration(r.duration_sec)],
      ["Quality", esc(r.codec || "—")],
      ["Genre", esc(r.genre || "—")],
      ["ISRC", esc(r.isrc || "—")],
    ],
    gridSub: (r) => `${esc(r.artist || "")} · ${fmtDuration(r.duration_sec)}`,
    artwork: (r) =>
      r.artwork_url ||
      (r.poster_path ? "https://image.tmdb.org/t/p/w342" + r.poster_path : ""),
    extra: (r) =>
      r.preview_url
        ? `<h3 style="color:var(--primary);font-size:12px;margin-top:14px">PREVIEW</h3><audio controls src="${esc(r.preview_url)}" style="width:100%"></audio>`
        : "",
    cells: (r, c) => [
      `<td>${c.chk}<b>${esc(r.matched || r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year || "")} ${esc(r.genre || "")}</span><br>${c.flags}</td>`,
      `<td>${esc(r.artist || "—")}</td>`,
      `<td>${esc(r.album || "—")}</td>`,
      `<td>${c.names || '<span class="muted">—</span>'}</td>`,
      `<td>${fmtDuration(r.duration_sec)} <span class="muted">${esc(r.codec || "")}</span></td>`,
      `<td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td>`,
    ],
    actions: (
      r,
      i,
    ) => `<button class="btn sm" onclick="openTarget('${q(r.filepath)}','file')">Play file</button>
    <button class="btn sm" onclick="rematch('${q(r.filepath)}','${esc(r.title)}','Music','${esc(r.artist || "")}')">Re-match</button>`,
  },
  audiobook: {
    detailTitle: "Audiobook details",
    empty:
      "No audiobooks yet — choose a folder and press <b>Scan Audiobooks</b>.",
    noArtwork: "No cover",
    showOverview: true,
    columns: [
      ["matched", "Book"],
      ["author", "Author"],
      ["series", "Series"],
      ["providers", "Platforms"],
      ["duration_sec", "Runtime"],
      ["filepath", "Book folder / file"],
    ],
    heading: (r) => r.title || r.matched,
    subtitle: (r) =>
      `${esc(r.author || "")} · ${esc(r.narrator ? "narrated by " + r.narrator : "")} · ${esc(r.year || "")}`,
    fields: (r) => [
      [
        "Series",
        `${esc(r.series || "—")} ${esc(r.series_index ? "#" + r.series_index : "")}`,
      ],
      ["Publisher", esc(r.publisher || "—")],
      ["Chapters", esc(r.chapters || 0)],
      ["Runtime", fmtDuration(r.duration_sec)],
      ["ISBN", esc(r.isbn || "—")],
      ["ASIN", esc(r.asin || "—")],
    ],
    gridSub: (r) => `${esc(r.author || "")} · ${fmtDuration(r.duration_sec)}`,
    artwork: (r) => r.artwork_url || "",
    extra: (
      r,
    ) => `${r.chapter_gaps && r.chapter_gaps.length ? `<p><span class="pill review">missing chapter numbers: ${esc(r.chapter_gaps.join(", "))}</span></p>` : ""}
    ${
      r.book_files && r.book_files.length
        ? `<details style="margin-top:12px"><summary style="cursor:pointer;color:var(--primary)">Chapter files (${r.book_files.length})</summary><pre>${esc(
            r.book_files
              .slice(0, 40)
              .map((p) => p.split(/[\\\/]/).pop())
              .join("\n"),
          )}</pre></details>`
        : ""
    }`,
    cells: (r, c) => [
      `<td>${c.chk}<b>${esc(r.matched || r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year || "")} · ${esc(r.chapters || 0)} chapters · ${esc(r.change || "")}</span><br>${c.flags}</td>`,
      `<td>${esc(r.author || "—")}</td>`,
      `<td>${esc(r.series || "—")} ${esc(r.series_index ? "#" + r.series_index : "")}</td>`,
      `<td>${c.names || '<span class="muted">—</span>'}</td>`,
      `<td>${fmtDuration(r.duration_sec)}</td>`,
      `<td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td>`,
    ],
    actions: (
      r,
      i,
    ) => `<button class="btn sm" onclick="openTarget('${q(r.filepath)}','folder')">Open book folder</button>
    <button class="btn sm" onclick="rematch('${q(r.filepath)}','${esc(r.title)}','Audiobook','${esc(r.author || "")}')">Re-match</button>`,
  },
  comic: {
    detailTitle: "Comic details",
    empty:
      "No comics yet — choose a comics folder and press <b>Scan Comics</b>.",
    noArtwork: "No cover",
    columns: [
      ["matched", "Issue"],
      ["series", "Series"],
      ["publisher", "Publisher"],
      ["providers", "Platforms"],
      ["page_count", "Pages"],
      ["filepath", "File"],
    ],
    heading: (r) => r.matched || r.title,
    subtitle: (r) => `${esc(r.series || "")} · ${esc(r.year || "")}`,
    fields: (r) => [
      ["Writer", esc(r.writer || "—")],
      ["Penciller", esc(r.penciller || "—")],
      ["Publisher", esc(r.publisher || "—")],
      ["Format", esc(r.codec || "—")],
      ["Pages", esc(r.page_count || 0)],
      ["Volume", esc(r.volume || "—")],
      ["Genre", esc(r.genre || "—")],
      ["ISBN", esc(r.isbn || "—")],
    ],
    gridSub: (r) =>
      `${esc(r.publisher || "")} · ${esc(r.page_count || 0)} pages`,
    artwork: (r) => r.artwork_url || "",
    cells: (r, c) => [
      `<td>${c.chk}<b>${esc(r.matched || r.title)}</b><br><span class="muted" style="font-size:11px">${esc(r.year || "")} ${esc(r.change || "")}</span><br>${c.flags}</td>`,
      `<td>${esc(r.series || "—")}</td>`,
      `<td>${esc(r.publisher || "—")}</td>`,
      `<td>${c.names || '<span class="muted">—</span>'}</td>`,
      `<td>${esc(r.page_count || 0)} pages <span class="muted">${esc(r.codec || "")}</span></td>`,
      `<td class="muted" style="max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(r.filepath)}</td>`,
    ],
    actions: (
      r,
      i,
    ) => `<button class="btn sm" onclick="openTarget('${q(r.filepath)}','file')">Open file</button>
    <button class="btn sm" onclick="rematch('${q(r.filepath)}','${esc(r.series || r.title)}','Comic','')">Re-match</button>`,
  },
};
function renderHead() {
  const h = $("resultsHead");
  const heads = LIBRARY_VIEWS[libraryKind].columns;
  h.innerHTML =
    "<tr>" +
    heads.map((x) => `<th data-s="${x[0]}">${x[1]}</th>`).join("") +
    "</tr>";
  bindSortHeaders();
}

function fmtBytes(n) {
  n = +n || 0;
  if (n >= 1073741824) return (n / 1073741824).toFixed(1) + " GB";
  if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
  if (n >= 1024) return Math.round(n / 1024) + " KB";
  return n + " B";
}
function showStep(n) {
  document.body.dataset.step = String(n);
  for (const [i, id] of [
    [1, "stepBtn1"],
    [2, "stepBtn2"],
    [3, "stepBtn3"],
  ]) {
    const b = $(id);
    const on = i === n;
    b.classList.toggle("active", on);
    if (on) b.setAttribute("aria-current", "step");
    else b.removeAttribute("aria-current");
  }
  $("settingsBtn").setAttribute("aria-expanded", String(n === 1));
  if (n === 3) renderReport();
  syncUrl();
}
function refreshStepper(s) {
  const counts = (s && s.counts) || {};
  const configured = !!(
    config.api_key ||
    config.spotify_client_id ||
    config.env_secrets?.api_key ||
    config.env_secrets?.spotify_client_id
  );
  const anyScanned = Object.values(counts).some((v) => v > 0);
  const sc = $("stepCheck1");
  if (sc) sc.textContent = configured || anyScanned ? "✓" : "1";
  const badge = $("reviewBadge");
  if (badge && s?.review_counts) {
    const review = s.review_counts[libraryKind] || 0;
    badge.hidden = !review;
    badge.textContent = review.toLocaleString();
  }
  const sb = $("subsToggleBtn");
  if (sb) {
    const on = !!config.subscriptions_only;
    sb.textContent = on ? "My Services" : "All Services";
    sb.setAttribute("aria-pressed", String(on));
    sb.classList.toggle("active", on);
  }
}
function renderSubsList() {
  const el = $("subsList");
  if (!el) return;
  const defaults = [
    "Netflix",
    "Prime Video",
    "Disney+",
    "Max",
    "Paramount+",
    "Apple TV+",
    "BBC iPlayer",
    "Spotify",
    "YouTube Music",
    "Deezer",
    "Apple Music",
  ];
  const svc = [...new Set([...(knownServices || []), ...defaults])].sort();
  const mine = config.my_subscriptions || [];
  el.innerHTML =
    svc
      .map(
        (s) =>
          `<label class="check"><input type="checkbox" data-sub="${esc(s)}" ${mine.includes(s) ? "checked" : ""}> ${esc(s)}</label>`,
      )
      .join("") || '<p class="muted">Run a scan to populate services.</p>';
  el.querySelectorAll("[data-sub]").forEach((c) => {
    c.onchange = () => {
      config.my_subscriptions = [
        ...el.querySelectorAll("[data-sub]:checked"),
      ].map((x) => x.dataset.sub);
      saveConfig();
      refreshStepper(lastState);
    };
  });
}
async function renderReport() {
  const el = $("reportContent");
  if (!el) return;
  el.innerHTML = '<p class="muted">Loading report…</p>';
  try {
    const d = await api("/api/report?library=" + libraryKind);
    const bucketLabel = {
      safe_to_delete: "Safe to Delete",
      rent_or_buy: "Rent or Buy Only",
      keep_local: "Keep Local",
      needs_review: "Needs Review",
      error: "Errors",
    };
    el.innerHTML = `<div class="report-banner"><div><h2>Availability Report</h2>
      <p><b>${d.total} titles</b> scanned in ${esc(d.region)} region · <b>${fmtBytes(d.reclaimable_bytes)}</b> safe to free up</p>
      <p class="muted">Last updated ${esc(d.last_updated || "—")}</p></div>
      <div style="display:flex;gap:8px"><button class="btn sm" id="reportCsvBtn">Export CSV</button><button class="btn sm" id="reportPdfBtn">Export PDF</button></div></div>
      ${Object.entries(d.buckets)
        .map(
          ([b, v]) =>
            `<div class="stat" style="margin-bottom:8px"><b>${bucketLabel[b] || b}</b> — ${v.count} items · ${fmtBytes(v.bytes)}</div>`,
        )
        .join("")}`;
    $("reportCsvBtn").onclick = () => {
      location.href = "/api/export?fmt=csv&library=" + libraryKind;
    };
    $("reportPdfBtn").onclick = () => {
      location.href = "/api/report/pdf?library=" + libraryKind;
    };
  } catch (e) {
    el.innerHTML = `<p class="muted">Could not load report: ${esc(e.message)}</p>`;
  }
}
function updateScanPanel(s) {
  const stats = (s.kind_stats || {})[libraryKind] || {};
  const stageNum = { collect: 1, prepare: 2, process: 3 }[s.stage || ""] || 0;
  for (let i = 1; i <= 3; i++) {
    const li = $("scanStage" + i);
    if (!li) continue;
    li.classList.toggle("active", !!s.scanning && stageNum === i);
    li.classList.toggle("done", !s.scanning && stageNum > 0 && i <= stageNum);
  }
  const set = (id, v) => {
    const el = $(id);
    if (el) el.textContent = v;
  };
  set("scanFound", s.scanning ? s.total || 0 : stats.total || 0);
  set("scanMatched", stats.matched || 0);
  set("scanReview", stats.review || 0);
  set("scanErrors", stats.errors || 0);
  const btn = $("continueReviewBtn");
  if (btn)
    btn.style.display =
      !s.scanning && (stats.total || 0) > 0 ? "block" : "none";
}
function applyLibraryKind(reload = true) {
  const k = libraryKind;
  $("musicCard").style.display = k === "music" ? "block" : "none";
  $("audiobookCard").style.display = k === "audiobook" ? "block" : "none";
  $("comicCard").style.display = k === "comic" ? "block" : "none";
  $("tmdbCard").style.display = k === "video" ? "block" : "none";
  $("optimizeBtn").style.display = k === "comic" ? "none" : "inline-block";
  $("showsBtn").textContent = {
    video: "Shows",
    music: "Albums",
    audiobook: "Authors",
    comic: "Series",
  }[k];
  $("scanBtn").textContent = scanLabel();
  $("libraryHint").textContent = {
    video: "Scan films and TV programmes against TMDb.",
    music:
      "Scan audio files against Spotify, YouTube Music, Deezer, Apple Music and MusicBrainz.",
    audiobook:
      "One row per book — chapter files in a folder are grouped. Checks Audible, Spotify, Apple Books, Kindle and Kobo.",
    comic:
      "Scan CBZ/CBR/PDF/EPUB comics. Checks Kindle/comiXology, Google Play Books and Kobo.",
  }[k];
  const types = {
    video: ["All", "TV", "Film"],
    music: ["All", "Music"],
    audiobook: ["All", "Audiobook"],
    comic: ["All", "Comic"],
  }[k];
  $("typeFilter").innerHTML = types
    .map((t) => `<option>${t}</option>`)
    .join("");
  renderHead();
  renderPrices();
  if (reload) loadResults();
}
async function api(path, opts = {}) {
  opts.headers = { "X-Requested-With": "fetch", ...(opts.headers || {}) };
  const r = await fetch(path, opts);
  if (!r.ok) throw new Error((await r.text()) || r.statusText);
  return r.json();
}
function esc(s) {
  return String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
}
function q(s) {
  return String(s ?? "")
    .replace(/\\/g, "\\\\")
    .replace(/'/g, "\\'")
    .replace(/\n/g, "\\n")
    .replace(/\r/g, "\\r")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}
function toast(m) {
  const t = $("toast");
  t.textContent = m;
  t.style.display = "block";
  clearTimeout(t._t);
  t._t = setTimeout(() => (t.style.display = "none"), 2600);
}
function effectiveTheme() {
  return themeMode === "System"
    ? window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "Dark"
      : "Light"
    : themeMode;
}
function applyTheme() {
  const eff = effectiveTheme();
  document.documentElement.dataset.theme = eff.toLowerCase();
  const b = $("themeBtn");
  if (b) {
    b.textContent = eff === "Dark" ? "☀" : "☾";
    b.title = `Theme: ${themeMode} — click to change`;
  }
}
try {
  window
    .matchMedia("(prefers-color-scheme: dark)")
    .addEventListener("change", () => {
      if (themeMode === "System") applyTheme();
    });
} catch (_) {}
async function loadConfig() {
  config = await api("/api/config");
  for (const [id, key] of Object.entries({
    source: "source",
    folder: "folder",
    apiKey: "api_key",
    region: "region",
    workers: "workers",
    exclude: "exclude_keywords",
    currency: "currency",
    budget: "budget",
    maxServices: "optimizer_max_services",
    omdbKey: "omdb_key",
    reviewThreshold: "review_threshold",
    thetvdbKey: "thetvdb_key",
    traktId: "trakt_client_id",
    osKey: "opensubtitles_key",
    reqPerMin: "requests_per_minute",
    libraryKind: "library_kind",
    spotifyId: "spotify_client_id",
    spotifySecret: "spotify_client_secret",
    spotifyMarket: "spotify_market",
    youtubeKey: "youtube_api_key",
    comicvineKey: "comicvine_key",
  }))
    $(id).value = config[key] ?? $(id).value;
  $("source").value = config.source || "Folder";
  $("region").value = config.region || "GB";
  $("workers").value = String(config.workers || 4);
  $("offline").checked = !!config.offline;
  $("enrich").checked = config.enrich_details !== false;
  $("tvmaze").checked = config.use_tvmaze !== false;
  $("anilist").checked = !!config.use_anilist;
  $("anidb").checked = !!config.use_anidb;
  $("imdbOffline").checked = config.use_imdb_offline !== false;
  libraryKind = ["video", "music", "audiobook", "comic"].includes(
    config.library_kind,
  )
    ? config.library_kind
    : "video";
  $("libraryKind").value = libraryKind;
  $("spotifyMarket").value = config.spotify_market || config.region || "GB";
  $("useSpotify").checked = config.use_spotify !== false;
  $("useYTMusic").checked = config.use_youtube_music !== false;
  $("useDeezer").checked = config.use_deezer !== false;
  $("useAppleMusic").checked = config.use_apple_music !== false;
  $("useMusicBrainz").checked = config.use_musicbrainz !== false;
  $("checkAudible").checked = config.check_audible !== false;
  $("checkSpotifyAB").checked = config.check_spotify_audiobooks !== false;
  $("checkAppleBooks").checked = config.check_apple_books !== false;
  $("checkGoogleBooks").checked = config.check_google_books !== false;
  $("checkKindle").checked = config.check_kindle !== false;
  $("checkKobo").checked = config.check_kobo !== false;
  $("checkKindleComics").checked = config.check_kindle_comics !== false;
  $("checkGooglePlayBooks").checked = config.check_google_play_books !== false;
  $("checkKoboComics").checked = config.check_kobo_comics !== false;
  $("scheduleEnabled").checked = !!config.schedule_enabled;
  $("scheduleTime").value = config.schedule_time || "03:00";
  $("scheduleLibrary").value = [
    "video",
    "music",
    "audiobook",
    "comic",
  ].includes(config.schedule_library)
    ? config.schedule_library
    : "video";
  $("notifyDone").checked = !!config.notify_done;
  themeMode = ["Dark", "Light", "System"].includes(config.theme)
    ? config.theme
    : "Dark";
  applyTheme();
  $("shortCircuitIsrc").checked = config.short_circuit_isrc !== false;
  const regionTop = $("regionTop");
  if (regionTop) regionTop.value = config.region || "GB";
  renderSubsList();
  refreshStepper(null);
  const envFlags = config.env_secrets || {};
  for (const [id, flag] of Object.entries({
    apiKey: "api_key",
    spotifyId: "spotify_client_id",
    spotifySecret: "spotify_client_secret",
    youtubeKey: "youtube_api_key",
    traktId: "trakt_client_id",
    comicvineKey: "comicvine_key",
    omdbKey: "omdb_key",
    osKey: "opensubtitles_key",
  })) {
    if (envFlags[flag]) {
      const el = $(id);
      if (el) el.placeholder = "Set via environment variable";
    }
  }
  renderPrices();
}
function collectConfig() {
  return {
    library_kind: $("libraryKind").value,
    spotify_client_id: $("spotifyId").value,
    spotify_client_secret: $("spotifySecret").value,
    spotify_market: $("spotifyMarket").value,
    youtube_api_key: $("youtubeKey").value,
    use_spotify: $("useSpotify").checked,
    use_youtube_music: $("useYTMusic").checked,
    use_deezer: $("useDeezer").checked,
    use_apple_music: $("useAppleMusic").checked,
    use_musicbrainz: $("useMusicBrainz").checked,
    check_audible: $("checkAudible").checked,
    check_spotify_audiobooks: $("checkSpotifyAB").checked,
    check_apple_books: $("checkAppleBooks").checked,
    check_google_books: $("checkGoogleBooks").checked,
    check_kindle: $("checkKindle").checked,
    check_kobo: $("checkKobo").checked,
    check_kindle_comics: $("checkKindleComics").checked,
    check_google_play_books: $("checkGooglePlayBooks").checked,
    check_kobo_comics: $("checkKoboComics").checked,
    comicvine_key: $("comicvineKey").value,
    source: $("source").value,
    folder: $("folder").value,
    api_key: $("apiKey").value,
    region: $("region").value,
    workers: parseInt($("workers").value),
    exclude_keywords: $("exclude").value,
    offline: $("offline").checked,
    enrich_details: $("enrich").checked,
    use_tvmaze: $("tvmaze").checked,
    use_anilist: $("anilist").checked,
    use_anidb: $("anidb").checked,
    use_imdb_offline: $("imdbOffline").checked,
    omdb_key: $("omdbKey").value,
    thetvdb_key: $("thetvdbKey").value,
    trakt_client_id: $("traktId").value,
    opensubtitles_key: $("osKey").value,
    requests_per_minute: parseInt($("reqPerMin").value || 60),
    review_threshold: parseInt($("reviewThreshold").value || 70),
    currency: $("currency").value,
    budget: $("budget").value,
    optimizer_max_services: parseInt($("maxServices").value),
    service_prices: collectPrices(),
    must_keep_services: mustKeep(),
    theme: themeMode,
    my_subscriptions: config.my_subscriptions || [],
    subscriptions_only: !!config.subscriptions_only,
    short_circuit_isrc: $("shortCircuitIsrc").checked,
    schedule_enabled: $("scheduleEnabled").checked,
    schedule_time: $("scheduleTime").value || "03:00",
    schedule_library: $("scheduleLibrary").value,
    notify_done: $("notifyDone").checked,
    server: config.server || {},
  };
}
async function saveConfig() {
  await api("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(collectConfig()),
  });
}
function collectPrices() {
  const o = {};
  document.querySelectorAll("[data-price]").forEach((i) => {
    if (i.value) o[i.dataset.price] = parseFloat(i.value) || 0;
  });
  return o;
}
function mustKeep() {
  return [...document.querySelectorAll("[data-must].active")].map(
    (b) => b.dataset.must,
  );
}
function renderPrices() {
  const w = $("priceRows");
  const svc = [
    ...new Set([
      ...(knownServices || []),
      ...rows.flatMap((r) => r.streaming_names || []),
    ]),
  ].sort();
  w.innerHTML =
    '<div class="muted" style="font-size:11px;margin:8px 0 4px">Monthly prices</div>' +
    svc
      .map(
        (s) =>
          `<div class="row"><label>${esc(s)}</label><input type="text" data-price="${esc(s)}" value="${config.service_prices?.[s] ?? ""}" placeholder="0.00"></div>`,
      )
      .join("") +
    '<div class="muted" style="font-size:11px;margin:8px 0 4px">Must-keep</div><div class="chips">' +
    svc
      .map(
        (s) =>
          `<button class="chip ${(config.must_keep_services || []).includes(s) ? "active" : ""}" data-must="${esc(s)}">${esc(s)}</button>`,
      )
      .join("") +
    "</div>";
  w.querySelectorAll("[data-must]").forEach(
    (b) => (b.onclick = () => b.classList.toggle("active")),
  );
}
async function loadResults(reset = true) {
  if (reset) page = 0;
  const p = new URLSearchParams(),
    s = $("search").value.trim();
  if (s) p.set("search", s);
  p.set("library", libraryKind);
  p.set("type", $("typeFilter").value);
  p.set("service", $("serviceFilter").value);
  if (filters.streaming) p.set("streaming", "1");
  if (filters.review) p.set("review", "1");
  if (filters.duplicates) p.set("duplicates", "1");
  if (sortKey) {
    p.set("sort", sortKey);
    p.set("dir", String(sortDir));
  }
  const ps = $("pageSize") ? $("pageSize").value : "all";
  if (ps !== "all") {
    p.set("limit", ps);
    p.set("offset", String(page * parseInt(ps)));
    const d = await api("/api/results?" + p);
    rows = d.rows;
    totalRows = d.total;
    const pages = Math.max(1, Math.ceil(totalRows / parseInt(ps)));
    $("pageInfo").textContent = `page ${page + 1}/${pages}`;
    $("prevPage").disabled = page <= 0;
    $("nextPage").disabled = page >= pages - 1;
    $("counts").textContent = `${rows.length} shown · ${totalRows} total`;
  } else {
    rows = await api("/api/results?" + p);
    totalRows = rows.length;
    if ($("pageInfo")) $("pageInfo").textContent = "";
    $("counts").textContent = `${rows.length} shown`;
  }
  renderTable();
  renderGrid();
  $("confirmBtn").style.display = filters.review ? "inline-block" : "none";
  selected.clear();
  syncUrl();
}
function syncUrl() {
  if (!urlStateReady) return;
  try {
    const p = new URLSearchParams();
    if (libraryKind !== "video") p.set("library", libraryKind);
    const t = $("typeFilter")?.value;
    if (t && t !== "All") p.set("type", t);
    const sv = $("serviceFilter")?.value;
    if (sv && sv !== "All services") p.set("service", sv);
    const q = $("search")?.value.trim();
    if (q) p.set("q", q);
    for (const [k, v] of Object.entries(filters)) if (v) p.set(k, "1");
    if (view !== "table") p.set("view", view);
    const ps = $("pageSize")?.value;
    if (ps && ps !== "all") {
      p.set("size", ps);
      if (page > 0) p.set("page", String(page));
    }
    const step = document.body.dataset.step;
    if (step && step !== "2") p.set("step", step);
    const qs = p.toString();
    history.replaceState(null, "", location.pathname + (qs ? "?" + qs : ""));
  } catch (_) {}
}

function renderTable() {
  const b = $("resultsBody");
  let sorted = [...rows];
  const v = LIBRARY_VIEWS[libraryKind];
  b.innerHTML = sorted
    .map((r) => {
      const ctx = {
        names: providerPills(r),
        flags:
          (r.needs_review
            ? '<span class="pill review">needs review</span>'
            : "") + (r.duplicate ? '<span class="pill">duplicate</span>' : ""),
        chk: filters.review
          ? `<input type="checkbox" data-pick="${esc(r.filepath)}" ${selected.has(r.filepath) ? "checked" : ""}>`
          : "",
      };
      const idx = rows.indexOf(r);
      const attrs = `tabindex="0" aria-label="Details for ${esc(r.matched || r.title)}" onclick="detail(${idx})" ondblclick="openRow(${idx})" onkeydown="if(event.key==='Enter')detail(${idx})"`;
      return `<tr ${attrs}>${v.cells(r, ctx).join("")}</tr>`;
    })
    .join("");
  $("empty").style.display = rows.length ? "none" : "block";
  $("empty").innerHTML = rows.length ? "" : v.empty;
  b.querySelectorAll("[data-pick]").forEach(
    (c) =>
      (c.onclick = (e) => {
        e.stopPropagation();
        const p = c.dataset.pick;
        c.checked ? selected.add(p) : selected.delete(p);
      }),
  );
}
function renderGrid() {
  const g = $("gridView");
  const v = LIBRARY_VIEWS[libraryKind];
  g.innerHTML = rows
    .map((r) => {
      const idx = rows.indexOf(r);
      const artwork = proxyArt(v.artwork(r));
      return `<div class="tile" role="button" tabindex="0" aria-label="Details for ${esc(r.matched || r.title)}" onclick="detail(${idx})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();detail(${idx})}" >${artwork ? `<img loading="lazy" src="${esc(artwork)}" alt="">` : '<div style="aspect-ratio:2/3;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:28px">◈</div>'}<div><b>${esc(r.matched || r.title)}</b><br><span class="muted">${v.gridSub(r)}</span>${r.needs_review ? '<span class="pill review">review</span>' : ""}</div></div>`;
    })
    .join("");
}

function setView(v) {
  view = v;
  $("resultsView").style.display = v === "table" ? "block" : "none";
  $("gridView").style.display = v === "grid" ? "grid" : "none";
  $("tableBtn").classList.toggle("primary", v === "table");
  $("gridBtn").classList.toggle("primary", v === "grid");
  syncUrl();
}
function providerLinks(r) {
  const list =
    r.music_providers ||
    r.audio_providers ||
    r.comic_providers ||
    r.providers_list ||
    [];
  if (!list.length) return "";
  return (
    `<h3 style="color:var(--primary);font-size:12px;margin-top:14px">PLATFORMS</h3>` +
    list
      .map(
        (p) =>
          `<div style="display:flex;justify-content:space-between;gap:10px;align-items:center;margin:6px 0"><span>${esc(p.name)} <span class="muted" style="font-size:11px">${esc(p.status)}${p.confidence != null ? " · " + esc(p.confidence) + "%" : ""}</span></span>${p.url ? `<button class="btn sm" onclick="openTarget('${q(p.url)}','url')">Open ${esc(p.name)}</button>` : '<span class="muted">—</span>'}</div>`,
      )
      .join("")
  );
}
function detail(i) {
  const r = rows[i];
  if (!r) return;
  const v = LIBRARY_VIEWS[libraryKind];
  const artwork = proxyArt(v.artwork(r));
  showModal(
    v.detailTitle,
    `<div class="grid2"><div><h2>${esc(v.heading(r))}</h2>
  <p class="muted">${v.subtitle(r)}</p>
  ${v.showOverview && r.overview ? `<p>${esc(r.overview)}</p>` : ""}
  ${v
    .fields(r)
    .map((f) => `<p><b>${f[0]}:</b> ${f[1]}</p>`)
    .join("")}
  <p><b>Confidence:</b> ${esc(r.match_confidence || 0)}% ${r.needs_review ? '<span class="pill review">needs review</span>' : ""} <span class="muted">${esc(r.source || "")}</span></p>
  ${r.match_explanation ? `<details><summary style="cursor:pointer;color:var(--primary)">Why this match</summary><pre>${esc(JSON.stringify(r.match_explanation, null, 2))}</pre></details>` : ""}
  ${providerLinks(r)}
  ${v.extra ? v.extra(r) : ""}
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
   ${v.actions(r, i)}
  </div></div><div>${artwork ? `<img src="${esc(artwork)}" alt="" style="width:100%;border-radius:12px">` : `<p class="muted">${v.noArtwork}</p>`}<pre>${esc(r.filepath)}</pre></div></div>`,
  );
}

function openRow(i) {
  if (rows[i]?.url) openTarget(rows[i].url, "url");
  else toast("No availability link");
}
function openTarget(target, kind) {
  api("/api/open", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target, kind }),
  })
    .then(() => toast("Opened"))
    .catch((e) => toast(e.message));
}
async function rematch(p, t, ty, artist = "") {
  const r = await api("/api/rematch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      filepath: p,
      title: t,
      type: ty,
      artist: artist,
      library: libraryKind,
    }),
  });
  toast(r.message || "Matched: " + r.matched);
  closeModal();
  loadResults();
}
function showModal(title, html) {
  $("modal").innerHTML =
    `<div class="head"><h2>${esc(title)}</h2><button class="btn sm ghost" aria-label="Close dialog" onclick="closeModal()">✕</button></div>` +
    html;
  $("modal")
    .querySelectorAll(".row")
    .forEach((row) => {
      const l = row.querySelector("label"),
        c = row.querySelector("input,select");
      if (l && c && !c.getAttribute("aria-label"))
        c.setAttribute("aria-label", l.textContent.trim());
    });
  $("overlay").style.display = "flex";
}
function closeModal() {
  $("overlay").style.display = "none";
}
$("overlay").onclick = (e) => {
  if (e.target === $("overlay")) closeModal();
};
async function showOptimizer() {
  await saveConfig();
  const d = await api("/api/optimizer?library=" + libraryKind);
  showModal(
    "Subscription optimizer",
    `<p class="muted">${d.streaming} streaming titles · ${d.currency}${d.cost.toFixed(2)}/mo · covers ${d.covered} (${d.percent.toFixed(1)}%)</p>
 <h3 style="color:var(--primary);font-size:12px">RECOMMENDED</h3>${d.picks.map((p, i) => `<div class="stat" style="margin-bottom:8px"><b>${i + 1}. ${esc(p.name)}</b> +${p.gain} titles · ${d.currency}${p.price.toFixed(2)}/mo</div>`).join("") || '<p class="muted">None</p>'}
 <h3 style="color:var(--primary);font-size:12px;margin-top:16px">CANCEL IMPACT</h3>${d.cancel.map((c) => `<p>${esc(c.name)} — lose <b>${c.exclusive}</b> unique titles; save <b>${d.currency}${c.price.toFixed(2)}</b>/mo</p>`).join("")}
 <h3 style="color:var(--primary);font-size:12px;margin-top:16px">BEST VALUE</h3>${d.services.map((s) => `<p>${esc(s.name)} — ${s.count} titles · ${d.currency}${s.price.toFixed(2)}/mo · <b>${d.currency}${s.cost_per.toFixed(3)}/title</b></p>`).join("")}`,
  );
}
async function showShows() {
  if (libraryKind !== "video") {
    const d = await api("/api/shows?library=" + libraryKind);
    window._groups = d;
    const titles = {
      music: [
        "Albums",
        "Album",
        "Artist",
        "Tracks",
        "Runtime",
        "Streaming",
        "Platforms",
      ],
      audiobook: [
        "Authors",
        "Author",
        "Series",
        "Books",
        "Runtime",
        "Streaming",
        "Platforms",
      ],
      comic: [
        "Series",
        "Series",
        "Publisher",
        "Issues",
        "Years",
        "On a platform",
        "Platforms",
      ],
    }[libraryKind];
    showModal(
      titles[0],
      d.length
        ? `<table><thead><tr><th>${titles[1]}</th><th>${titles[2]}</th><th>${titles[3]}</th><th>${titles[4]}</th><th>${titles[5]}</th><th>${titles[6]}</th><th></th></tr></thead><tbody>` +
            d
              .map(
                (s, i) =>
                  `<tr><td><b>${esc(s.title)}</b></td><td>${esc(s.subtitle || "—")}</td><td>${s.files}</td><td>${libraryKind === "comic" ? esc((s.years || []).join(", ") || "—") : esc(s.duration_hours || 0) + " h"}</td><td>${s.streaming ? "Yes" : "No"}</td><td>${(s.providers || []).map(esc).join(", ")}</td><td>${libraryKind === "music" ? `<button class="btn sm" onclick="checkMissingTracks(${i})">Missing tracks</button>` : ""}</td></tr><tr id="grp${i}" style="display:none"><td colspan="7"><pre id="grpText${i}">Loading…</pre></td></tr>`,
              )
              .join("") +
            "</tbody></table>"
        : '<p class="muted">No items yet — run a scan first.</p>',
    );
    return;
  }
  const d = await api("/api/shows");
  showModal(
    "Shows",
    d.length
      ? `<table><thead><tr><th>Show</th><th>Type</th><th>Files</th><th>Seasons</th><th>Episodes</th><th>Streaming</th><th>Providers</th><th></th></tr></thead><tbody>` +
          d
            .map(
              (s, i) =>
                `<tr><td><b>${esc(s.title)}</b></td><td>${esc(s.type)}</td><td>${s.files}</td><td>${s.seasons.join(", ") || "—"}</td><td>${s.episodes}</td><td>${s.streaming ? "Yes" : "No"}</td><td>${s.providers.map(esc).join(", ")}</td><td>${s.type === "TV" ? `<button class="btn sm" onclick="checkMissing(${i})">Missing episodes</button>` : ""}</td></tr><tr id="eps${i}" style="display:none"><td colspan="8"><pre id="epsText${i}">Loading…</pre></td></tr>`,
            )
            .join("") +
          "</tbody></table>"
      : '<p class="muted">No shows yet.</p>',
  );
  window._shows = d;
}
function normKey(s) {
  return String(s || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, " ")
    .trim();
}
async function checkMissingTracks(i) {
  const s = window._groups[i];
  const box = $("grp" + i),
    txt = $("grpText" + i);
  box.style.display = "table-row";
  txt.textContent = "Loading…";
  const q = new URLSearchParams({ album: s.title, artist: s.subtitle || "" });
  try {
    const d = await api("/api/albums/tracks?" + q);
    if (!d.tracks?.length) {
      txt.textContent = d.error || "No tracklist found.";
      return;
    }
    const owned = new Set((s.owned || []).map(normKey));
    txt.textContent =
      (d.source ? d.source + " · " : "") +
      d.tracks
        .map((t) => {
          const label = `${t.number} ${t.title}`;
          return `${owned.has(normKey(t.title)) ? "✓ owned" : "✗ MISSING"}  ${label}  (${fmtDuration(t.duration_sec)})`;
        })
        .join("\n");
  } catch (e) {
    txt.textContent = "Error: " + e.message;
  }
}
async function checkMissing(i) {
  const s = window._shows[i];
  const box = $("eps" + i),
    txt = $("epsText" + i);
  box.style.display = "table-row";
  txt.textContent = "Loading…";
  const q = new URLSearchParams({ title: s.title });
  if (s.seasons?.length) q.set("season", String(s.seasons[0]));
  try {
    const d = await api("/api/shows/episodes?" + q);
    if (!d.episodes?.length) {
      txt.textContent = d.error || "No episode data found.";
      return;
    }
    const owned = new Set(s.owned || []);
    txt.textContent = d.episodes
      .map((e) => {
        const label = `S${String(e.season).padStart(2, "0")}E${String(e.number).padStart(2, "0")}`;
        return `${owned.has(label) ? "✓ owned" : "✗ MISSING"}  ${label}  ${e.name}  (${e.airdate})`;
      })
      .join("\n");
  } catch (e) {
    txt.textContent = "Error: " + e.message;
  }
}
async function showHealth() {
  const d = await api("/api/health?library=" + libraryKind);
  const pages = rows.reduce((a, r) => a + (r.page_count || 0), 0);
  const stats = [
    ["Titles", d.total],
    [
      "On streaming",
      `${d.streaming} (${((d.streaming / (d.total || 1)) * 100).toFixed(1)}%)`,
    ],
    [
      "Unmatched",
      `${d.unmatched} (${((d.unmatched / (d.total || 1)) * 100).toFixed(1)}%)`,
    ],
    ["Needs review", d.review],
    ["Duplicate files", `${d.duplicates} in ${d.groups} groups`],
    ["Reclaimable", d.reclaim_gb.toFixed(2) + " GB"],
    ["Total size", d.size_gb.toFixed(2) + " GB"],
    [
      libraryKind === "comic" ? "Pages" : "Runtime",
      libraryKind === "comic" ? pages : d.hours.toFixed(1) + " h",
    ],
    ["Cache entries", d.cache_entries],
    ["Cache written", d.cache_age],
  ];
  const mix = (label, obj) =>
    `<h3 style="color:var(--primary);font-size:12px;letter-spacing:.1em;margin-top:16px">${esc(label || "MIX")}</h3><pre>${
      Object.entries(obj || {})
        .sort((a, b) => b[1] - a[1])
        .map((x) => `${x[0].padEnd(12)} ${x[1]}`)
        .join("\n") || "—"
    }</pre>`;
  showModal(
    "Library health",
    `<div class="grid2">${stats.map((s) => `<div class="stat"><div class="big">${esc(s[1])}</div><div class="label">${esc(s[0])}</div></div>`).join("")}</div>${mix(d.res_label, d.res)}${mix(d.codec_label, d.codec)}${mix(d.cert_label, d.cert)}${mix("CONFIDENCE MIX", d.confidence)}<div style="margin-top:14px"><button class="btn sm" onclick="location.href='/api/db/export'">Download database backup</button></div>`,
  );
}
async function showServer() {
  const s = config.server || {};
  showModal(
    "Server settings",
    `<div class="grid2"><div><h3 style="color:var(--primary)">Plex</h3>
 <div class="row"><label>URL</label><input id="plexUrl" type="text" value="${esc(s.plex_url || "")}" placeholder="http://192.168.1.10:32400"></div>
 <div class="row"><label>Token</label><input id="plexToken" type="password" value="${esc(s.plex_token || "")}"></div>
 <div class="row"><label>Section</label><input id="plexSection" type="text" value="${esc(s.plex_section || "")}"></div>
 <button class="btn sm" onclick="testServer('Plex')">Test connection</button></div>
 <div><h3 style="color:var(--primary)">Jellyfin</h3>
 <div class="row"><label>URL</label><input id="jfUrl" type="text" value="${esc(s.jellyfin_url || "")}" placeholder="http://192.168.1.10:8096"></div>
 <div class="row"><label>API key</label><input id="jfToken" type="password" value="${esc(s.jellyfin_token || "")}"></div>
 <button class="btn sm" onclick="testServer('Jellyfin')">Test connection</button></div></div>
 <div style="margin-top:18px;display:flex;gap:8px"><button class="btn primary sm" onclick="saveServer()">Save</button><button class="btn sm ghost" onclick="closeModal()">Close</button></div>`,
  );
}
async function testServer(kind) {
  const body =
    kind === "Plex"
      ? { kind, url: $("plexUrl").value, token: $("plexToken").value }
      : { kind, url: $("jfUrl").value, token: $("jfToken").value };
  try {
    const r = await api("/api/server/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    toast(r.ok ? "Connection OK" : "Failed: " + r.message);
  } catch (e) {
    toast("Failed: " + e.message);
  }
}
async function saveServer() {
  config.server = {
    plex_url: $("plexUrl").value,
    plex_token: $("plexToken").value,
    plex_section: $("plexSection").value,
    jellyfin_url: $("jfUrl").value,
    jellyfin_token: $("jfToken").value,
  };
  await saveConfig();
  closeModal();
  toast("Server settings saved");
}
async function browse(path) {
  const target = path !== undefined ? path : $("folder").value || "";
  const d = await api(
    "/api/browse" + (target ? "?path=" + encodeURIComponent(target) : ""),
  );
  if (d.error) {
    toast(d.error);
    return;
  }
  const drives = (d.drives || [])
    .map(
      (x) =>
        `<button class="chip" data-go="${esc(x.path)}" title="${esc(x.kind)} drive">${esc(x.label)} <span class="muted">${esc(x.kind)}</span></button>`,
    )
    .join("");
  showModal(
    "Choose folder",
    `<p class="muted">${esc(d.path)}</p>
   <div class="chips" style="margin-bottom:10px">${drives}</div>
   <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
     <button class="btn sm" id="browseUp">↑ ${d.parent ? "Up" : "All drives"}</button>
     <button class="btn primary sm" id="browseUse">Use this folder</button>
   </div>
   <div style="display:flex;gap:8px;margin-bottom:12px">
     <input id="uncPath" type="text" placeholder="\\\\server\\share\\folder" aria-label="Network path">
     <button class="btn sm" id="uncGo">Go</button>
   </div>
   ${d.message ? `<p class="muted">${esc(d.message)}</p>` : ""}
   ${d.entries.map((e) => `<div class="stat" style="margin-bottom:6px;cursor:pointer" data-go="${esc(e.path)}">📁 ${esc(e.name)}</div>`).join("")}`,
  );
  $("browseUp").onclick = () => browse(d.parent || "\\\\");
  $("browseUse").onclick = () => pickFolder(d.path);
  $("uncGo").onclick = () => browse($("uncPath").value.trim());
  $("uncPath").addEventListener("keydown", (e) => {
    if (e.key === "Enter") browse($("uncPath").value.trim());
  });
  document
    .querySelectorAll("#modal [data-go]")
    .forEach((el) => (el.onclick = () => browse(el.dataset.go)));
}
function browsePath(p) {
  $("folder").value = p;
  browse();
}
function pickFolder(p) {
  $("folder").value = p;
  closeModal();
  saveConfig();
  toast("Folder selected");
}
async function doScan() {
  await saveConfig();
  const r = await api("/api/scan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(collectConfig()),
  });
  if (!r.ok) {
    toast(r.message);
    return;
  }
  $("scanBtn").textContent = "Cancel Scan";
  $("scanBtn").onclick = stopScan;
  $("pauseBtn").style.display = "inline-block";
  toast("Scan started");
}
async function stopScan() {
  await api("/api/stop", { method: "POST" });
  toast("Cancelling…");
}
async function togglePause() {
  const s = (await api("/api/status")).paused;
  await api("/api/" + (s ? "resume" : "pause"), { method: "POST" });
  $("pauseBtn").textContent = s ? "Pause" : "Resume";
}
function renderErrors(s) {
  const err = $("errorBar");
  if (s.errors?.length) {
    err.style.display = "block";
    err.innerHTML = s.errors
      .slice(-8)
      .map((e) => `<div>⚠ ${esc(e.time)} ${esc(e.message)}</div>`)
      .join("");
  } else err.style.display = "none";
}
function applyState(s) {
  lastState = s;
  const pct = s.total ? Math.round((s.current / s.total) * 100) : 0;
  $("progressBar").style.width = pct + "%";
  $("status").textContent = s.scanning
    ? `${s.message} — ${s.current}/${s.total} ${s.filename}`
    : s.message + (s.next_schedule ? ` · next scan ${s.next_schedule}` : "");
  renderErrors(s);
  if (!s.scanning && $("scanBtn").textContent === "Cancel Scan") {
    $("scanBtn").textContent = scanLabel();
    $("scanBtn").onclick = doScan;
    $("pauseBtn").style.display = "none";
    renderPrices();
    loadResults();
  }
  if (s.services) {
    knownServices = s.services;
    const cur = $("serviceFilter").value;
    $("serviceFilter").innerHTML =
      "<option>All services</option>" +
      s.services.map((x) => `<option>${esc(x)}</option>`).join("");
    if ([...$("serviceFilter").options].some((o) => o.value === cur))
      $("serviceFilter").value = cur;
  }
  refreshStepper(s);
  updateScanPanel(s);
}
function showLogin() {
  showModal(
    "Login",
    `<p class="muted">This StreamCheck instance requires a token.</p>
 <div class="row"><label>Token</label><input id="loginToken" type="password"></div>
 <div style="display:flex;gap:8px;margin-top:12px"><button class="btn primary sm" id="loginGo">Log in</button></div>`,
  );
  $("loginGo").onclick = async () => {
    try {
      const r = await api("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: $("loginToken").value }),
      });
      if (r.ok) location.reload();
    } catch (e) {
      toast("Login failed: " + e.message);
    }
  };
  $("loginToken").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("loginGo").click();
  });
}
function connectEvents() {
  const es = new EventSource("/api/events");
  const onState = (e) => {
    try {
      applyState(JSON.parse(e.data));
    } catch (_) {}
  };
  for (const name of ["state", "progress", "done"])
    es.addEventListener(name, onState);
  es.addEventListener("done", (e) => {
    try {
      const s = JSON.parse(e.data);
      if (
        $("notifyDone")?.checked &&
        "Notification" in window &&
        Notification.permission === "granted" &&
        document.hidden
      )
        new Notification("StreamCheck scan finished", {
          body: s.message || "Done",
        });
    } catch (_) {}
  });
  es.addEventListener("log", (e) => {
    try {
      const entry = JSON.parse(e.data).entry;
      if (lastState && entry) {
        lastState = {
          ...lastState,
          errors: [...(lastState.errors || []), entry].slice(-40),
        };
        renderErrors(lastState);
      }
    } catch (_) {}
  });
  es.onerror = () => {};
}
// --- Setup wizard: guided credential entry with live tests ---
let wizStep = 0;
const wizResults = {};
function wizMsg(m) {
  const el = $("wizMsg");
  if (el) el.textContent = m;
}
async function wizTest(path, body) {
  wizMsg("Testing…");
  try {
    const r = await api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    wizMsg((r.ok ? "✓ " : "✗ ") + (r.message || ""));
    return r;
  } catch (e) {
    wizMsg("✗ " + e.message);
    return { ok: false, message: e.message };
  }
}
async function wizInstallYt() {
  const b = $("wizInstallYt");
  if (b) {
    b.disabled = true;
    b.textContent = "Installing…";
  }
  wizMsg("Installing ytmusicapi — this can take a minute…");
  try {
    const r = await api("/api/install/ytmusicapi", { method: "POST" });
    wizResults.youtube = r;
    wizMsg((r.ok ? "✓ " : "✗ ") + (r.message || ""));
  } catch (e) {
    wizMsg("✗ " + e.message);
  }
  if (b) {
    b.disabled = false;
    b.textContent = "Install ytmusicapi";
  }
}
function wizCollect(step) {
  if (step === 1 && $("wizApiKey")) $("apiKey").value = $("wizApiKey").value;
  if (step === 2) {
    if ($("wizSpotId")) $("spotifyId").value = $("wizSpotId").value;
    if ($("wizSpotSecret")) $("spotifySecret").value = $("wizSpotSecret").value;
    if ($("wizSpotMarket")) $("spotifyMarket").value = $("wizSpotMarket").value;
  }
  if (step === 3 && $("wizYtKey") && $("wizYtKey").value)
    $("youtubeKey").value = $("wizYtKey").value;
  if (step === 4) {
    if ($("wizCvKey")) $("comicvineKey").value = $("wizCvKey").value;
    if ($("wizTrakt") && $("wizTrakt").value)
      $("traktId").value = $("wizTrakt").value;
    if ($("wizOmdb") && $("wizOmdb").value)
      $("omdbKey").value = $("wizOmdb").value;
  }
}
const WIZ_STEPS = [
  {
    title: "Welcome",
    body: () => `<p>StreamCheck works out of the box with free, keyless services (Deezer, Apple Music, MusicBrainz, Google Books). A few platforms need free credentials — this wizard creates/collects them step by step and tests each one.</p>
  <p class="muted">Prefer environment variables? Set <code>STREAMCHECK_TMDB_API_KEY</code>, <code>STREAMCHECK_SPOTIFY_ID</code>, <code>STREAMCHECK_SPOTIFY_SECRET</code>, <code>STREAMCHECK_YOUTUBE_API_KEY</code> or <code>STREAMCHECK_COMICVINE_KEY</code> and they override anything typed here.</p>`,
  },
  {
    title: "TMDb (video)",
    body: () => `<p>For Films &amp; TV availability:</p><ol>
   <li>Create a free account at <a href="https://www.themoviedb.org/signup" target="_blank" rel="noopener">themoviedb.org</a></li>
   <li>Open <a href="https://www.themoviedb.org/settings/api" target="_blank" rel="noopener">API settings</a> and copy the <b>API Key (v3 auth)</b></li>
   <li>Paste it below and test.</li></ol>
  ${config.env_secrets?.api_key ? '<p class="muted">A TMDb key is already supplied via STREAMCHECK_TMDB_API_KEY.</p>' : ""}
  <div class="row"><label>API key</label><input id="wizApiKey" type="password" value="${esc($("apiKey").value || "")}"></div>
  <button class="btn sm" id="wizTestTmdb">Test TMDb key</button>`,
    setup: () => {
      $("wizTestTmdb").onclick = async () => {
        wizResults.tmdb = await wizTest("/api/credentials/test/tmdb", {
          api_key: $("wizApiKey").value,
        });
      };
    },
  },
  {
    title: "Spotify",
    body: () => `<p>For confirmed Spotify (music + audiobooks) matches:</p><ol>
   <li>Open the <a href="https://developer.spotify.com/dashboard" target="_blank" rel="noopener">Spotify Developer Dashboard</a> and create an app (“StreamCheck”)</li>
   <li>Set its Redirect URI to <code>http://127.0.0.1:${location.port || 8766}/callback</code></li>
   <li>Copy the Client ID and Client Secret below and test.</li></ol>
  <p class="muted">Without these, Spotify appears as a search link instead of a confirmed match.</p>
  ${config.env_secrets?.spotify_client_id ? '<p class="muted">Spotify credentials are already supplied via environment variables.</p>' : ""}
  <div class="row"><label>Client ID</label><input id="wizSpotId" type="password" value="${esc($("spotifyId").value || "")}"></div>
  <div class="row"><label>Client secret</label><input id="wizSpotSecret" type="password" value="${esc($("spotifySecret").value || "")}"></div>
  <div class="row"><label>Market</label><select id="wizSpotMarket">${["GB", "US", "CA", "AU", "IE", "DE", "FR"].map((m) => `<option ${m === ($("spotifyMarket").value || "GB") ? "selected" : ""}>${m}</option>`).join("")}</select></div>
  <button class="btn sm" id="wizTestSpotify">Test Spotify credentials</button>`,
    setup: () => {
      $("wizTestSpotify").onclick = async () => {
        wizResults.spotify = await wizTest("/api/credentials/test/spotify", {
          spotify_client_id: $("wizSpotId").value,
          spotify_client_secret: $("wizSpotSecret").value,
          spotify_market: $("wizSpotMarket").value,
        });
      };
    },
  },
  {
    title: "YouTube Music",
    body: () => `<p>YouTube Music has no official public API. Two optional ways to get confirmed matches (otherwise you get a search link, which still works):</p>
  <p><b>Option A (recommended):</b> install the free <code>ytmusicapi</code> package:</p>
  <button class="btn sm" id="wizInstallYt">Install ytmusicapi</button>
  <p style="margin-top:12px"><b>Option B:</b> a YouTube Data API v3 key from <a href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener">Google Cloud Console</a> (enable “YouTube Data API v3”, create an API key):</p>
  <div class="row"><label>YouTube key</label><input id="wizYtKey" type="password" value="${esc($("youtubeKey").value || "")}"></div>
  <button class="btn sm" id="wizTestYt">Test YouTube setup</button>`,
    setup: () => {
      $("wizInstallYt").onclick = wizInstallYt;
      $("wizTestYt").onclick = async () => {
        wizResults.youtube = await wizTest("/api/credentials/test/youtube", {
          youtube_api_key: $("wizYtKey").value,
        });
      };
    },
  },
  {
    title: "Optional keys",
    body: () => `<p>Optional extras — skip any you don't need:</p>
  <div class="row"><label>ComicVine key</label><input id="wizCvKey" type="password" value="${esc($("comicvineKey").value || "")}" placeholder="comics"></div>
  <button class="btn sm" id="wizTestCv">Test ComicVine key</button>
  <div class="row" style="margin-top:12px"><label>Trakt ID</label><input id="wizTrakt" type="password" value="${esc($("traktId").value || "")}" placeholder="optional"></div>
  <div class="row"><label>OMDb key</label><input id="wizOmdb" type="password" value="${esc($("omdbKey").value || "")}" placeholder="optional"></div>
  <p class="muted">Trakt/OMDb keys also live in the TMDb &amp; matching card.</p>`,
    setup: () => {
      $("wizTestCv").onclick = async () => {
        wizResults.comicvine = await wizTest(
          "/api/credentials/test/comicvine",
          { comicvine_key: $("wizCvKey").value },
        );
      };
    },
  },
  {
    title: "Done",
    body: () => {
      const row = (label, ok, note) =>
        `<div class="stat" style="margin-bottom:6px"><b>${ok ? "✓" : "—"} ${label}</b> <span class="muted">${esc(note || "")}</span></div>`;
      return `<p>Summary — press <b>Save &amp; finish</b> to store everything:</p>
  ${row("TMDb (video)", !!$("apiKey").value || !!config.env_secrets?.api_key, wizResults.tmdb?.message || "")}
  ${row("Spotify", !!$("spotifyId").value || !!config.env_secrets?.spotify_client_id, wizResults.spotify?.message || "")}
  ${row("YouTube Music", !!wizResults.youtube?.ok || !!$("youtubeKey").value, "search links work without either")}
  ${row("ComicVine", !!$("comicvineKey").value, wizResults.comicvine?.message || "optional")}`;
    },
  },
];
function renderWizard() {
  const step = WIZ_STEPS[wizStep];
  showModal(
    "Setup wizard",
    `<div class="wiz-steps">${WIZ_STEPS.map((s, i) => `<span class="chip ${i === wizStep ? "active" : ""}">${i + 1}. ${esc(s.title)}</span>`).join("")}</div>
  <div class="wiz-body">${step.body()}</div>
  <div id="wizMsg" class="muted" role="status" aria-live="polite"></div>
  <div style="display:flex;gap:8px;margin-top:16px;align-items:center">
   ${wizStep > 0 ? '<button class="btn sm" id="wizBack">← Back</button>' : ""}
   <span style="flex:1"></span>
   ${wizStep < WIZ_STEPS.length - 1 ? '<button class="btn sm" id="wizSkip">Skip</button><button class="btn primary sm" id="wizNext">Next →</button>' : '<button class="btn primary sm" id="wizFinish">Save &amp; finish</button>'}
  </div>`,
  );
  if (step.setup) step.setup();
  if ($("wizBack"))
    $("wizBack").onclick = () => {
      wizCollect(wizStep);
      wizStep--;
      renderWizard();
    };
  if ($("wizSkip"))
    $("wizSkip").onclick = () => {
      wizCollect(wizStep);
      wizStep++;
      renderWizard();
    };
  if ($("wizNext"))
    $("wizNext").onclick = () => {
      wizCollect(wizStep);
      wizStep++;
      renderWizard();
    };
  if ($("wizFinish"))
    $("wizFinish").onclick = async () => {
      wizCollect(4);
      await saveConfig();
      await loadConfig();
      closeModal();
      toast("Wizard settings saved");
    };
}
function openWizard() {
  wizStep = 0;
  for (const k of Object.keys(wizResults)) delete wizResults[k];
  renderWizard();
}

$("scanBtn").onclick = doScan;
$("pauseBtn").onclick = togglePause;
$("themeBtn").onclick = async () => {
  const order = ["Dark", "Light", "System"];
  themeMode = order[(order.indexOf(themeMode) + 1) % order.length];
  applyTheme();
  await saveConfig();
  toast("Theme: " + themeMode);
};
$("settingsBtn").onclick = () => {
  showStep(document.body.dataset.step === "1" ? 2 : 1);
};
$("stepBtn1").onclick = () => showStep(1);
$("stepBtn2").onclick = () => showStep(2);
$("stepBtn3").onclick = () => showStep(3);
$("continueReviewBtn").onclick = () => showStep(2);
$("subsToggleBtn").onclick = async () => {
  config.subscriptions_only = !config.subscriptions_only;
  await saveConfig();
  refreshStepper(lastState);
  loadResults();
  toast(
    config.subscriptions_only
      ? "My Services: only your subscriptions count as streaming"
      : "All Services: any regional availability counts",
  );
};
$("regionTop").onchange = () => {
  $("region").value = $("regionTop").value;
  saveConfig();
  loadResults();
};
$("region").addEventListener("change", () => {
  $("regionTop").value = $("region").value;
});
$("wizardBtn").onclick = openWizard;
$("browseBtn").onclick = () => browse();
$("serverBtn").onclick = showServer;
$("optimizeBtn").onclick = showOptimizer;
$("showsBtn").onclick = showShows;
$("healthBtn").onclick = showHealth;
$("errorsBtn").onclick = async () => {
  const d = await api("/api/errors");
  showModal(
    "Persistent error log",
    d.lines.length
      ? `<pre>${esc(d.lines.join(""))}</pre><p class="muted">${esc(d.path)}</p>`
      : '<p class="muted">No errors recorded.</p>',
  );
};
$("imdbBtn").onclick = async () => {
  const r = await api("/api/imdb/status");
  if (r.installed) {
    toast(`Dataset already installed (${r.size_mb.toFixed(0)} MB)`);
    return;
  }
  const s = await api("/api/imdb/download", { method: "POST" });
  toast(
    s.message ||
      (s.ok ? "Download started; watch the status bar." : "Could not start"),
  );
};
$("tableBtn").onclick = () => setView("table");
$("gridBtn").onclick = () => setView("grid");
setView("table");
$("exportBtn").onclick = () => {
  location.href =
    "/api/export?fmt=" + $("exportFmt").value + "&library=" + libraryKind;
};
$("clearBtn").onclick = async () => {
  await api("/api/clear", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ library: libraryKind }),
  });
  rows = [];
  renderTable();
  renderGrid();
  toast("Cleared");
  undoMode = "clear";
  $("undoBtn").style.display = "inline-block";
};
$("confirmBtn").onclick = async () => {
  if (!selected.size) {
    toast("Select rows first");
    return;
  }
  const r = await api("/api/results/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths: [...selected] }),
  });
  toast(`Confirmed ${r.confirmed} row(s)`);
  undoMode = "confirm";
  $("undoBtn").style.display = "inline-block";
  loadResults();
};
$("undoBtn").onclick = async () => {
  try {
    if (undoMode === "clear") {
      const r = await api("/api/clear/undo", { method: "POST" });
      toast(`Restored ${r.restored} row(s)`);
    } else if (undoMode === "confirm") {
      const r = await api("/api/results/unconfirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      toast(`Unconfirmed ${r.restored} row(s)`);
    }
  } catch (e) {
    toast("Undo failed: " + e.message);
  }
  undoMode = null;
  $("undoBtn").style.display = "none";
  loadResults();
};
$("search").addEventListener("input", () => {
  clearTimeout(window._t);
  window._t = setTimeout(loadResults, 250);
});
$("typeFilter").onchange = () => loadResults();
$("serviceFilter").onchange = () => loadResults();
$("pageSize").onchange = () => loadResults();
$("notifyDone").addEventListener("change", () => {
  if ($("notifyDone").checked && "Notification" in window)
    Notification.requestPermission().catch(() => {});
});
$("prevPage").onclick = () => {
  if (page > 0) {
    page--;
    loadResults(false);
  }
};
$("nextPage").onclick = () => {
  page++;
  loadResults(false);
};
document.querySelectorAll("#chips .chip").forEach(
  (b) =>
    (b.onclick = () => {
      const f = b.dataset.f;
      filters[f] = !filters[f];
      b.classList.toggle("active", filters[f]);
      loadResults();
    }),
);
document.querySelectorAll("th[data-s]").forEach(
  (th) =>
    (th.onclick = () => {
      const k = th.dataset.s;
      sortDir = sortKey === k ? -sortDir : 1;
      sortKey = k;
      loadResults();
    }),
);
[
  "source",
  "folder",
  "apiKey",
  "region",
  "workers",
  "exclude",
  "offline",
  "enrich",
  "tvmaze",
  "anilist",
  "anidb",
  "imdbOffline",
  "omdbKey",
  "thetvdbKey",
  "traktId",
  "osKey",
  "reqPerMin",
  "reviewThreshold",
  "currency",
  "budget",
  "maxServices",
  "spotifyId",
  "spotifySecret",
  "spotifyMarket",
  "youtubeKey",
  "comicvineKey",
  "useSpotify",
  "useYTMusic",
  "useDeezer",
  "useAppleMusic",
  "useMusicBrainz",
  "checkAudible",
  "checkSpotifyAB",
  "checkAppleBooks",
  "checkGoogleBooks",
  "checkKindle",
  "checkKobo",
  "checkKindleComics",
  "checkGooglePlayBooks",
  "checkKoboComics",
  "shortCircuitIsrc",
  "scheduleEnabled",
  "scheduleTime",
  "scheduleLibrary",
  "notifyDone",
].forEach((id) => $(id).addEventListener("change", saveConfig));
$("libraryKind").addEventListener("change", async () => {
  libraryKind = $("libraryKind").value;
  await saveConfig();
  applyLibraryKind(true);
});
(async function init() {
  document.querySelectorAll(".row").forEach((row) => {
    const l = row.querySelector("label"),
      c = row.querySelector("input,select");
    if (l && c && !c.getAttribute("aria-label"))
      c.setAttribute("aria-label", l.textContent.trim());
  });
  try {
    await loadConfig();
  } catch (e) {
    showLogin();
    return;
  }
  const urlp = new URLSearchParams(location.search);
  const urlLib = urlp.get("library");
  if (["video", "music", "audiobook", "comic"].includes(urlLib)) {
    libraryKind = urlLib;
    $("libraryKind").value = urlLib;
  }
  applyLibraryKind(false);
  if (
    urlp.get("type") &&
    [...$("typeFilter").options].some((o) => o.value === urlp.get("type"))
  )
    $("typeFilter").value = urlp.get("type");
  if (urlp.get("q")) $("search").value = urlp.get("q");
  for (const f of ["streaming", "review", "duplicates"]) {
    if (urlp.get(f) === "1") {
      filters[f] = true;
      document.querySelector(`.chip[data-f="${f}"]`)?.classList.add("active");
    }
  }
  if (urlp.get("view") === "grid") setView("grid");
  if (urlp.get("size")) {
    $("pageSize").value = urlp.get("size");
  }
  page = parseInt(urlp.get("page") || "0") || 0;
  urlStateReady = true;
  connectEvents();
  const s = await api("/api/status");
  applyState(s);
  const urlStep = parseInt(urlp.get("step") || "0") || 0;
  if (urlStep >= 1 && urlStep <= 3) showStep(urlStep);
  else
    showStep(
      Object.values(s.counts || {}).some((v) => v > 0) || config.api_key || config.spotify_client_id
        ? 2
        : 1,
    );
  if (
    urlp.get("service") &&
    [...$("serviceFilter").options].some((o) => o.value === urlp.get("service"))
  )
    $("serviceFilter").value = urlp.get("service");
  const count = (s.counts && s.counts[libraryKind]) || s.results || 0;
  if (count) loadResults();
  if (
    !config.api_key &&
    !config.spotify_client_id &&
    !config.env_secrets?.api_key &&
    !config.env_secrets?.spotify_client_id
  )
    toast("Tip: open the Setup wizard (in Source) to add credentials");
})();
