const $ = (id) => document.getElementById(id);
let config = {},
  rows = [],
  sortKey = "",
  sortDir = 1,
  view = "table",
  selected = new Set();
let themeMode = "Dark",
  knownServices = [],
  knownCodecs = [],
  pendingUrlService = null,
  pendingUrlCodec = null,
  serviceTouched = false,
  codecTouched = false;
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
  if (!h) return;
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
  document.body.classList.remove("utility-open");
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
async function drillToQueue(bucket, filepath) {
  queue = bucket;
  page = 0;
  document
    .querySelectorAll(".rail-item[data-queue]")
    .forEach((b) => b.classList.toggle("active", b.dataset.queue === bucket));
  showStep(2);
  await loadResults();
  if (filepath) {
    const idx = displayRows.findIndex((r) => r.filepath === filepath);
    if (idx >= 0) selectRow(idx);
  }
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
    if (!d.total) {
      el.innerHTML = `<div class="empty"><h2>No titles scanned yet</h2>
        <p>Run a scan to build your availability report — matches, sizes and streaming verdicts will appear here.</p>
        <button class="btn primary sm" id="reportScanBtn">Go to Sources &amp; Scan →</button></div>`;
      $("reportScanBtn").onclick = () => showStep(1);
      return;
    }
    const shelfHtml = (bucket) => {
      const items = (d.shelves || {})[bucket] || [];
      if (!items.length) return "";
      return `<section class="shelf"><h3>${esc(bucketLabel[bucket] || bucket)} <span class="muted">— largest first</span></h3><div class="shelf-row">
      ${items
        .map((it) => {
          const art = proxyArt(it.artwork);
          const plats = (it.platforms || []).slice(0, 3).join(" · ");
          return `<button type="button" class="shelf-card" data-drill="${esc(bucket)}" data-filepath="${esc(it.filepath || "")}">
        ${art ? `<img loading="lazy" src="${esc(art)}" alt="">` : '<div class="shelf-thumb">◈</div>'}
        <span class="shelf-title">${esc(it.title || "")}</span>
        <span class="shelf-meta mono">${esc(it.year || "")} · ${fmtBytes(it.bytes)}${it.format ? " · " + esc(it.format) : ""}</span>
        ${plats ? `<span class="shelf-plats">${esc(plats)}</span>` : ""}
      </button>`;
        })
        .join("")}
      </div></section>`;
    };
    el.innerHTML = `<div class="report-banner"><div><h2>Availability Report</h2>
      <p><b>${d.total} titles</b> scanned in ${esc(d.region)} region · <b>${fmtBytes(d.reclaimable_bytes)}</b> safe to free up</p>
      <p class="muted">Last updated ${esc(d.last_updated || "—")}</p></div>
      <div style="display:flex;gap:8px"><button class="btn sm" id="reportCsvBtn">Export CSV</button><button class="btn sm" id="reportPdfBtn">Export PDF</button></div></div>
      ${d.buckets.needs_review?.count ? `<div class="warnbox" style="display:flex;gap:10px;align-items:center;flex-wrap:wrap"><span><b>${d.buckets.needs_review.count} items need review</b> before their verdicts can be trusted.</span><button class="btn sm" data-drill="needs_review">Review them →</button></div>` : ""}
      <div class="report-buckets">
      ${Object.entries(d.buckets)
        .map(
          ([b, v]) =>
            `<button type="button" class="stat report-bucket" data-drill="${esc(b)}"><b>${bucketLabel[b] || b}</b><span class="mono">${v.count} items · ${fmtBytes(v.bytes)}</span></button>`,
        )
        .join("")}
      ${d.duplicates ? `<button type="button" class="stat report-bucket" data-drill="duplicates"><b>Duplicates</b><span class="mono">${d.duplicates} items</span></button>` : ""}
      </div>
      ${shelfHtml("safe_to_delete")}
      ${shelfHtml("rent_or_buy")}
      ${shelfHtml("keep_local")}
      ${
        (d.history || []).length >= 2
          ? `<div class="stat" style="margin-top:16px"><b>Library growth since previous scan</b><span class="mono"> ${
              d.history[d.history.length - 1].count - d.history[0].count >= 0 ? "+" : ""
            }${d.history[d.history.length - 1].count - d.history[0].count} files · ${
              d.history[d.history.length - 1].bytes - d.history[0].bytes >= 0 ? "+" : "−"
            }${fmtBytes(Math.abs(d.history[d.history.length - 1].bytes - d.history[0].bytes))}</span></div>`
          : ""
      }`;
    $("reportCsvBtn").onclick = () => {
      location.href = "/api/export?fmt=csv&library=" + libraryKind;
    };
    $("reportPdfBtn").onclick = () => {
      location.href = "/api/report/pdf?library=" + libraryKind;
    };
    el.querySelectorAll("[data-drill]").forEach((b) => {
      b.onclick = () => drillToQueue(b.dataset.drill, b.dataset.filepath || null);
    });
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
  set("scanFound", s.scanning ? s.total || s.current || stats.total || 0 : stats.total || 0);
  set("scanMatched", stats.matched || 0);
  set("scanReview", stats.review || 0);
  set("scanErrors", stats.errors || 0);
  const line = $("scanProgressLine");
  if (line) {
    if (s.scanning) {
      const stageLabel =
        { collect: "Scanning files", prepare: "Grouping & fingerprinting", process: "Checking streaming availability" }[
          s.stage || ""
        ] || "Working";
      let elapsed = "";
      const startedMs = s.started ? Date.parse(s.started) : NaN;
      if (!Number.isNaN(startedMs)) {
        const secs = Math.max(0, Math.floor((Date.now() - startedMs) / 1000));
        elapsed = ` · ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
      }
      const shownCurrent = s.total ? Math.min(s.current || 0, s.total) : s.current || 0;
      line.textContent = `${stageLabel} · ${shownCurrent}/${s.total || "…"} · ${s.filename || ""}${elapsed}`;
    } else if (s.finished) {
      line.textContent = `Last scan finished ${String(s.finished).slice(11, 19)}`;
    } else {
      line.textContent = "";
    }
  }
  const btn = $("continueReviewBtn");
  if (btn)
    btn.style.display =
      !s.scanning && (stats.total || 0) > 0 ? "block" : "none";
}
function applyLibraryKind(reload = true) {
  const k = libraryKind;
  // Service/codec options are per-library; reset so the previous library's
  // values don't linger in the filters.
  knownServices = [];
  knownCodecs = [];
  const sf = $("serviceFilter");
  if (sf) sf.innerHTML = "<option>All services</option>";
  const cf = $("codecFilter");
  if (cf) cf.innerHTML = "<option>All codecs</option>";
  $("musicCard").style.display = k === "music" ? "block" : "none";
  $("audiobookCard").style.display = k === "audiobook" ? "block" : "none";
  $("comicCard").style.display = k === "comic" ? "block" : "none";
  $("tmdbCard").style.display = k === "video" ? "block" : "none";
  const showsLabel =
    $("showsBtn").querySelector(".rail-label") || $("showsBtn");
  showsLabel.textContent = {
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
    upgradeRes: "upgrade_min_resolution",
    upgradeBitrate: "upgrade_min_bitrate_kbps",
    webhookUrl: "webhook_url",
    apiKey: "api_key",
    region: "region",
    workers: "workers",
    exclude: "exclude_keywords",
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
    lastfmUser: "lastfm_user",
    lastfmKey: "lastfm_api_key",
  }))
    $(id).value = config[key] ?? $(id).value;
  $("source").value = config.source || "Folder";
  if (config.folders?.length) $("folder").value = config.folders.join("; ");
  buildSmartOptions();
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
  $("scheduleVerify").checked = !!config.schedule_verify;
  themeMode = ["Dark", "Light", "Glass", "Industrial", "Blueprint", "System"].includes(config.theme)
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
    lastfmKey: "lastfm_api_key",
  })) {
    if (envFlags[flag]) {
      const el = $(id);
      if (el) el.placeholder = "Set via environment variable";
    }
  }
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
    folder: $("folder").value.split(";").map((s) => s.trim()).filter(Boolean)[0] || $("folder").value,
    folders: $("folder").value.split(";").map((s) => s.trim()).filter(Boolean),
    upgrade_min_resolution: $("upgradeRes")?.value || "",
    upgrade_min_bitrate_kbps: parseInt($("upgradeBitrate")?.value || 0) || 0,
    webhook_url: $("webhookUrl")?.value.trim() || "",
    smart_collections: config.smart_collections || [],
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
    theme: themeMode,
    my_subscriptions: config.my_subscriptions || [],
    subscriptions_only: !!config.subscriptions_only,
    short_circuit_isrc: $("shortCircuitIsrc").checked,
    schedule_enabled: $("scheduleEnabled").checked,
    schedule_time: $("scheduleTime").value || "03:00",
    schedule_library: $("scheduleLibrary").value,
    notify_done: $("notifyDone").checked,
    schedule_verify: $("scheduleVerify")?.checked || false,
    lastfm_user: $("lastfmUser")?.value || "",
    lastfm_api_key: $("lastfmKey")?.value || "",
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
async function loadResults(reset = true) {
  if (reset) page = 0;
  const p = new URLSearchParams(),
    s = $("search").value.trim();
  if (s) p.set("search", s);
  p.set("library", libraryKind);
  p.set("type", $("typeFilter").value);
  p.set("service", $("serviceFilter").value);
  const codecSel = $("codecFilter")?.value;
  if (codecSel && codecSel !== "All codecs") p.set("codec", codecSel);
  if (filters.streaming) p.set("streaming", "1");
  if (filters.review) p.set("review", "1");
  if (filters.duplicates) p.set("duplicates", "1");
  if (queue !== "all") p.set("queue", queue);
  if (sortKey) {
    p.set("sort", sortKey);
    p.set("dir", String(sortDir));
  }
  // Queue-text filtering is client-side, so fetch the full set while a
  // queue filter is active (otherwise it would only search the current page).
  const ps = queueFilterText ? "all" : $("pageSize") ? $("pageSize").value : "all";
  const completeSet = ps === "all";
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
  updateServiceOptions(
    rows.flatMap((r) => [
      ...(r.streaming_names || []),
      ...(r.rent_buy_names || []),
      ...(r.provider_names || []),
      ...((r.music_providers || r.audio_providers || r.comic_providers || r.providers_list || []).map(
        (h) => h?.name,
      ).filter(Boolean)),
    ]),
    completeSet,
  );
  updateCodecOptions(rows.map((r) => r.codec), completeSet);
  if (reset) {
    selected.clear();
    queueRendered = 400;
  }
  cursor = displayRowsFor(rows).length ? Math.min(Math.max(cursor, 0), displayRowsFor(rows).length - 1) : -1;
  renderQueue();
  if (cursor >= 0) selectRow(cursor, { keepScroll: true });
  else renderInspector(null);
  refreshRail();
  syncUrl();
  window.StreamCheckFeatures?.refreshProgress?.();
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
    const cv = $("codecFilter")?.value;
    if (cv && cv !== "All codecs") p.set("codec", cv);
    const q = $("search")?.value.trim();
    if (q) p.set("q", q);
    for (const [k, v] of Object.entries(filters)) if (v) p.set(k, "1");
    if (view !== "table") p.set("view", view);
    if (queue !== "all") p.set("queue", queue);
    if (density === "flat") p.set("density", "flat");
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

// --- Three-pane workspace (redesign Phase 3) ---
let queue = "all",
  density = "grouped",
  cursor = -1,
  displayRows = [],
  queueFilterText = "",
  inspectorRow = null,
  inspectorCandidates = [],
  inspectorSelCand = null,
  inspGen = 0,
  undoPaths = [],
  undoActionId = null,
  queueRendered = 400,
  queueObserver = null;
const candCache = new Map();
const QUEUE_LABELS = {
  all: "All Media",
  safe_to_delete: "Safe to Delete",
  rent_or_buy: "Rent or Buy Only",
  keep_local: "Keep Local",
  needs_review: "Needs Review",
  duplicates: "Duplicates",
  error: "Errors",
  changes: "Availability Changes",
  upgrades: "Upgrade Candidates",
  orphans: "Orphans (missing files)",
  unwatched: "Unwatched",
  stale_unwatched: "Stale Unwatched (3y+)",
};
function middlTruncate(s, n = 36) {
  s = String(s || "");
  if (s.length <= n) return s;
  const head = Math.ceil(n * 0.4),
    tail = n - head - 1;
  return s.slice(0, head) + "…" + s.slice(-tail);
}
function rowParent(r) {
  if (libraryKind === "music") return r.album || "";
  if (libraryKind === "audiobook") return r.series || r.author || "";
  if (libraryKind === "comic") return r.series || "";
  return "";
}
function rowMeta(r) {
  if (libraryKind === "music")
    return `${fmtDuration(r.duration_sec)} · ${esc(r.codec || "")}`;
  if (libraryKind === "audiobook")
    return `${fmtDuration(r.duration_sec)} · ${esc(r.chapters || 0)} chapters`;
  if (libraryKind === "comic")
    return `${esc(r.page_count || 0)} pages · ${esc(r.codec || "")}`;
  return `${esc(r.resolution || "—")} · ${esc(r.codec || "")}`;
}
function dotClass(r) {
  return (
    {
      safe_to_delete: "safe",
      rent_or_buy: "rent",
      keep_local: "keep",
      needs_review: "warn",
      error: "error",
    }[r.decision || "keep_local"] || "keep"
  );
}
function dotLabel(r) {
  return (
    {
      safe_to_delete: "Safe to Delete",
      rent_or_buy: "Rent or Buy Only",
      keep_local: "Keep Local",
      needs_review: "Needs Review",
      error: "Error",
    }[r.decision || "keep_local"] || "Keep Local"
  );
}
function displayRowsFor(list) {
  let out = [...list];
  if (queueFilterText) {
    const q = queueFilterText.toLowerCase();
    out = out.filter((r) =>
      `${r.matched || ""} ${r.title || ""} ${r.artist || ""} ${r.author || ""} ${r.series || ""} ${r.album || ""} ${r.filepath || ""}`
        .toLowerCase()
        .includes(q),
    );
  }
  return out;
}
function queueRowHtml(r, idx) {
  const art = proxyArt(LIBRARY_VIEWS[libraryKind].artwork(r));
  const parent = rowParent(r);
  return `<div class="qrow ${idx === cursor ? "sel" : ""}" role="option" aria-selected="${idx === cursor}" tabindex="0" data-idx="${idx}" onclick="selectRow(${idx})" ondblclick="openRow(${idx})">
  <input type="checkbox" class="qcheck" data-pick="${esc(r.filepath)}" ${selected.has(r.filepath) ? "checked" : ""} aria-label="Select ${esc(r.matched || r.title)}">
  ${art ? `<img class="qthumb" loading="lazy" src="${esc(art)}" alt="">` : '<div class="qthumb placeholder">◈</div>'}
  <div class="qmain">
    <div class="qtitle">${esc(r.matched || r.title)}${r.user_locked ? ' <span title="Locked Keep Local">🔒</span>' : ""}</div>
    <div class="qmeta mono">${esc(r.year || "")} · ${fmtBytes(r.file_size)} · ${rowMeta(r)}${r.stale ? ' · <span class="pill review">stale</span>' : ""}</div>
    <div class="qpath mono" title="${esc(r.filepath)}">${esc(middlTruncate(r.filepath))}</div>
    ${parent ? `<div class="qparent">${esc(parent)}</div>` : ""}
  </div>
  <span class="dot ${dotClass(r)}" title="${esc(dotLabel(r))}">${r.decision === "keep_local" ? "🔒" : ""}</span>
 </div>`;
}
function queueEmptyText() {
  if (queue === "needs_review")
    return 'Queue clear — 0 items need review · <button class="btn sm" onclick="showStep(3)">View Availability Report →</button>';
  if (queue === "error") return "No errors — nothing failed in the last scan.";
  if (queue === "duplicates") return "No duplicates found in this library.";
  if (queue === "safe_to_delete")
    return "Nothing is safe to delete yet — items streaming on your subscribed services will appear here.";
  if (queue === "rent_or_buy")
    return "Nothing is rent-or-buy only right now — everything here is streaming on your services, kept local, or waiting review.";
  if (queue === "keep_local")
    return "Nothing is marked Keep Local yet — lock a file with Keep Local (L key or button) and it will be pinned here, safe from Safe-to-Delete verdicts.";
  if (queue === "changes")
    return "No availability changes since the previous scan — provider changes are tracked from your second scan onwards.";
  if (queue === "upgrades")
    return "No upgrade candidates — set an upgrade quality gate in Sources & Scan (upgrade min resolution/bitrate) to populate this queue.";
  if (queue === "orphans")
    return "No orphaned entries — every indexed file still exists at its scanned path.";
  if (queue === "unwatched" || queue === "stale_unwatched") {
    if (libraryKind !== "video")
      return "Watch history (watched / last watched) is only tracked for Films & TV scans from Plex/Jellyfin — this library has no watch data.";
    return queue === "unwatched"
      ? "Everything here has been watched."
      : "Nothing has been sitting unwatched for 3+ years.";
  }
  return LIBRARY_VIEWS[libraryKind].empty;
}
function renderQueue() {
  const listEl = $("queueList");
  if (!listEl) return;
  displayRows = displayRowsFor(rows);
  if (view === "grid") {
    listEl.style.display = "none";
    $("gridView").style.display = "grid";
    renderGrid();
  } else {
    $("gridView").style.display = "none";
    listEl.style.display = "block";
    if (!displayRows.length) {
      listEl.innerHTML = `<div class="empty">${queueEmptyText()}</div>`;
    } else {
      // Build the full chunk list, then render only a window of it so huge
      // libraries don't create 15k DOM nodes up front. Scrolling near the
      // bottom (sentinel) grows the window.
      const parts = [];
      if (density === "grouped" && queue === "all") {
        const bucketOrder = [
          "safe_to_delete",
          "rent_or_buy",
          "keep_local",
          "needs_review",
          "error",
        ];
        for (const b of bucketOrder) {
          const brows = displayRows
            .map((r, i) => [r, i])
            .filter(([r]) => (r.decision || "keep_local") === b);
          if (!brows.length) continue;
          const bytes = brows.reduce((a, [r]) => a + (+r.file_size || 0), 0);
          parts.push(`<div class="group-head">${esc(QUEUE_LABELS[b] || b)} — ${fmtBytes(bytes)}</div>`);
          let lastParent = "";
          for (const [r, i] of brows) {
            const parent = rowParent(r);
            if (parent && parent !== lastParent) {
              parts.push(`<div class="parent-head">${esc(parent)}</div>`);
              lastParent = parent;
            }
            parts.push(queueRowHtml(r, i));
          }
        }
      } else if (density === "grouped") {
        let lastParent = "";
        displayRows.forEach((r, i) => {
          const parent = rowParent(r);
          if (parent && parent !== lastParent) {
            parts.push(`<div class="parent-head">${esc(parent)}</div>`);
            lastParent = parent;
          }
          parts.push(queueRowHtml(r, i));
        });
      } else {
        displayRows.forEach((r, i) => parts.push(queueRowHtml(r, i)));
      }
      const limit = Math.max(queueRendered, cursor + 500);
      const shown = parts.slice(0, limit);
      listEl.innerHTML =
        shown.join("") +
        (parts.length > shown.length
          ? '<div id="queueSentinel" class="muted" style="padding:10px;text-align:center">Loading more…</div>'
          : "");
      const sentinel = $("queueSentinel");
      if (sentinel && window.IntersectionObserver) {
        queueObserver?.disconnect();
        queueObserver = new IntersectionObserver(
          (entries) => {
            if (entries.some((e) => e.isIntersecting)) {
              queueRendered += 400;
              renderQueue();
            }
          },
          { root: listEl, rootMargin: "600px" },
        );
        queueObserver.observe(sentinel);
      }
    }
  }
  updateQueueHead();
  updateBulkBar();
  listEl.querySelectorAll("[data-pick]").forEach((c) => {
    c.onclick = (e) => {
      e.stopPropagation();
      const p = c.dataset.pick;
      c.checked ? selected.add(p) : selected.delete(p);
      updateBulkBar();
    };
  });
}
function renderTable() {
  renderQueue();
}
function updateQueueHead() {
  syncText("queueTitle", QUEUE_LABELS[queue] || queue);
  const bytes = displayRows.reduce((a, r) => a + (+r.file_size || 0), 0);
  syncText("queueSub", `${displayRows.length} of ${totalRows} items · ${fmtBytes(bytes)}`);
}
function syncText(id, v) {
  const el = $(id);
  if (el) el.textContent = v;
}
function updateBulkBar() {
  const bar = $("bulkBar");
  if (!bar) return;
  bar.hidden = selected.size === 0;
  syncText("bulkCount", `${selected.size} selected`);
}
async function refreshRail() {
  try {
    const d = await api("/api/report?library=" + libraryKind);
    syncText("countAll", d.total);
    syncText("countSafe", d.buckets.safe_to_delete.count);
    syncText("bytesSafe", fmtBytes(d.buckets.safe_to_delete.bytes));
    syncText("countRent", d.buckets.rent_or_buy.count);
    syncText("countKeep", d.buckets.keep_local.count);
    syncText("countReview", d.buckets.needs_review.count);
    syncText("countErr", d.buckets.error.count);
    syncText("countDup", d.duplicates ?? rows.filter((r) => r.duplicate).length);
    syncText("countChanges", d.changes ?? "");
    syncText("countUpgrades", d.upgrades?.count ?? "");
    syncText("countOrphans", d.orphans ?? "");
    syncText("countUnwatched", d.unwatched ?? "");
    syncText("countStale", d.stale_unwatched ?? "");
  } catch (_) {}
}
function showUndoBtn() {
  $("undoBtn").style.display = "inline-block";
}
async function setDecisionPaths(paths, mode, candidateId = null) {
  const r = await api("/api/decisions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths, library: libraryKind, decision: mode, candidate_id: candidateId }),
  });
  toast(
    mode === "keep_local"
      ? "Locked as Keep Local"
      : mode === "confirmed"
        ? "Match confirmed"
        : "Decision cleared",
  );
  if (mode) {
    undoMode = "decision";
    undoPaths = [...paths];
    showUndoBtn();
  }
  loadResults();
  return r;
}
async function downloadSelectedCsv() {
  const resp = await fetch("/api/export/selected", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
    body: JSON.stringify({ paths: [...selected], library: libraryKind, fmt: "csv" }),
  });
  if (!resp.ok) {
    toast("Export failed");
    return;
  }
  const blob = await resp.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `streamcheck-${libraryKind}-selected.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}
async function recheckPaths(paths) {
  if (!paths.length) return;
  toast(`Re-checking ${paths.length} item(s)…`);
  const r = await api("/api/recheck", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths, library: libraryKind, cfg: collectConfig() }),
  });
  for (const p of paths) candCache.delete(libraryKind + "|" + p);
  toast(`Re-checked ${r.updated} item(s)`);
  loadResults();
}
async function openQuarantine(paths) {
  if (!paths.length) {
    toast("Select at least one item first");
    return;
  }
  let dry;
  try {
    dry = await api("/api/quarantine", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths, dry_run: true }),
    });
  } catch (e) {
    toast("Quarantine preview failed: " + e.message);
    return;
  }
  showModal(
    "Move to quarantine?",
    `<p>These files will be <b>moved</b> out of your library into the quarantine folder (nothing is permanently deleted; everything can be restored with Undo).</p>
   <p><b>${dry.count} files · ${fmtBytes(dry.bytes)}</b> will be freed for re-download/streaming.</p>
   <pre>${esc(dry.items.slice(0, 20).map((i) => `${middlTruncate(i.path, 70)} (${fmtBytes(i.bytes)})`).join("\n"))}</pre>
   ${dry.items.length > 20 ? `<p class="muted">…and ${dry.items.length - 20} more</p>` : ""}
   <div style="display:flex;gap:8px;margin-top:14px">
     <button class="btn sm danger" id="qConfirm">Move to quarantine</button>
     <button class="btn sm ghost" onclick="closeModal()">Cancel</button>
   </div>`,
  );
  $("qConfirm").onclick = async () => {
    try {
      const r = await api("/api/quarantine", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paths, confirm: true }),
      });
      undoMode = "quarantine";
      undoActionId = r.action_id;
      showUndoBtn();
      closeModal();
      toast(`Quarantined ${r.count} item(s) · ${fmtBytes(r.bytes)}`);
      if (document.body.classList.contains("utility-open")) showAnalyser();
      else loadResults();
    } catch (e) {
      toast("Quarantine failed: " + e.message);
    }
  };
}
async function openDelete(paths) {
  if (!paths.length) {
    toast("Select at least one item first");
    return;
  }
  let dry;
  try {
    dry = await api("/api/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths }),
    });
  } catch (e) {
    toast("Delete preview failed: " + e.message);
    return;
  }
  showModal(
    "Delete files permanently?",
    `<p>These files will be <b>permanently deleted</b> from disk. This cannot be undone — consider Quarantine if you might want them back.</p>
   <p><b>${dry.count} files · ${fmtBytes(dry.bytes)}</b></p>
   <pre>${esc(dry.items.slice(0, 20).map((i) => `${middlTruncate(i.path, 70)} (${fmtBytes(i.bytes)})`).join("\n"))}</pre>
   ${dry.items.length > 20 ? `<p class="muted">…and ${dry.items.length - 20} more</p>` : ""}
   <div style="display:flex;gap:8px;margin-top:14px">
     <button class="btn sm danger" id="delConfirm">Delete permanently</button>
     <button class="btn sm ghost" onclick="closeModal()">Cancel</button>
   </div>`,
  );
  $("delConfirm").onclick = async () => {
    try {
      const r = await api("/api/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paths, confirm: true }),
      });
      closeModal();
      toast(`Deleted ${r.count} item(s) · ${fmtBytes(r.bytes)}${r.failed ? ` · ${r.failed} failed` : ""}`);
      selected.clear();
      if (document.body.classList.contains("utility-open")) showAnalyser();
      else loadResults();
    } catch (e) {
      toast("Delete failed: " + e.message);
    }
  };
}
function bindQueueUI() {
  document.querySelectorAll(".rail-item[data-queue]").forEach((b) => {
    b.classList.toggle("active", b.dataset.queue === queue);
    b.onclick = () => {
      queue = b.dataset.queue;
      page = 0;
      document
        .querySelectorAll(".rail-item[data-queue]")
        .forEach((x) => x.classList.toggle("active", x === b));
      loadResults();
    };
  });
  let queueFilterTimer = null;
  $("queueFilter").addEventListener("input", (e) => {
    queueFilterText = e.target.value.trim().toLowerCase();
    cursor = -1;
    renderQueue();
    // Reload the full set (debounced) so filtering searches the whole
    // queue, not just the currently loaded page.
    clearTimeout(queueFilterTimer);
    queueFilterTimer = setTimeout(() => loadResults(false), 450);
  });
  $("smartSelect").onchange = (e) => {
    if (e.target.value !== "") applySmartCollection(parseInt(e.target.value));
  };
  $("saveSmartBtn").onclick = () => saveSmartCollection();
  $("deleteSmartBtn").onclick = async () => {
    const sel = $("smartSelect");
    if (!sel || sel.value === "") {
      toast("Choose a smart collection first");
      return;
    }
    const idx = parseInt(sel.value);
    const [removed] = (config.smart_collections || []).splice(idx, 1);
    await saveConfig();
    buildSmartOptions();
    sel.value = "";
    toast("Deleted smart collection: " + (removed?.name || ""));
  };
  $("sortSelect").onchange = (e) => {
    const [k, d] = e.target.value.split(":");
    sortKey = k;
    sortDir = parseInt(d) || 1;
    loadResults();
  };
  $("densityGrouped").onclick = () => {
    density = "grouped";
    setView("table");
    renderQueue();
  };
  $("densityFlat").onclick = () => {
    density = "flat";
    setView("table");
    renderQueue();
  };
  $("densityGrid").onclick = () => {
    setView("grid");
    renderQueue();
  };
  $("bulkConfirmBtn").onclick = async () => {
    if (!selected.size) return;
    const paths = [...selected];
    await api("/api/results/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ paths }),
    });
    undoMode = "confirm";
    undoPaths = paths;
    showUndoBtn();
    await setDecisionPaths(paths, "confirmed");
  };
  $("bulkKeepBtn").onclick = () => setDecisionPaths([...selected], "keep_local");
  $("bulkExportBtn").onclick = downloadSelectedCsv;
  $("bulkRecheckBtn").onclick = () => recheckPaths([...selected]);
  $("bulkQuarantineBtn").onclick = () => openQuarantine([...selected]);
  $("bulkDeleteBtn").onclick = () => openDelete([...selected]);
  $("bulkArchiveBtn").onclick = () =>
    window.StreamCheckFeatures?.openArchive?.([...selected]);
  $("railSettingsBtn").onclick = () => showStep(1);
  $("shortcutsBtn").onclick = () => showShortcuts();
  const rr = $("regionRail");
  if (rr) {
    rr.value = $("regionTop")?.value || rr.value;
    rr.onchange = () => {
      $("regionTop").value = rr.value;
      $("region").value = rr.value;
      saveConfig();
      loadResults();
    };
  }
  decorateHelpButtons($("bulkBar"));
  bindKeyboard();
}
function showShortcuts() {
  showModal(
    "Keyboard shortcuts",
    `<table class="offers-table"><tbody>
   ${[
     ["Ctrl/Cmd + K", "Focus global search"],
     ["Ctrl/Cmd + F", "Focus queue filter"],
     ["↑ / ↓", "Move in queue"],
     ["Enter", "Confirm match (triage)"],
     ["J", "Wrong match — reject candidate"],
     ["K", "Skip to next item"],
     ["L", "Keep Local (lock)"],
     ["Ctrl/Cmd + Z", "Undo last action"],
     ["Esc", "Close dialog / go back to queue"],
     ["?", "This cheat sheet"],
   ]
     .map(([k, v]) => `<tr><td class="mono">${esc(k)}</td><td>${esc(v)}</td></tr>`)
     .join("")}
   </tbody></table><p class="muted">Single-key shortcuts are disabled while typing in a field.</p>`,
  );
}
let keyboardBound = false;
function bindKeyboard() {
  if (keyboardBound) return;
  keyboardBound = true;
  document.addEventListener("keydown", (e) => {
    const overlay = $("overlay");
    const modalOpen = overlay && overlay.style.display === "flex";
    const t = e.target;
    const typing =
      t &&
      (t.tagName === "INPUT" ||
        t.tagName === "TEXTAREA" ||
        t.tagName === "SELECT" ||
        t.isContentEditable);
    const mod = e.ctrlKey || e.metaKey;
    const key = e.key;
    if (mod && !e.shiftKey && !e.altKey && !modalOpen) {
      const lk = String(key).toLowerCase();
      if (lk === "k") {
        e.preventDefault();
        $("search")?.focus();
        $("search")?.select();
        return;
      }
      if (lk === "f") {
        e.preventDefault();
        showStep(2);
        $("queueFilter")?.focus();
        $("queueFilter")?.select();
        return;
      }
      if (lk === "z") {
        if (typing) return;
        const u = $("undoBtn");
        if (u && u.style.display !== "none") {
          e.preventDefault();
          u.click();
        }
        return;
      }
    }
    if (key === "Escape") {
      if (modalOpen) {
        e.preventDefault();
        closeModal();
        return;
      }
      if (document.body.classList.contains("inspector-open")) {
        document.body.classList.remove("inspector-open");
      }
      return;
    }
    if (typing || modalOpen || e.altKey || mod) return;
    if (key === "?") {
      e.preventDefault();
      showShortcuts();
      return;
    }
    if (document.body.dataset.step !== "2") return;
    if (key === "ArrowDown") {
      e.preventDefault();
      if (cursor < displayRows.length - 1) selectRow(cursor + 1);
      return;
    }
    if (key === "ArrowUp") {
      e.preventDefault();
      if (cursor > 0) selectRow(cursor - 1);
      return;
    }
    if (key === "Enter") {
      if (t && t.tagName === "BUTTON") return;
      if (
        inspectorRow &&
        (inspectorRow.decision || "") === "needs_review"
      ) {
        e.preventDefault();
        confirmCurrent(inspectorRow);
      }
      return;
    }
    if (!inspectorRow) return;
    const lk = String(key).toLowerCase();
    if (lk === "j") {
      if ((inspectorRow.decision || "") === "needs_review") {
        e.preventDefault();
        wrongMatch(inspectorRow);
      }
    } else if (lk === "k") {
      e.preventDefault();
      skipNext();
    } else if (lk === "l") {
      e.preventDefault();
      setDecisionPaths([inspectorRow.filepath], "keep_local");
    }
  });
}

function renderGrid() {
  const g = $("gridView");
  const v = LIBRARY_VIEWS[libraryKind];
  const limit = Math.max(queueRendered, cursor + 500);
  const slice = displayRows.slice(0, limit);
  g.innerHTML =
    slice
    .map((r) => {
      const idx = displayRows.indexOf(r);
      const artwork = proxyArt(v.artwork(r));
      return `<div class="tile" role="button" tabindex="0" aria-label="Details for ${esc(r.matched || r.title)}" onclick="detail(${idx})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();detail(${idx})}" >${artwork ? `<img loading="lazy" src="${esc(artwork)}" alt="">` : '<div style="aspect-ratio:2/3;display:flex;align-items:center;justify-content:center;color:var(--muted);font-size:28px">◈</div>'}<div><b>${esc(r.matched || r.title)}</b><br><span class="muted">${v.gridSub(r)}</span>${r.needs_review ? '<span class="pill review">review</span>' : ""}</div></div>`;
    })
    .join("") +
    (displayRows.length > slice.length
      ? `<button class="btn sm" id="gridMoreBtn" style="grid-column:1/-1">Show more tiles…</button>`
      : "");
  const moreBtn = $("gridMoreBtn");
  if (moreBtn)
    moreBtn.onclick = () => {
      queueRendered += 400;
      renderGrid();
    };
}

function setView(v) {
  view = v;
  const gridOn = v === "grid";
  const ql = $("queueList");
  if (ql) ql.style.display = gridOn ? "none" : "block";
  $("gridView").style.display = gridOn ? "grid" : "none";
  $("densityGrouped")?.classList.toggle("active", !gridOn && density === "grouped");
  $("densityFlat")?.classList.toggle("active", !gridOn && density === "flat");
  $("densityGrid")?.classList.toggle("active", gridOn);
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
function selectRow(i, opts = {}) {
  if (i < 0 || i >= displayRows.length) return;
  cursor = i;
  const listEl = $("queueList");
  const st = listEl ? listEl.scrollTop : 0;
  renderQueue();
  if (listEl && opts.keepScroll !== false) listEl.scrollTop = st;
  listEl
    ?.querySelector(`.qrow[data-idx="${i}"]`)
    ?.scrollIntoView({ block: "nearest" });
  const row = displayRows[i];
  inspectorRow = row;
  if (window.matchMedia("(max-width: 899px)").matches)
    document.body.classList.add("inspector-open");
  renderInspector(row);
}
function detail(i) {
  selectRow(i);
}
function copyPath(p) {
  if (navigator.clipboard)
    navigator.clipboard
      .writeText(p)
      .then(() => toast("Path copied"))
      .catch(() => toast("Copy failed"));
}
const PLATFORM_SEARCH = {
  netflix: (t) => `https://www.netflix.com/search?q=${t}`,
  "amazon prime video": (t) => `https://www.primevideo.com/search?k=${t}`,
  "prime video": (t) => `https://www.primevideo.com/search?k=${t}`,
  "disney plus": (t) => `https://www.disneyplus.com/search?q=${t}`,
  "disney+": (t) => `https://www.disneyplus.com/search?q=${t}`,
  "apple tv+": (t) => `https://tv.apple.com/search?term=${t}`,
  "apple tv plus": (t) => `https://tv.apple.com/search?term=${t}`,
  "apple tv": (t) => `https://tv.apple.com/search?term=${t}`,
  itunes: (t) => `https://tv.apple.com/search?term=${t}`,
  max: (t) => `https://play.max.com/search?q=${t}`,
  "hbo max": (t) => `https://play.max.com/search?q=${t}`,
  hulu: (t) => `https://www.hulu.com/search?q=${t}`,
  "bbc iplayer": (t) => `https://www.bbc.co.uk/iplayer/search?q=${t}`,
  itvx: (t) => `https://www.itvx.co.uk/search?query=${t}`,
  "itv hub": (t) => `https://www.itvx.co.uk/search?query=${t}`,
  "channel 4": (t) => `https://www.channel4.com/programmes/search?q=${t}`,
  "all 4": (t) => `https://www.channel4.com/programmes/search?q=${t}`,
  "paramount plus": (t) => `https://www.paramountplus.com/search?q=${t}`,
  peacock: (t) => `https://www.peacocktv.com/search?q=${t}`,
  crunchyroll: (t) => `https://www.crunchyroll.com/search?q=${t}`,
  mubi: (t) => `https://mubi.com/search?query=${t}`,
  "google play": (t) => `https://play.google.com/store/search?q=${t}`,
  "youtube premium": (t) => `https://www.youtube.com/results?search_query=${t}`,
  now: (t) => `https://www.nowtv.com/search?q=${t}`,
  "now tv": (t) => `https://www.nowtv.com/search?q=${t}`,
  spotify: (t) => `https://open.spotify.com/search/${t}`,
  audible: (t) => `https://www.audible.co.uk/search?keywords=${t}`,
  kobo: (t) => `https://www.kobo.com/search?query=${t}`,
};
function searchTitle(r) {
  return String(r.matched || r.title || "").replace(/\s*\(\d{4}\)\s*$/, "");
}
const PROVIDER_GROUPS_JS = {
  "netflix standard with ads": "Netflix",
  "netflix basic with ads": "Netflix",
  "netflix with ads": "Netflix",
  "amazon prime video with ads": "Prime Video",
  "prime video with ads": "Prime Video",
  "amazon prime video": "Prime Video",
  "amazon video": "Prime Video",
  "disney plus": "Disney+",
  "hbo max": "Max",
  "apple tv plus": "Apple TV+",
  "itv hub": "ITVX",
  "all 4": "Channel 4",
};
function providerGroup(name) {
  const text = String(name || "").trim();
  let key = text.toLowerCase();
  for (const suf of [" standard with ads", " basic with ads", " free with ads", " with ads"]) {
    if (key.endsWith(suf)) {
      key = key.slice(0, -suf.length);
      return (
        PROVIDER_GROUPS_JS[key] ||
        key.replace(/\b\w/g, (c) => c.toUpperCase())
      );
    }
  }
  return PROVIDER_GROUPS_JS[key] || text;
}
function platformSearchUrl(name, r) {
  const fn =
    PLATFORM_SEARCH[providerGroup(name).toLowerCase()] ||
    PLATFORM_SEARCH[String(name || "").toLowerCase()];
  return fn ? fn(encodeURIComponent(searchTitle(r))) : "";
}
function justwatchUrl(r) {
  const region = String(config.region || "GB").toUpperCase();
  const path = region === "GB" || region === "UK" ? "uk" : region.toLowerCase();
  return `https://www.justwatch.com/${path}/search?q=${encodeURIComponent(searchTitle(r))}`;
}
function offersForRow(r) {
  const groupedSubs = new Set(
    (config.my_subscriptions || []).map((s) => providerGroup(s)),
  );
  const hits =
    r.music_providers ||
    r.audio_providers ||
    r.comic_providers ||
    r.providers_list ||
    [];
  let offers;
  if (hits.length) {
    offers = hits.map((h) => ({
      provider: h.name,
      type: h.status === "found" ? "flatrate" : h.status || "flatrate",
      // Open goes to the platform itself; JustWatch links are the fallback.
      url:
        (libraryKind === "video" ? platformSearchUrl(h.name, r) : "") ||
        h.url ||
        "",
      priceFormatted: null,
      isUserSubscribed: groupedSubs.has(providerGroup(h.name)),
    }));
  } else {
    offers = [];
    for (const n of r.streaming_names || [])
      offers.push({
        provider: n,
        type: "flatrate",
        url:
          platformSearchUrl(n, r) ||
          (r.service_links || {})[n] ||
          r.url ||
          "",
        priceFormatted: null,
        isUserSubscribed: groupedSubs.has(providerGroup(n)),
      });
    for (const n of r.rent_buy_names || [])
      offers.push({
        provider: n,
        type: "rent",
        url:
          platformSearchUrl(n, r) ||
          (r.service_links || {})[n] ||
          r.url ||
          "",
        priceFormatted: null,
        isUserSubscribed: false,
      });
  }
  if (libraryKind === "video")
    offers.push({
      provider: "JustWatch",
      type: "check",
      url: justwatchUrl(r),
      priceFormatted: null,
      isUserSubscribed: false,
    });
  return offers;
}
function mediaPlayerHtml(r) {
  const p = String(r.filepath || "");
  const ext = p.includes(".") ? p.split(".").pop().toLowerCase() : "";
  const src = "/api/media?path=" + encodeURIComponent(p);
  if (["mp3", "m4a", "aac", "ogg", "opus", "wav", "flac"].includes(ext))
    return `<audio class="player" controls preload="metadata" src="${esc(src)}" onerror="this.nextElementSibling.textContent='Preview failed to load — the file may have moved, or the app needs a restart.'"></audio>
  <p class="muted player-note">Preview the actual file before deciding.</p>`;
  if (["mp4", "webm", "mov", "m4v", "mkv", "avi"].includes(ext))
    return `<video class="player" controls preload="metadata" src="${esc(src)}" onerror="this.nextElementSibling.textContent='Preview failed to load — the file may have moved, or the app needs a restart.'"></video>
  <p class="muted player-note">${
    ext === "mkv" || ext === "avi"
      ? "Some MKV/AVI files can't play in the browser — use Open Folder if nothing plays."
      : "Preview the actual file before deciding."
  }</p>`;
  if (ext === "pdf")
    return `<embed class="player-doc" src="${esc(src)}" type="application/pdf">
  <p class="muted player-note">PDF preview — page through the comic before deciding.</p>`;
  return "";
}
function localCardHtml(r) {
  const v = LIBRARY_VIEWS[libraryKind];
  const art = proxyArt(v.artwork(r));
  const ids = [
    r.tmdb_id ? `TMDb ${r.tmdb_id}` : "",
    r.isrc ? `ISRC ${r.isrc}` : "",
    r.isbn ? `ISBN ${r.isbn}` : "",
    r.asin ? `ASIN ${r.asin}` : "",
    r.musicbrainz_id ? `MBID ${r.musicbrainz_id}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const fields = [
    ...v.fields(r),
    ["File size", fmtBytes(r.file_size)],
    ["Added", String(r.first_seen || "—").slice(0, 10)],
    [
      "Last checked",
      esc(String(r.last_checked_at || r.last_seen || "—").slice(0, 16).replace("T", " ")) +
        (r.stale ? ' <span class="pill review">stale</span>' : ""),
    ],
  ];
  if (ids) fields.push(["IDs", esc(ids)]);
  return `<div class="insp-card"><h3>Local file</h3>
  ${art ? `<img src="${esc(art)}" alt="" style="width:100%;border-radius:10px;margin-bottom:10px">` : ""}
  <p class="mono file-path" title="${esc(r.filepath)}">${esc(r.filepath)}</p>
  <button class="btn sm ghost" id="inspCopy">Copy path</button>
  <dl class="kv" style="margin-top:10px">
  ${fields.map((f) => `<dt>${esc(f[0])}</dt><dd>${f[1]}</dd>`).join("")}
  </dl></div>`;
}
function verdictText(r) {
  const offers = offersForRow(r);
  const subs = config.my_subscriptions || [];
  const usable = config.subscriptions_only && subs.length
    ? offers.filter(
        (o) =>
          o.type === "flatrate" &&
          subs.map(providerGroup).includes(providerGroup(o.provider)),
      )
    : offers.filter((o) => o.type === "flatrate");
  if (r.decision === "safe_to_delete")
    return `Available to stream on ${usable.length} of your subscribed platforms — Safe to Delete (${fmtBytes(r.file_size)} reclaimable)`;
  if (r.decision === "rent_or_buy")
    return "Rent or Buy Only — not included with any subscription you have.";
  if (r.user_locked) return "Locked as Keep Local — kept on purpose.";
  return `Keep Local — not currently streaming in ${esc(config.region || "GB")}.`;
}
function offersTableHtml(r) {
  const offers = offersForRow(r);
  const typeLabel = {
    flatrate: "Stream",
    free: "Free",
    ads: "Free w/ Ads",
    rent: "Rent",
    buy: "Buy",
    search_link: "Search",
    link: "Product page",
    check: "Check",
  };
  if (!offers.length)
    return '<p class="muted">No streaming offers found for this item.</p>';
  return `<table class="offers-table"><thead><tr><th>Provider</th><th>Type</th><th>Price</th><th>Yours</th><th></th></tr></thead><tbody>
  ${offers
    .map(
      (o) =>
        `<tr><td>${esc(o.provider)}</td><td>${esc(typeLabel[o.type] || o.type)}</td><td class="mono">${esc(o.priceFormatted || "Included")}</td><td>${o.isUserSubscribed ? "★" : ""}</td><td>${o.url ? `<button class="btn sm ghost" title="Open on ${esc(o.provider)}" onclick="openTarget('${q(o.url)}','url')">Open</button>` : ""}</td></tr>`,
    )
    .join("")}
  </tbody></table>`;
}
function errorCause(r) {
  const p = String(r.providers || "");
  if (p.includes("401") || p.includes("403"))
    return [
      "Authentication failed — the API key was rejected by the provider.",
      true,
    ];
  if (p.includes("429") || p.toLowerCase().includes("rate limit"))
    return [
      "Provider rate limit hit (429). Wait a moment and retry; lower Req/min in Settings if this repeats.",
      false,
    ];
  if (p.toLowerCase().includes("network"))
    return [
      "Network error reaching the provider. Check your connection, then retry.",
      false,
    ];
  const hits =
    r.music_providers || r.audio_providers || r.comic_providers || [];
  if (
    hits.length &&
    hits.every((h) => h.status === "search_link") &&
    !r.on_streaming
  )
    return [
      "No confirmed match — only search-link fallbacks because credentials are missing. Add credentials to confirm availability.",
      true,
    ];
  return [p || "This item could not be checked.", false];
}
const HELP_TEXT = {
  inspConfirm:
    "Record the selected candidate as the confirmed match for this file. The choice is remembered on later rescans.",
  inspWrong:
    "Reject the selected candidate — it will not be offered again for this file.",
  inspSkip: "Move to the next item without deciding.",
  inspKeep:
    "Lock this file as Keep Local. It will never be marked Safe to Delete, even if it later appears on a service you subscribe to.",
  inspUnlock:
    "Remove the Keep Local lock so streaming availability decides the verdict again.",
  inspQuarantine:
    "Move the file into the quarantine folder. Nothing is permanently deleted — Undo restores it.",
  inspRematch: "Open manual re-match search for this file.",
  inspCorrect:
    "Search for the correct title and apply that exact match (film/show edition, or re-match music/audiobook/comic with a corrected title).",
  inspFolder: "Open this file in your file manager.",
  inspFolderBtn: "Open this file's folder in your file manager.",
  inspFolder2: "Open this file's folder in your file manager.",
  inspRecheck: "Re-check this file against providers now, bypassing cached results.",
  inspRecheck2: "Re-check this file against providers now, bypassing cached results.",
  inspRetry: "Try checking this file against providers again.",
  inspWizard: "Open the setup wizard to add the missing API credentials.",
  inspManual: "Open manual search/clear-match options for this file.",
  inspCopy: "Copy the full file path to the clipboard.",
  bulkConfirmBtn: "Confirm matches for all ticked items.",
  bulkKeepBtn: "Lock all ticked items as Keep Local.",
  bulkExportBtn: "Download a CSV of the ticked items.",
  bulkRecheckBtn: "Re-check all ticked items against providers now.",
  bulkQuarantineBtn:
    "Move all ticked files to quarantine after a dry-run confirmation. Undo restores them.",
  bulkDeleteBtn:
    "Permanently delete all ticked files from disk after confirmation. This cannot be undone.",
  inspDelete:
    "Permanently delete this file from disk after confirmation. This cannot be undone — use Quarantine if you might want it back.",
};
function decorateHelpButtons(scope) {
  if (!scope) return;
  scope.querySelectorAll("button").forEach((b) => {
    if (b.dataset.helpdone) return;
    const txt = HELP_TEXT[b.id];
    if (!txt) return;
    b.dataset.helpdone = "1";
    const s = document.createElement("span");
    s.className = "helpq";
    s.textContent = "?";
    s.dataset.tip = txt;
    s.setAttribute("aria-label", txt);
    s.tabIndex = 0;
    b.after(s);
  });
}
function renderInspectorActions(html) {
  $("inspectorActions").innerHTML =
    html +
    `<div class="shortcut-legend">↑↓ Navigate · Enter Confirm · J Wrong · K Skip · L Keep Local · Ctrl+Z Undo</div>`;
  decorateHelpButtons($("inspectorActions"));
}
function wireInspectorActions(r) {
  const on = (id, fn) => {
    const b = $(id);
    if (b) b.onclick = fn;
  };
  on("inspConfirm", () => confirmCurrent(r));
  on("inspWrong", () => wrongMatch(r));
  on("inspSkip", () => skipNext());
  on("inspKeep", () => setDecisionPaths([r.filepath], "keep_local"));
  on("inspUnlock", () => setDecisionPaths([r.filepath], null));
  on("inspQuarantine", () => openQuarantine([r.filepath]));
  on("inspDelete", () => openDelete([r.filepath]));
  on("inspRematch", () => rematchRow(r));
  on("inspCorrect", () => openManualCorrect(r));
  on("inspFolder", () =>
    openTarget(r.filepath, "folder"),
  );
  on("inspFolderBtn", () =>
    openTarget(r.filepath, "folder"),
  );
  on("inspRecheck", () => recheckPaths([r.filepath]));
  on("inspCopy", () => copyPath(r.filepath));
  on("inspWizard", () => openWizard());
  on("inspRetry", () => recheckPaths([r.filepath]));
  on("inspManual", () => openRow(cursor));
  on("inspectorBack", () =>
    document.body.classList.remove("inspector-open"),
  );
  decorateHelpButtons($("inspectorBody"));
}
function inspectorHead(r) {
  const v = LIBRARY_VIEWS[libraryKind];
  return `<div class="insp-head">
   <button class="btn sm ghost" id="inspectorBack">← Back to Queue</button>
   <span class="muted">Item ${cursor + 1} of ${displayRows.length} · ${esc(v.heading(r))}</span>
   <span style="flex:1"></span>
   <button class="btn sm ghost" id="inspFolder" aria-label="Open folder" title="Open folder">📂</button>
   <button class="btn sm ghost" id="inspRecheck" aria-label="Re-check now" title="Re-check now">⟳</button>
  </div>`;
}
function openManualCorrect(r) {
  const isVideo = libraryKind === "video";
  showModal(
    "Correct match",
    `<p class="muted">Search for the correct ${isVideo ? "film/show" : "title"} if the current match is wrong.
     Current match: <b>${esc(r.matched || "—")}</b></p>
   <div class="row"><label>Title</label><input id="correctTitle" value="${esc(r.title || r.matched || "")}"></div>
   ${
     isVideo
       ? `<div class="row"><label>Year</label><input id="correctYear" value="${esc(r.year || "")}" placeholder="optional"></div>
   <div class="row"><label>Type</label><select id="correctType"><option value="movie" ${r.type !== "TV" ? "selected" : ""}>Film</option><option value="tv" ${r.type === "TV" ? "selected" : ""}>TV show</option></select></div>`
       : `<div class="row"><label>${libraryKind === "audiobook" ? "Author" : "Artist"}</label><input id="correctArtist" value="${esc(r.artist || r.author || "")}"></div>`
   }
   <div id="correctResults"></div>
   <div style="display:flex;gap:8px;margin-top:14px;flex-wrap:wrap">
     ${
       isVideo
         ? `<button class="btn sm" id="correctSearch">Search</button>
     <button class="btn primary sm" id="correctApply">Apply selected match</button>`
         : `<button class="btn primary sm" id="correctApply">Re-match with this title</button>`
     }
     <button class="btn sm ghost" onclick="closeModal()">Cancel</button>
   </div>`,
  );
  if (isVideo) {
    $("correctSearch").onclick = async () => {
      const q = $("correctTitle").value.trim();
      if (!q) return;
      const box = $("correctResults");
      box.innerHTML = '<p class="muted">Searching…</p>';
      try {
        const d = await api(
          "/api/candidates?library=video&path=" +
            encodeURIComponent(r.filepath) +
            "&q=" +
            encodeURIComponent(q) +
            "&year=" +
            encodeURIComponent($("correctYear").value.trim()) +
            "&type=" +
            encodeURIComponent($("correctType").value),
        );
        const list = d.candidates || [];
        box.innerHTML = list.length
          ? list
              .map(
                (c, i) =>
                  `<label class="cand ${i === 0 ? "sel" : ""}"><input type="radio" name="correctCand" value="${esc(c.id)}" ${i === 0 ? "checked" : ""}>
                   ${c.posterUrl ? `<img class="cand-thumb" loading="lazy" src="${esc(proxyArt(c.posterUrl))}" alt="">` : '<div class="qthumb placeholder">◈</div>'}
                   <div class="cand-main"><div class="cand-title">${esc(c.title)} ${c.year ? "(" + esc(c.year) + ")" : ""}</div>
                   <div class="cand-conf"><div class="conf-bar"><span style="width:${Math.round(c.confidence || 0)}%"></span></div><span class="mono">${Math.round(c.confidence || 0)}%</span></div>
                   <div class="cand-offers">${(c.offers || []).map((o) => `<span class="pill">${esc(o.provider)}</span>`).join("")}</div></div></label>`,
              )
              .join("")
          : '<p class="muted">No results — try a different title or year.</p>';
        box.querySelectorAll('input[name="correctCand"]').forEach((rd) => {
          rd.onchange = () =>
            box
              .querySelectorAll(".cand")
              .forEach((el) => el.classList.toggle("sel", el.contains(rd)));
        });
      } catch (e) {
        box.innerHTML = `<p class="muted">Search failed: ${esc(e.message)}</p>`;
      }
    };
    $("correctApply").onclick = async () => {
      const sel = document.querySelector('input[name="correctCand"]:checked');
      if (!sel) {
        toast("Search first and choose the correct result");
        return;
      }
      try {
        const res = await api("/api/candidates/confirm", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            path: r.filepath,
            library: libraryKind,
            candidate_id: String(sel.value),
          }),
        });
        closeModal();
        candCache.delete(libraryKind + "|" + r.filepath);
        toast("Match corrected: " + (res.matched || ""));
        loadResults();
      } catch (e) {
        toast("Could not apply match: " + e.message);
      }
    };
  } else {
    $("correctApply").onclick = async () => {
      const t = $("correctTitle").value.trim();
      if (!t) {
        toast("Enter the correct title first");
        return;
      }
      const ty =
        libraryKind === "audiobook"
          ? "Audiobook"
          : libraryKind === "comic"
            ? "Comic"
            : "Music";
      await rematch(r.filepath, t, ty, $("correctArtist")?.value || "");
    };
  }
  $("correctTitle")?.focus();
  $("correctTitle")?.select();
}
function renderInspector(r) {
  const body = $("inspectorBody"),
    actions = $("inspectorActions");
  if (!body || !actions) return;
  if (!r) {
    body.innerHTML = '<p class="muted">Select an item to inspect it.</p>';
    actions.innerHTML = "";
    return;
  }
  const gen = ++inspGen;
  const bucket = r.decision || "keep_local";
  const head = inspectorHead(r);
  if (bucket === "error") {
    const [cause, auth] = errorCause(r);
    body.innerHTML = `${head}<div class="insp-cards">
     ${localCardHtml(r)}
     <div class="insp-card"><h3>What went wrong</h3>
       <p><span class="pill error">Error</span></p>
       <p>${esc(cause)}</p>
       <p class="muted mono" style="font-size:12px">${esc(r.providers || "")}</p>
       <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
         ${auth ? '<button class="btn sm primary" id="inspWizard">Add API key</button>' : ""}
         <button class="btn sm" id="inspRetry">Retry</button>
         <button class="btn sm" id="inspManual">Manual search</button>
       </div>
       <h3 style="margin-top:14px">Preview</h3>${mediaPlayerHtml(r)}
     </div></div>`;
    renderInspectorActions(
      `<div class="action-row">
       <button class="btn sm" id="inspRecheck2">Re-check Now</button>
       <button class="btn sm" id="inspFolder2">Open Folder</button>
       <button class="btn sm ghost" id="inspSkip">Skip [K]</button>
      </div>`,
    );
    wireInspectorActions(r);
    const r2 = $("inspRecheck2");
    if (r2) r2.onclick = () => recheckPaths([r.filepath]);
    const f2 = $("inspFolder2");
    if (f2)
      f2.onclick = () =>
        openTarget(r.filepath, "folder");
    return;
  }
  if (bucket === "needs_review") {
    body.innerHTML = `${head}<div class="insp-cards">
     ${localCardHtml(r)}
     <div class="insp-card"><h3>Ranked streaming matches</h3><div id="candList"><p class="muted">Loading candidates…</p></div>
     <h3 style="margin-top:14px">Preview</h3>${mediaPlayerHtml(r)}</div>
    </div>`;
    renderInspectorActions(
      `<div class="action-row">
       <button class="btn primary sm" id="inspConfirm">Confirm Match [Enter]</button>
       <button class="btn sm" id="inspWrong">Wrong Match [J]</button>
       <button class="btn sm" id="inspSkip">Skip [K]</button>
       <button class="btn sm" id="inspKeep">Keep Local [L]</button>
       <button class="btn sm" id="inspCorrect">Correct match…</button>
      </div>`,
    );
    wireInspectorActions(r);
    loadCandidates(r, gen);
    return;
  }
  const verdictCls =
    bucket === "safe_to_delete" ? "safe" : bucket === "rent_or_buy" ? "rent" : "keep";
  body.innerHTML = `${head}
   <div class="verdict ${verdictCls}">${esc(verdictText(r))}</div>
   ${r.quality_warning ? `<div class="warnbox">⚠ ${esc(r.quality_warning)}</div>` : ""}
   <div class="insp-cards">
     ${localCardHtml(r)}
     <div class="insp-card"><h3>Availability in ${esc(config.region || "GB")}</h3>
       ${offersTableHtml(r)}
       <p class="muted" style="font-size:11px;margin-top:8px">Last checked ${esc(String(r.last_checked_at || r.last_seen || "—").slice(0, 16).replace("T", " "))}${r.stale ? ' · <span class="pill review">stale — re-check recommended</span>' : ""}</p>
       <h3 style="margin-top:14px">Preview</h3>${mediaPlayerHtml(r)}
     </div>
   </div>`;
  renderInspectorActions(
    `<div class="action-row">
     ${bucket === "safe_to_delete" ? '<button class="btn sm danger" id="inspQuarantine">Move to Quarantine</button>' : ""}
     <button class="btn sm danger" id="inspDelete">Delete File</button>
     ${r.user_locked ? '<button class="btn sm" id="inspUnlock">Unlock (allow streaming verdict)</button>' : '<button class="btn sm" id="inspKeep">Lock as Keep Local [L]</button>'}
     <button class="btn sm" id="inspRematch">Rematch</button>
     <button class="btn sm" id="inspCorrect">Correct match…</button>
     <button class="btn sm" id="inspFolderBtn">Open Folder</button>
     <button class="btn sm" id="inspRecheck">Re-check Now</button>
    </div>`,
  );
  wireInspectorActions(r);
}
async function loadCandidates(r, gen) {
  const key = libraryKind + "|" + r.filepath;
  let data;
  if (candCache.has(key)) data = candCache.get(key);
  else {
    try {
      data = await api(
        "/api/candidates?library=" + libraryKind + "&path=" + encodeURIComponent(r.filepath),
      );
      candCache.set(key, data);
    } catch (e) {
      if (gen === inspGen) {
        const el = $("candList");
        if (el)
          el.innerHTML = `<p class="muted">Could not load candidates: ${esc(e.message)}</p>`;
      }
      return;
    }
  }
  if (gen !== inspGen) return;
  inspectorCandidates = data.candidates || [];
  inspectorSelCand = data.current_id || inspectorCandidates[0]?.id || null;
  renderCandidateList(r);
}
function renderCandidateList(r) {
  const el = $("candList");
  if (!el) return;
  if (!inspectorCandidates.length) {
    el.innerHTML = '<p class="muted">No candidates found — try Rematch.</p>';
    return;
  }
  const typeLabel = {
    flatrate: "Stream",
    free: "Free",
    ads: "Free w/ Ads",
    rent: "Rent",
    buy: "Buy",
    search_link: "Search",
    link: "Product page",
    check: "Check",
  };
  el.innerHTML = inspectorCandidates
    .map((c, i) => {
      const conf = Math.round(c.confidence || 0);
      const cls = conf >= 85 ? "High Match" : conf >= 70 ? "Medium Match" : "Low Match";
      return `<label class="cand ${String(c.id) === String(inspectorSelCand) ? "sel" : ""}">
   <input type="radio" name="inspCand" value="${esc(c.id)}" ${String(c.id) === String(inspectorSelCand) ? "checked" : ""}>
   ${c.posterUrl ? `<img class="cand-thumb" loading="lazy" src="${esc(proxyArt(c.posterUrl))}" alt="">` : '<div class="qthumb placeholder">◈</div>'}
   <div class="cand-main"><div class="cand-rank">#${i + 1} ${i === 0 ? "Top Candidate" : "Alternative"}</div>
   <div class="cand-title">${esc(c.title)} ${c.year ? "(" + esc(c.year) + ")" : ""}</div>
   <div class="cand-conf"><div class="conf-bar"><span style="width:${conf}%"></span></div><span class="mono">${conf}% Confidence · ${cls}</span></div>
   ${c.matchSignals?.length ? `<div class="cand-signals">${c.matchSignals.map((s) => `<span class="pill">${esc(s)}</span>`).join("")}</div>` : ""}
   <div class="cand-offers">${(c.offers || []).map((o) => `<span class="pill ${o.type === "rent" || o.type === "buy" ? "rent" : o.type === "flatrate" || o.type === "free" ? "stream" : ""}">${esc(o.provider)} · ${esc(o.priceFormatted || typeLabel[o.type] || o.type)}${o.isUserSubscribed ? " ★" : ""}</span>`).join("")}</div>
   </div></label>`;
    })
    .join("");
  el.querySelectorAll('input[name="inspCand"]').forEach((rd) => {
    rd.onchange = () => {
      inspectorSelCand = rd.value;
      renderCandidateList(r);
    };
  });
}
async function confirmCurrent(r) {
  const cid = inspectorSelCand;
  if (
    libraryKind === "video" &&
    cid &&
    String(cid) !== String(r.tmdb_id || "")
  ) {
    try {
      const d = await api("/api/candidates/confirm", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          path: r.filepath,
          library: libraryKind,
          candidate_id: String(cid),
        }),
      });
      toast("Match confirmed: " + (d.matched || ""));
      undoMode = "confirm";
      undoPaths = [r.filepath];
      showUndoBtn();
      candCache.delete(libraryKind + "|" + r.filepath);
      loadResults();
    } catch (e) {
      toast("Confirm failed: " + e.message);
    }
    return;
  }
  await api("/api/results/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paths: [r.filepath] }),
  });
  undoMode = "confirm";
  undoPaths = [r.filepath];
  showUndoBtn();
  await setDecisionPaths([r.filepath], "confirmed", cid);
}
async function wrongMatch(r) {
  const cid = inspectorSelCand;
  if (!cid) {
    toast("No candidate to reject");
    return;
  }
  try {
    await api("/api/decisions/reject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: r.filepath,
        library: libraryKind,
        candidate_id: String(cid),
      }),
    });
  } catch (e) {
    toast("Reject failed: " + e.message);
    return;
  }
  candCache.delete(libraryKind + "|" + r.filepath);
  toast("Candidate rejected — it will not resurface");
  loadResults();
  skipNext();
}
function skipNext() {
  if (cursor < displayRows.length - 1) selectRow(cursor + 1);
  else toast("End of queue");
}
function rematchRow(r) {
  if (libraryKind === "music")
    rematch(r.filepath, r.title, "Music", r.artist || "");
  else if (libraryKind === "audiobook")
    rematch(r.filepath, r.title, "Audiobook", r.author || "");
  else if (libraryKind === "comic")
    rematch(r.filepath, r.series || r.title, "Comic", "");
  else rematch(r.filepath, r.title, r.type, "");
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
function showUtility(title, html) {
  const view = $("utilityView");
  if (!view) return showModal(title, html);
  $("utilityTitle").textContent = title;
  $("utilityContent").innerHTML = html;
  document.body.classList.add("utility-open");
  view.scrollTop = 0;
}
function closeUtility() {
  document.body.classList.remove("utility-open");
}
$("overlay").onclick = (e) => {
  if (e.target === $("overlay")) closeModal();
};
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
    showUtility(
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
  showUtility(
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
  showUtility(
    "Library health",
    `<div class="grid2">${stats.map((s) => `<div class="stat"><div class="big">${esc(s[1])}</div><div class="label">${esc(s[0])}</div></div>`).join("")}</div>${mix(d.res_label, d.res)}${mix(d.codec_label, d.codec)}${mix(d.cert_label, d.cert)}${mix("CONFIDENCE MIX", d.confidence)}<div style="margin-top:14px"><button class="btn sm" onclick="location.href='/api/db/export'">Download database backup</button></div>`,
  );
}
function buildSmartOptions() {
  const sel = $("smartSelect");
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML =
    '<option value="">Smart collections…</option>' +
    (config.smart_collections || [])
      .map((c, i) => `<option value="${i}">${esc(c.name)}</option>`)
      .join("");
  if (cur) sel.value = cur;
}
function applySmartCollection(idx) {
  const c = (config.smart_collections || [])[idx];
  if (!c) return;
  queue = c.queue && QUEUE_LABELS[c.queue] ? c.queue : "all";
  document
    .querySelectorAll(".rail-item[data-queue]")
    .forEach((b) => b.classList.toggle("active", b.dataset.queue === queue));
  if (c.service && c.service !== "All services") {
    updateServiceOptions([c.service]);
    $("serviceFilter").value = c.service;
    serviceTouched = true;
  }
  if (c.codec && c.codec !== "All codecs") {
    updateCodecOptions([c.codec]);
    $("codecFilter").value = c.codec;
    codecTouched = true;
  }
  $("search").value = c.text || "";
  if (c.sort) {
    $("sortSelect").value = c.sort;
    const [k, d] = c.sort.split(":");
    sortKey = k;
    sortDir = parseInt(d) || 1;
  }
  page = 0;
  loadResults();
}
function saveSmartCollection() {
  showModal(
    "Save smart collection",
    `<div class="row"><label>Name</label><input id="smartName" type="text" placeholder="e.g. Big safe-to-delete unwatched"></div>
   <p class="muted">Saves the current queue, service/codec filters, search text, and sort.</p>
   <div style="display:flex;gap:8px;margin-top:12px">
     <button class="btn primary sm" id="smartSaveBtn">Save</button>
     <button class="btn sm ghost" onclick="closeModal()">Cancel</button>
   </div>`,
  );
  $("smartSaveBtn").onclick = async () => {
    const name = $("smartName").value.trim();
    if (!name) return;
    config.smart_collections = [
      ...(config.smart_collections || []),
      {
        name,
        queue,
        service: $("serviceFilter").value,
        codec: $("codecFilter").value,
        text: $("search").value,
        sort: $("sortSelect").value,
      },
    ];
    await saveConfig();
    buildSmartOptions();
    closeModal();
    toast("Smart collection saved");
  };
}
async function pollJob(jobId, btn) {
  return new Promise((resolve) => {
    const timer = setInterval(async () => {
      try {
        const r = await api("/api/jobs/" + jobId);
        const j = r.job;
        if (btn) btn.textContent = `${j.type}… ${j.progress}/${j.total}`;
        if (j.status !== "running") {
          clearInterval(timer);
          resolve(j);
        }
      } catch (_) {
        clearInterval(timer);
        resolve(null);
      }
    }, 1200);
  });
}
async function showWanted() {
  showUtility("Wanted list", '<p class="muted">Loading…</p>');
  let items = [];
  try {
    items = (await api("/api/wanted")).items || [];
  } catch (_) {}
  const rows = items.length
    ? items
        .map(
          (w) =>
            `<tr><td><b>${esc(w.title)}</b> ${w.year ? "(" + esc(w.year) + ")" : ""}<div class="muted" style="font-size:11px">${esc(w.kind)}${w.artist ? " · " + esc(w.artist) : ""}</div></td><td>${w.status === "available" ? '<span class="pill stream">Available</span>' : '<span class="pill review">Pending</span>'}</td><td>${esc((w.providers || []).join(", ") || "—")}</td><td class="mono">${w.last_checked_at ? new Date(w.last_checked_at * 1000).toISOString().slice(0, 16).replace("T", " ") : "—"}</td><td><button class="btn sm ghost" data-wanted-del="${w.id}">Remove</button></td></tr>`,
        )
        .join("")
    : "";
  showUtility(
    "Wanted list",
    `<p class="muted">Titles you don't own yet. <b>Check now</b> searches providers for each one; items on your subscribed services (or anywhere, if subs-only is off) become Available. Scheduled scans check automatically, and a webhook fires when something becomes available.</p>
   <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:end;margin-bottom:12px">
     <label>Title<input id="wantedTitle" type="text" placeholder="Film / album / book title"></label>
     <label>Year<input id="wantedYear" type="text" style="width:80px" placeholder="optional"></label>
     <label>Artist/Author<input id="wantedArtist" type="text" placeholder="optional"></label>
     <label>Type<select id="wantedKind"><option value="video">Films & TV</option><option value="music">Music</option><option value="audiobook">Audiobook</option><option value="comic">Comic</option></select></label>
     <button class="btn sm" id="wantedAdd">Add</button>
     <button class="btn sm primary" id="wantedCheck">Check now</button>
   </div>
   ${
     items.length
       ? `<table class="offers-table"><thead><tr><th>Title</th><th>Status</th><th>Streaming on</th><th>Last checked</th><th></th></tr></thead><tbody>${rows}</tbody></table>`
       : '<p class="muted">Nothing wanted yet — add a title above.</p>'
   }`,
  );
  document.querySelectorAll("[data-wanted-del]").forEach((b) => {
    b.onclick = async () => {
      await fetch("/api/wanted/" + b.dataset.wantedDel, { method: "DELETE", headers: { "X-Requested-With": "fetch" } });
      showWanted();
    };
  });
  $("wantedAdd").onclick = async () => {
    const title = $("wantedTitle").value.trim();
    if (!title) return;
    await api("/api/wanted", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title,
        year: $("wantedYear").value.trim(),
        artist: $("wantedArtist").value.trim(),
        kind: $("wantedKind").value,
      }),
    });
    showWanted();
  };
  $("wantedCheck").onclick = async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      const r = await api("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "wanted-check", library: "all" }),
      });
      const job = await pollJob(r.job.id, btn);
      toast(job?.message || "Check finished");
    } catch (err) {
      toast("Check failed: " + err.message);
    }
    showWanted();
  };
  const kindSel = $("wantedKind");
  if (kindSel) kindSel.value = libraryKind;
}

const ANALYSIS_DIMS = [
  ["container", "Container"],
  ["video_codec", "Video codec"],
  ["codec", "Codec"],
  ["audio_codec", "Audio codec"],
  ["resolution", "Resolution"],
  ["file_size_group", "File sizes"],
  ["duration_group", "Duration"],
  ["bitrate_group", "Bitrate"],
  ["quality_grade", "Quality grade"],
  ["quality_score", "Quality score"],
  ["audio_language", "Audio languages"],
  ["subtitle_language", "Subtitle languages"],
  ["type", "Type"],
  ["edition", "Edition"],
  ["integrity", "Integrity"],
];
const PLOT_METRICS = [
  ["duration_sec", "Duration"],
  ["file_size", "File size"],
  ["bitrate_bps", "Bitrate"],
  ["quality_score", "Quality score"],
  ["year", "Year"],
];
let analyserPoints = [],
  analyserGeom = null,
  anaSelected = new Set();
function fmtMetric(v, m) {
  if (m === "duration_sec") return fmtDuration(v);
  if (m === "file_size") return fmtBytes(v);
  if (m === "bitrate_bps")
    return v >= 1e6 ? (v / 1e6).toFixed(1) + " Mbps" : Math.round(v / 1000) + " kbps";
  return String(Math.round(v));
}
async function showAnalyser() {
  showUtility("Media Analyser", '<p class="muted">Loading analysis…</p>');
  let d;
  try {
    d = await api("/api/analysis?library=" + libraryKind);
  } catch (e) {
    showUtility("Media Analyser", `<p class="muted">Could not load: ${esc(e.message)}</p>`);
    return;
  }
  const facets = d.facets || {};
  const totalBytes = (facets.container || []).reduce((a, f) => a + (f.bytes || 0), 0);
  const gradeAB = (facets.quality_grade || [])
    .filter((f) => f.value === "A" || f.value === "B")
    .reduce((a, f) => a + f.count, 0);
  const tiles = [
    ["Files", d.total.toLocaleString()],
    ["Total size", fmtBytes(totalBytes)],
    ["Containers", (facets.container || []).length],
    ["Quality A/B", gradeAB.toLocaleString()],
  ]
    .map(
      ([label, v]) =>
        `<div class="ana-tile"><div class="ana-tile-v">${esc(v)}</div><div class="ana-tile-l">${esc(label)}</div></div>`,
    )
    .join("");
  const barCard = (title, dim) => {
    const entries = (facets[dim] || []).slice(0, 14);
    if (!entries.length) return "";
    const max = Math.max(...entries.map((f) => f.count), 1);
    const rows = entries
      .map(
        (f) =>
          `<button type="button" class="ana-row facet-chip" data-dim="${esc(dim)}" data-value="${esc(f.value)}"><span class="ana-label" title="${esc(f.value)}">${esc(f.value)}</span><span class="ana-track"><span class="ana-fill" style="width:${Math.max(1, Math.round((f.count / max) * 100))}%"></span></span><span class="ana-count">${f.count.toLocaleString()}</span></button>`,
      )
      .join("");
    return `<section class="ana-card"><h3>${esc(title)}</h3>${rows}</section>`;
  };
  const histCard = (title, dim, order) => {
    let entries = [...(facets[dim] || [])];
    if (!entries.length) return "";
    if (order) {
      const rank = (v) => {
        const i = order.indexOf(v);
        return i === -1 ? order.length : i;
      };
      entries.sort((a, b) => rank(a.value) - rank(b.value));
    }
    const max = Math.max(...entries.map((f) => f.count), 1);
    const bars = entries
      .map(
        (f) =>
          `<button type="button" class="ana-barwrap facet-chip" data-dim="${esc(dim)}" data-value="${esc(f.value)}" title="${esc(f.value)} · ${f.count.toLocaleString()}"><span class="ana-bar" style="height:${Math.max(2, Math.round((f.count / max) * 118))}px"></span><span class="ana-barlabel">${esc(f.value)}</span></button>`,
      )
      .join("");
    return `<section class="ana-card"><h3>${esc(title)}</h3><div class="ana-hist">${bars}</div></section>`;
  };
  const sizeOrder = ["Under 10 MB", "10–100 MB", "100 MB–1 GB", "1–4 GB", "4–10 GB", "10 GB+", "Unknown"];
  const durOrder = ["Under 1 min", "1–3 min", "3–5 min", "5–10 min", "10–30 min", "30–60 min", "1–2 h", "2 h+", "Unknown"];
  const brOrder = ["Under 128 kbps", "128–256 kbps", "256–320 kbps", "320 kbps–1 Mbps", "1–2.5 Mbps", "2.5–5 Mbps", "5–10 Mbps", "10–20 Mbps", "20 Mbps+", "Unknown"];
  const qualityOrder = [...(facets.quality_score || [])]
    .map((f) => f.value)
    .sort((a, b) => parseInt(a, 10) - parseInt(b, 10));
  const videoDim = libraryKind === "video" ? "video_codec" : "codec";
  const metricOpts = (sel) =>
    PLOT_METRICS.map(
      ([v, l]) => `<option value="${v}" ${v === sel ? "selected" : ""}>${l}</option>`,
    ).join("");
  showUtility(
    "Media Analyser",
    `<p class="muted">${d.total} files · click any bar or value to list its files.
     Audio/subtitle languages and true bitrates come from ffprobe — use Probe to fill them in.</p>
   <div class="analyser-tiles">${tiles}</div>
   <div class="analyser-dash">
     ${histCard("File size", "file_size_group", sizeOrder)}
     ${barCard(libraryKind === "video" ? "Video codecs" : "Codec", videoDim)}
     ${histCard("Quality score", "quality_score", qualityOrder)}
     <section class="ana-card">
       <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:8px">
         <select id="plotX" aria-label="Plot X axis">${metricOpts("duration_sec")}</select>
         <span class="muted">⇄</span>
         <select id="plotY" aria-label="Plot Y axis">${metricOpts("file_size")}</select>
       </div>
       <canvas id="analyserPlot" width="900" height="360"></canvas>
       <p class="muted" id="plotInfo" style="font-size:11px;margin:6px 0 0"></p>
     </section>
     ${barCard("Resolutions", "resolution")}
     ${histCard("Bitrate", "bitrate_group", brOrder)}
     ${barCard("Containers", "container")}
     ${barCard("Audio codecs", "audio_codec")}
     ${barCard("Audio languages", "audio_language")}
     ${barCard("Subtitle languages", "subtitle_language")}
     ${barCard("Duration", "duration_group")}
     ${barCard("Integrity", "integrity")}
     ${barCard("Edition", "edition")}
   </div>
   <div id="analyserFiles" class="analyser-files"><p class="muted">Select a bar or value to list its files.</p></div>
   <div style="display:flex;gap:8px;margin-top:16px;flex-wrap:wrap">
     <button class="btn sm" id="verifyBtn">Verify files (background)</button>
     <button class="btn sm" id="probeBtn">Probe library with ffprobe…</button>
     <button class="btn sm ghost" onclick="closeUtility()">Close</button>
   </div>`,
  );
  document.querySelectorAll(".facet-chip").forEach((chip) => {
    chip.onclick = () => loadAnalyserFiles(chip.dataset.dim, chip.dataset.value, chip);
  });
  $("plotX").onchange = drawAnalyserPlot;
  $("plotY").onchange = drawAnalyserPlot;
  $("analyserPlot").onclick = (e) => {
    if (!analyserGeom) return;
    const rect = e.target.getBoundingClientRect();
    const mx = e.clientX - rect.left,
      my = e.clientY - rect.top;
    let best = null,
      bestD = 12;
    for (const p of analyserPoints) {
      const [px, py] = analyserGeom.toXY(p);
      const dist = Math.hypot(px - mx, py - my);
      if (dist < bestD) {
        bestD = dist;
        best = p;
      }
    }
    if (best) {
      closeUtility();
      drillToQueue("all", best.filepath);
    }
  };
  $("probeBtn").onclick = (e) => probeLibrary(e.currentTarget);
  const verifyBtn = $("verifyBtn");
  if (verifyBtn)
    verifyBtn.onclick = async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const r = await api("/api/jobs", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ type: "verify", library: libraryKind }),
        });
        const job = await pollJob(r.job.id, btn);
        toast(job?.message || "Verify finished");
      } catch (err) {
        toast("Verify failed: " + err.message);
      }
      showAnalyser();
    };
  drawAnalyserPlot();
}
async function loadAnalyserFiles(dim, value, chip) {
  document
    .querySelectorAll(".facet-chip")
    .forEach((c) => c.classList.toggle("active", c === chip));
  const box = $("analyserFiles");
  box.innerHTML = '<p class="muted">Loading…</p>';
  const d = await api(
    "/api/analysis/files?library=" +
      libraryKind +
      "&dim=" +
      encodeURIComponent(dim) +
      "&value=" +
      encodeURIComponent(value),
  );
  const label =
    (ANALYSIS_DIMS.find(([k]) => k === dim) || [])[1] || dim;
  anaSelected = new Set();
  box.innerHTML =
    `<p><b>${esc(label)}: ${esc(value)}</b> — ${d.total} file(s)
     <button class="btn sm ghost" id="analyserTopBtn" type="button">↑ Back to top</button></p>
     <div id="anaBulkBar" class="bulkbar" hidden>
       <span id="anaBulkCount">0 selected</span>
       <button class="btn sm" id="anaBulkPlay" type="button">▶ Play first</button>
       <button class="btn sm" id="anaBulkReview" type="button">Review first</button>
       <button class="btn sm" id="anaBulkProbe" type="button">Probe</button>
       <button class="btn sm" id="anaBulkExport" type="button">Export CSV</button>
       <button class="btn sm danger" id="anaBulkQuarantine" type="button">Quarantine</button>
       <button class="btn sm danger" id="anaBulkDelete" type="button">Delete</button>
     </div>
     <div id="analyserPlayer" hidden><video id="analyserVideo" class="player" controls preload="metadata" hidden></video><audio id="analyserAudio" class="player" controls preload="metadata" hidden></audio><p class="muted" id="analyserAudioLabel" style="font-size:11px"></p></div>` +
    (d.files.length
      ? `<table><thead><tr><th><input type="checkbox" id="anaCheckAll" aria-label="Select all listed files"></th><th>Title</th><th>Size</th><th>Codec</th><th>Resolution</th><th>Duration</th><th>Bitrate</th><th>Quality</th><th></th></tr></thead><tbody>` +
        d.files
          .map(
            (f) =>
              `<tr><td><input type="checkbox" class="ana-check" data-path="${esc(f.filepath)}" aria-label="Select ${esc(f.title || "")}"></td><td>${esc(f.title || "")}<div class="mono" style="font-size:10px;color:var(--muted);overflow-wrap:anywhere">${esc(f.filepath)}</div></td><td class="mono">${fmtBytes(f.file_size)}</td><td>${esc(f.codec || f.container || "—")}</td><td>${esc(f.resolution || "—")}</td><td class="mono">${fmtDuration(f.duration_sec)}</td><td class="mono">${f.bitrate_bps ? fmtMetric(f.bitrate_bps, "bitrate_bps") : "—"}</td><td class="mono">${f.quality_score}</td><td style="white-space:nowrap"><button class="btn sm ghost" data-play="${esc(f.filepath)}" title="Play preview">▶ Play</button> <button class="btn sm ghost" data-openfile="${esc(f.filepath)}">Review</button></td></tr>`,
          )
          .join("") +
        `</tbody></table>${d.total > d.files.length ? `<p class="muted">Showing first ${d.files.length} of ${d.total}.</p>` : ""}`
      : '<p class="muted">No files.</p>');
  box.querySelectorAll("[data-openfile]").forEach((b) => {
    b.onclick = () => {
      closeUtility();
      drillToQueue("all", b.dataset.openfile);
    };
  });
  box.querySelectorAll("[data-play]").forEach((b) => {
    b.onclick = () => playAnalyserFile(b.dataset.play, b);
  });
  const topBtn = $("analyserTopBtn");
  if (topBtn)
    topBtn.onclick = () =>
      $("utilityView")?.scrollTo({ top: 0, behavior: "smooth" });
  const syncAnaBulk = () => {
    const bar = $("anaBulkBar");
    if (!bar) return;
    bar.hidden = anaSelected.size === 0;
    $("anaBulkCount").textContent = `${anaSelected.size} selected`;
  };
  box.querySelectorAll(".ana-check").forEach((c) => {
    c.onchange = () => {
      c.checked ? anaSelected.add(c.dataset.path) : anaSelected.delete(c.dataset.path);
      syncAnaBulk();
    };
  });
  const checkAll = $("anaCheckAll");
  if (checkAll)
    checkAll.onchange = () => {
      box.querySelectorAll(".ana-check").forEach((c) => {
        c.checked = checkAll.checked;
        checkAll.checked ? anaSelected.add(c.dataset.path) : anaSelected.delete(c.dataset.path);
      });
      syncAnaBulk();
    };
  const firstSelected = () => [...anaSelected][0];
  const on = (id, fn) => {
    const b = $(id);
    if (b) b.onclick = fn;
  };
  on("anaBulkPlay", () => {
    const p = firstSelected();
    if (p) playAnalyserFile(p, null);
  });
  on("anaBulkReview", () => {
    const p = firstSelected();
    if (p) {
      closeUtility();
      drillToQueue("all", p);
    }
  });
  on("anaBulkProbe", async () => {
    if (!anaSelected.size) return;
    toast(`Probing ${anaSelected.size} file(s)…`);
    try {
      const r = await api("/api/analysis/probe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ library: libraryKind, paths: [...anaSelected] }),
      });
      toast(`Probed ${r.probed} file(s), ${r.failed} failed`);
      showAnalyser();
    } catch (e) {
      toast("Probe failed: " + e.message);
    }
  });
  on("anaBulkExport", async () => {
    if (!anaSelected.size) return;
    const resp = await fetch("/api/export/selected", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify({ paths: [...anaSelected], library: libraryKind, fmt: "csv" }),
    });
    if (!resp.ok) {
      toast("Export failed");
      return;
    }
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `streamcheck-${libraryKind}-analyser.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  });
  on("anaBulkQuarantine", () => openQuarantine([...anaSelected]));
  on("anaBulkDelete", () => openDelete([...anaSelected]));
  syncAnaBulk();
  // The panel lives below the dashboard grid — scroll it into view so the
  // selection visibly takes effect, and flash it briefly.
  box.scrollIntoView({ behavior: "smooth", block: "start" });
  box.classList.add("flash");
  setTimeout(() => box.classList.remove("flash"), 1600);
}
function playAnalyserFile(path, btn) {
  const wrap = $("analyserPlayer"),
    audio = $("analyserAudio"),
    video = $("analyserVideo");
  if (!wrap || !audio || !video) return;
  const ext = String(path).split(".").pop().toLowerCase();
  const lbl = $("analyserAudioLabel");
  wrap.hidden = false;
  if (ext === "pdf") {
    // PDFs preview in the inspector, which embeds a PDF viewer.
    closeUtility();
    drillToQueue("all", path);
    return;
  }
  const isVideo = ["mp4", "webm", "mov", "m4v", "mkv", "avi"].includes(ext);
  const el = isVideo ? video : audio;
  const other = isVideo ? audio : video;
  other.pause();
  other.hidden = true;
  el.hidden = false;
  el.src = "/api/media?path=" + encodeURIComponent(path);
  if (lbl)
    lbl.textContent =
      path +
      (isVideo && (ext === "mkv" || ext === "avi")
        ? " — MKV/AVI may not play in-browser; use Review for the inspector player"
        : "");
  el.play().catch(() => {
    if (lbl) lbl.textContent = path + " — preview failed to load";
  });
  wrap.scrollIntoView({ block: "nearest" });
}
async function drawAnalyserPlot() {
  const canvas = $("analyserPlot");
  if (!canvas) return;
  const x = $("plotX").value,
    y = $("plotY").value;
  let d;
  try {
    d = await api(
      "/api/analysis/plot?library=" + libraryKind + "&x=" + x + "&y=" + y,
    );
  } catch (e) {
    $("plotInfo").textContent = "";
    return;
  }
  analyserPoints = d.points;
  const W = canvas.clientWidth || 900,
    H = 320;
  canvas.width = W * 2;
  canvas.height = H * 2;
  const ctx = canvas.getContext("2d");
  ctx.scale(2, 2);
  const padL = 64,
    padR = 14,
    padT = 14,
    padB = 34;
  const iw = W - padL - padR,
    ih = H - padT - padB;
  const log = (m) => m === "file_size" || m === "bitrate_bps";
  const tx = (v) => (log(x) ? Math.log10(Math.max(v, 1)) : v);
  const ty = (v) => (log(y) ? Math.log10(Math.max(v, 1)) : v);
  let xMin = Infinity,
    xMax = -Infinity,
    yMin = Infinity,
    yMax = -Infinity;
  for (const p of analyserPoints) {
    xMin = Math.min(xMin, tx(p.x));
    xMax = Math.max(xMax, tx(p.x));
    yMin = Math.min(yMin, ty(p.y));
    yMax = Math.max(yMax, ty(p.y));
  }
  if (!analyserPoints.length || xMin === Infinity) {
    ctx.fillStyle = getComputedStyle(canvas).color;
    ctx.font = "12px sans-serif";
    ctx.fillText("No plottable data for this pair — try Duration vs File size.", padL, padT + 20);
    analyserGeom = null;
    $("plotInfo").textContent = "0 points";
    return;
  }
  if (xMax === xMin) xMax = xMin + 1;
  if (yMax === yMin) yMax = yMin + 1;
  const toXY = (p) => [
    padL + ((tx(p.x) - xMin) / (xMax - xMin)) * iw,
    padT + ih - ((ty(p.y) - yMin) / (yMax - yMin)) * ih,
  ];
  analyserGeom = { toXY };
  const cs = getComputedStyle(document.documentElement);
  const grid = cs.getPropertyValue("--border").trim() || "#888";
  const fg = cs.getPropertyValue("--muted").trim() || "#888";
  const accent = cs.getPropertyValue("--primary").trim() || "#6366f1";
  ctx.strokeStyle = grid;
  ctx.fillStyle = fg;
  ctx.font = "11px sans-serif";
  ctx.strokeRect(padL, padT, iw, ih);
  const unlog = (m, v) => (log(m) ? Math.pow(10, v) : v);
  ctx.fillText(fmtMetric(unlog(x, xMin), x), padL, H - 12);
  const xMaxText = fmtMetric(unlog(x, xMax), x);
  ctx.fillText(xMaxText, padL + iw - ctx.measureText(xMaxText).width, H - 12);
  ctx.fillText(fmtMetric(unlog(y, yMin), y), 4, padT + ih);
  const yMaxText = fmtMetric(unlog(y, yMax), y);
  ctx.fillText(yMaxText, 4, padT + 10);
  ctx.globalAlpha = 0.75;
  ctx.fillStyle = accent;
  for (const p of analyserPoints) {
    const [px, py] = toXY(p);
    ctx.beginPath();
    ctx.arc(px, py, 2.4, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.globalAlpha = 1;
  $("plotInfo").textContent =
    `${d.shown ?? d.points.length} of ${d.total} points shown · ${PLOT_METRICS.find(([v]) => v === x)[1]} vs ` +
    `${PLOT_METRICS.find(([v]) => v === y)[1]}${log(x) || log(y) ? " (log scale)" : ""} · click a point to open it`;
}
async function probeLibrary(btn) {
  if (!btn.dataset.armed) {
    btn.dataset.armed = "1";
    btn.textContent = "Click again to probe all files (can take a while)…";
    setTimeout(() => {
      btn.dataset.armed = "";
      btn.textContent = "Probe library with ffprobe…";
    }, 6000);
    return;
  }
  btn.disabled = true;
  btn.textContent = "Probing…";
  try {
    let offset = 0,
      probed = 0,
      failed = 0,
      total = 0;
    for (;;) {
      const r = await api("/api/analysis/probe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ library: libraryKind, offset, limit: 500 }),
      });
      probed += r.probed;
      failed += r.failed;
      total = r.total;
      offset = r.next_offset;
      btn.textContent = `Probing… ${offset}/${total}`;
      if (r.done) break;
    }
    toast(`Probed ${probed} file(s), ${failed} failed`);
    showAnalyser();
  } catch (e) {
    toast("Probe failed: " + e.message);
    btn.disabled = false;
    btn.textContent = "Probe library with ffprobe…";
  }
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
  const held = lastState?.held;
  let acceptShrink = false;
  if (held?.reason === "shrink") {
    acceptShrink = confirm(
      `${held.message || "This scan found far fewer files than the library holds."}\n\nAccept the smaller library and scan anyway?`,
    );
    if (!acceptShrink) {
      toast("Scan not started — previous library kept");
      return;
    }
  }
  const r = await api("/api/scan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(
      acceptShrink ? { ...collectConfig(), accept_shrink: true } : collectConfig(),
    ),
  });
  if (!r.ok) {
    toast(r.message);
    return;
  }
  $("scanBtn").textContent = "Cancel Scan";
  $("scanBtn").onclick = stopScan;
  $("pauseBtn").style.display = "inline-block";
  $("status").textContent = "Starting scan…";
  const line = $("scanProgressLine");
  if (line) line.textContent = "Starting scan…";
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
function codecBase(v) {
  return String(v || "")
    .replace(/\s+\d+\s*kbps$/i, "")
    .trim()
    .toUpperCase();
}
function updateCodecOptions(names, replace = false) {
  const sel = $("codecFilter");
  if (!sel) return;
  let cur = sel.value;
  if (pendingUrlCodec && !codecTouched) {
    cur = pendingUrlCodec.toUpperCase();
    pendingUrlCodec = null;
  }
  const merged = [
    ...new Set([
      ...(replace ? [] : knownCodecs || []),
      ...(names || []).map(codecBase),
    ]),
  ]
    .filter(Boolean)
    .sort();
  knownCodecs = merged;
  const opts = ["All codecs", ...merged];
  if (cur && cur !== "All codecs" && !merged.includes(cur)) opts.push(cur);
  sel.innerHTML = opts.map((o) => `<option>${esc(o)}</option>`).join("");
  sel.value = cur && opts.includes(cur) ? cur : "All codecs";
}
function updateServiceOptions(names, replace = false) {
  const sel = $("serviceFilter");
  if (!sel) return;
  let cur = sel.value;
  if (pendingUrlService && !serviceTouched) {
    cur = pendingUrlService;
    pendingUrlService = null;
  }
  const merged = [
    ...new Set([...(replace ? [] : knownServices || []), ...(names || [])]),
  ].sort();
  knownServices = merged;
  const opts = ["All services", ...merged];
  if (cur && cur !== "All services" && !merged.includes(cur)) opts.push(cur);
  sel.innerHTML = opts.map((o) => `<option>${esc(o)}</option>`).join("");
  sel.value = cur && opts.includes(cur) ? cur : "All services";
}
function applyState(s) {
  lastState = s;
  window.StreamCheckFeatures?.onFeatureState?.(s);
  const pct = s.total
    ? Math.min(100, Math.round(((s.current || 0) / s.total) * 100))
    : 0;
  $("progressBar").style.width = pct + "%";
  $("status").textContent = s.scanning
    ? s.total
      ? `${s.message} — ${Math.min(s.current || 0, s.total)}/${s.total} ${s.filename || ""}`
      : `${s.message}${s.filename ? ` — ${s.filename}` : ""}`
    : s.message + (s.next_schedule ? ` · next scan ${s.next_schedule}` : "");
  renderErrors(s);
  if (!s.scanning && $("scanBtn").textContent === "Cancel Scan") {
    $("scanBtn").textContent = scanLabel();
    $("scanBtn").onclick = doScan;
    $("pauseBtn").style.display = "none";
    loadResults();
  }
  if (s.services) {
    const kindMismatch =
      (s.services_kind && s.services_kind !== libraryKind) ||
      (s.scanning && s.library_kind && s.library_kind !== libraryKind);
    if (!kindMismatch && (s.services.length || s.services_kind === libraryKind))
      updateServiceOptions(s.services, true);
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
  // Fallback poll: if the SSE stream stalls (stale tab, proxy buffering),
  // refresh scan progress from /api/status every 5 seconds.
  setInterval(async () => {
    try {
      const s = await api("/api/status?library=" + libraryKind);
      if (
        s &&
        (!lastState ||
          s.scanning !== lastState.scanning ||
          s.current !== lastState.current ||
          s.stage !== lastState.stage ||
          s.message !== lastState.message ||
          (s.services || []).join() !== (lastState.services || []).join())
      )
        applyState(s);
    } catch (_) {}
  }, 5000);
}
// --- Setup wizard: guided credential entry with live tests ---
let wizStep = 0;
const wizResults = {};
function wizMsg(m) {
  const el = $("wizMsg");
  if (el) el.textContent = m;
}
async function wizTest(path, body, btn) {
  wizMsg("Testing…");
  const label = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Testing…";
  }
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 20000);
  try {
    const r = await api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: ctl.signal,
    });
    wizMsg((r.ok ? "✓ " : "✗ ") + (r.message || ""));
    return r;
  } catch (e) {
    const msg =
      e.name === "AbortError"
        ? "Timed out after 20 seconds. Check your connection and try again."
        : e.message;
    wizMsg("✗ " + msg);
    return { ok: false, message: msg };
  } finally {
    clearTimeout(timer);
    if (btn) {
      btn.disabled = false;
      btn.textContent = label;
    }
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
  // Don't persist a key whose test just failed into the settings field.
  if (step === 1 && $("wizApiKey") && wizResults.tmdb?.ok !== false)
    $("apiKey").value = $("wizApiKey").value;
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
      $("wizTestTmdb").onclick = async (e) => {
        if (!$("wizApiKey").value.trim()) {
          wizMsg("✗ No TMDb API key entered.");
          return;
        }
        wizResults.tmdb = await wizTest(
          "/api/credentials/test/tmdb",
          {
            api_key: $("wizApiKey").value,
          },
          e.currentTarget,
        );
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
      $("wizTestSpotify").onclick = async (e) => {
        if (!$("wizSpotId").value.trim() && !$("wizSpotSecret").value.trim()) {
          wizMsg("✗ Enter both the Client ID and Client Secret.");
          return;
        }
        wizResults.spotify = await wizTest(
          "/api/credentials/test/spotify",
          {
            spotify_client_id: $("wizSpotId").value,
            spotify_client_secret: $("wizSpotSecret").value,
            spotify_market: $("wizSpotMarket").value,
          },
          e.currentTarget,
        );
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
      $("wizTestYt").onclick = async (e) => {
        wizResults.youtube = await wizTest(
          "/api/credentials/test/youtube",
          {
            youtube_api_key: $("wizYtKey").value,
          },
          e.currentTarget,
        );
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
      $("wizTestCv").onclick = async (e) => {
        if (!$("wizCvKey").value.trim()) {
          wizMsg("✗ No ComicVine key entered.");
          return;
        }
        wizResults.comicvine = await wizTest(
          "/api/credentials/test/comicvine",
          { comicvine_key: $("wizCvKey").value },
          e.currentTarget,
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
  const order = ["Dark", "Light", "Glass", "Industrial", "Blueprint", "System"];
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
$("exportKeysBtn").onclick = async () => {
  try {
    const resp = await fetch("/api/credentials/export", {
      headers: { "X-Requested-With": "fetch" },
    });
    if (!resp.ok) throw new Error(await resp.text());
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "streamcheck-credentials.json";
    a.click();
    URL.revokeObjectURL(a.href);
    const msg = $("keysMsg");
    if (msg) msg.textContent = "Key file downloaded — keep it private.";
  } catch (e) {
    toast("Export failed: " + e.message);
  }
};
$("importKeysBtn").onclick = () => $("importKeysFile").click();
$("importKeysFile").onchange = async (e) => {
  const file = e.target.files && e.target.files[0];
  const msg = $("keysMsg");
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    const r = await api("/api/credentials/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const skipped = (r.skipped_env || []).length
      ? ` (skipped env-managed: ${r.skipped_env.join(", ")})`
      : "";
    const text = `Imported ${r.imported.length} key(s)${skipped}.`;
    if (msg) msg.textContent = text;
    toast(text);
    await loadConfig();
  } catch (err) {
    if (msg) msg.textContent = "Import failed: " + err.message;
    toast("Import failed: " + err.message);
  }
  e.target.value = "";
};
$("exportResultsBtn").onclick = async () => {
  try {
    const resp = await fetch(
      "/api/results/export?library=" + encodeURIComponent(libraryKind),
      {
        headers: { "X-Requested-With": "fetch" },
      },
    );
    if (!resp.ok) throw new Error(await resp.text());
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "streamcheck-results.json";
    a.click();
    URL.revokeObjectURL(a.href);
    const msg = $("resultsMsg");
    if (msg) msg.textContent = "Scan results exported (all libraries).";
  } catch (e) {
    toast("Export failed: " + e.message);
  }
};
$("importResultsBtn").onclick = () => $("importResultsFile").click();
$("importResultsFile").onchange = async (e) => {
  const file = e.target.files && e.target.files[0];
  const msg = $("resultsMsg");
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    const r = await api("/api/results/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const parts = Object.entries(r.counts || {}).map(([k, v]) => `${k}: ${v}`);
    const text = `Imported scan results (${parts.join(", ") || "none"}).`;
    if (msg) msg.textContent = text;
    toast(text);
    if (r.primary_kind && r.primary_kind !== libraryKind) {
      libraryKind = r.primary_kind;
      $("libraryKind").value = libraryKind;
      applyLibraryKind(false);
    }
    showStep(2);
    loadResults();
    refreshRail();
  } catch (err) {
    if (msg) msg.textContent = "Import failed: " + err.message;
    toast("Import failed: " + err.message);
  }
  e.target.value = "";
};
$("browseBtn").onclick = () => browse();
$("serverBtn").onclick = showServer;
$("showsBtn").onclick = showShows;
$("healthBtn").onclick = showHealth;
$("analyserBtn").onclick = showAnalyser;
$("wantedBtn").onclick = showWanted;
$("errorsBtn").onclick = async () => {
  const d = await api("/api/errors");
  showUtility(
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
    } else if (undoMode === "decision") {
      await api("/api/decisions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ paths: undoPaths, library: libraryKind, decision: null }),
      });
      toast("Decision cleared");
    } else if (undoMode === "quarantine") {
      const r = await api("/api/quarantine/undo", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action_id: undoActionId }),
      });
      toast(`Restored ${r.restored} item(s) from quarantine`);
    }
  } catch (e) {
    toast("Undo failed: " + e.message);
  }
  undoMode = null;
  undoPaths = [];
  $("undoBtn").style.display = "none";
  loadResults();
};
$("search").addEventListener("input", () => {
  clearTimeout(window._t);
  window._t = setTimeout(loadResults, 250);
});
$("typeFilter").onchange = () => loadResults();
$("serviceFilter").onchange = () => {
  serviceTouched = true;
  loadResults();
};
$("codecFilter").onchange = () => {
  codecTouched = true;
  loadResults();
};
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
  "upgradeRes",
  "upgradeBitrate",
  "webhookUrl",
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
  "scheduleVerify",
  "lastfmUser",
  "lastfmKey",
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
  bindQueueUI();
  const urlQueue = urlp.get("queue");
  if (
    urlQueue &&
    ["all", "safe_to_delete", "rent_or_buy", "keep_local", "needs_review", "duplicates", "error"].includes(urlQueue)
  ) {
    queue = urlQueue;
    document
      .querySelectorAll(".rail-item[data-queue]")
      .forEach((b) => b.classList.toggle("active", b.dataset.queue === queue));
  }
  if (urlp.get("density") === "flat") density = "flat";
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
  pendingUrlService = urlp.get("service");
  pendingUrlCodec = urlp.get("codec");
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
