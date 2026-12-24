// Feature utilities on top of app.js: Cleanup, Completeness and Disk usage,
// review progress, Last.fm and server history sync, watch-history import and
// the scan-held banner. Uses the globals app.js defines ($, api, toast, esc, ...).
(function () {
  const DISPLAY_CAP = 300;
  const TREEMAP_LIMIT = 120;
  let utilGen = 0;
  let heldKey = "";
  let heldDismissedKey = "";
  let progressSeq = 0;
  const cleanup = { groups: [], leftovers: [], picked: new Set(), plan: null };

  function postJson(path, body) {
    return api(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  function errMsg(e) {
    const raw = String(e?.message || e || "");
    try {
      const j = JSON.parse(raw);
      if (j && j.message) return j.message;
    } catch (_) {}
    return raw || "Unknown error";
  }

  function fmtNum(n) {
    return (+n || 0).toLocaleString();
  }

  function fmtWhen(v) {
    if (v == null || v === "") return "—";
    if (typeof v === "number") {
      const d = new Date(v * 1000);
      return isNaN(d) ? "—" : d.toISOString().slice(0, 10);
    }
    const m = String(v).match(/^\d{4}-\d{2}-\d{2}/);
    return m ? m[0] : String(v);
  }

  function pathBase(p) {
    const parts = String(p || "").split(/[\\/]+/).filter(Boolean);
    return parts[parts.length - 1] || String(p || "");
  }

  function sharePct(bytes, total) {
    return total ? ((100 * (+bytes || 0)) / total).toFixed(1) : "0.0";
  }

  function table(head, rows) {
    const ths = head.map((h) => `<th scope="col">${h}</th>`).join("");
    return `<div class="feat-scroll"><table><thead><tr>${ths}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
  }

  function capNote(total, shown) {
    return total > shown
      ? `<p class="feat-note">Showing ${fmtNum(shown)} of ${fmtNum(total)}.</p>`
      : "";
  }

  function missingText(nums) {
    const list = nums || [];
    if (!list.length) return '<span class="muted">none</span>';
    const head = list.slice(0, 40).map((n) => esc(n)).join(", ");
    return list.length > 40
      ? `${head} <span class="muted">+${fmtNum(list.length - 40)} more</span>`
      : head;
  }

  function actionToast(message, label, onAction) {
    const t = $("toast");
    const text = document.createElement("span");
    text.textContent = message + " ";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn sm";
    btn.textContent = label;
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await onAction();
      } catch (e) {
        toast(`${label} failed: ${errMsg(e)}`);
      }
    };
    t.replaceChildren(text, btn);
    t.style.display = "block";
    clearTimeout(t._t);
    t._t = setTimeout(() => (t.style.display = "none"), 12000);
  }

  async function finishJob(started, btn) {
    if (!started?.job) throw new Error(started?.message || "the job did not start");
    const job = await pollJob(started.job.id, btn);
    if (!job) throw new Error("lost contact with the server while the job ran");
    if (job.status !== "done") throw new Error(job.message || `job ${job.status}`);
    return job;
  }

  async function runJob(type, library, btn) {
    return finishJob(await postJson("/api/jobs", { type, library }), btn);
  }

  function onFeatureState(s) {
    const banner = $("heldBanner");
    const held = s?.held;
    if (!banner) return;
    if (!held) {
      heldKey = "";
      heldDismissedKey = "";
      banner.hidden = true;
      return;
    }
    heldKey = [held.reason, held.found, held.previous].join("|");
    if (heldKey === heldDismissedKey) {
      banner.hidden = true;
      return;
    }
    $("heldTitle").textContent =
      held.reason === "shrink"
        ? "Scan held: the library would shrink"
        : held.reason === "root"
          ? "Scan stopped: a library folder is not connected"
          : "Scan held";
    $("heldMsg").textContent = held.message || "";
    $("heldHint").textContent =
      held.reason === "shrink"
        ? "The next scan asks you to confirm before accepting the smaller library."
        : "";
    banner.hidden = false;
  }

  async function refreshProgress() {
    const box = $("reviewProgress");
    if (!box) return;
    const seq = ++progressSeq;
    try {
      const d = await api("/api/progress?library=" + encodeURIComponent(libraryKind));
      if (seq !== progressSeq) return;
      const total = +d.total || 0;
      const reviewed = Math.min(+d.reviewed || 0, total);
      const pct = total ? (reviewed / total) * 100 : 0;
      $("reviewProgressText").textContent = total
        ? `Reviewed ${fmtNum(reviewed)} of ${fmtNum(total)} (${Math.round(pct)}%)`
        : "Nothing to review yet";
      $("reviewProgressBar").style.width = pct + "%";
      box.hidden = false;
    } catch (_) {
      if (seq === progressSeq) box.hidden = true;
    }
  }

  function openArchive(paths) {
    if (!paths.length) {
      toast("Select at least one item first");
      return;
    }
    showModal(
      "Archive selected files",
      `<form id="archiveForm">
        <p class="muted">Move the <b>${fmtNum(paths.length)}</b> selected file(s) into a folder. File names are kept and nothing is deleted. Undo moves them back.</p>
        <div class="row"><label for="archiveDest">Destination folder</label><input id="archiveDest" type="text" required placeholder="e.g. D:\\Archive" /></div>
        <div class="feat-actions" style="margin-top:14px">
          <button class="btn sm primary" type="submit">Preview archive</button>
          <button class="btn sm ghost" type="button" onclick="closeModal()">Cancel</button>
        </div>
      </form>`,
    );
    $("archiveDest").focus();
    $("archiveForm").onsubmit = async (e) => {
      e.preventDefault();
      const dest = $("archiveDest").value.trim();
      if (!dest) return;
      let dry;
      try {
        dry = await postJson("/api/cleanup/archive", { paths, dest, confirm: false });
      } catch (err) {
        toast("Archive preview failed: " + errMsg(err));
        return;
      }
      const items = dry.items || [];
      showModal(
        "Archive files?",
        `<p>These files will be <b>moved</b> into <span class="feat-path">${esc(dest)}</span>. Nothing is deleted, and Undo moves them back.</p>
        <p><b>${fmtNum(dry.count ?? items.length)} file(s) · ${fmtBytes(dry.bytes)}</b></p>
        <pre>${esc(items.slice(0, 20).map((i) => `${middlTruncate(i.src, 70)} → ${middlTruncate(i.dst, 70)}`).join("\n"))}</pre>
        ${items.length > 20 ? `<p class="muted">…and ${fmtNum(items.length - 20)} more</p>` : ""}
        <div class="feat-actions" style="margin-top:14px">
          <button class="btn sm primary" id="archiveConfirm" type="button">Move files</button>
          <button class="btn sm ghost" type="button" onclick="closeModal()">Cancel</button>
        </div>`,
      );
      $("archiveConfirm").onclick = async () => {
        try {
          const r = await postJson("/api/cleanup/archive", { paths, dest, confirm: true });
          closeModal();
          selected.clear();
          loadResults();
          const failed = (r.failed || []).length;
          const summary = `Archived ${fmtNum(r.count)} file(s) · ${fmtBytes(r.bytes)}${failed ? ` · ${failed} failed` : ""}`;
          if (!r.action_id) {
            toast(summary);
            return;
          }
          actionToast(summary, "Undo", async () => {
            const u = await postJson("/api/cleanup/archive/undo", { action_id: r.action_id });
            toast(`Restored ${fmtNum(u.restored)} file(s)`);
            loadResults();
          });
        } catch (err) {
          toast("Archive failed: " + errMsg(err));
        }
      };
    };
  }

  async function showCleanup() {
    const gen = ++utilGen;
    cleanup.groups = [];
    cleanup.leftovers = [];
    cleanup.picked = new Set();
    cleanup.plan = null;
    showUtility(
      "Cleanup",
      `<div class="feat-stack">
        <p class="muted">Tidy the current library. Every change is previewed first and needs a confirm step. Most changes can be undone from the message that follows.</p>
        <section class="feat-section" aria-labelledby="cuIdentH">
          <h3 id="cuIdentH">Identical copies</h3>
          <p>Finds files with the same content. Hardlinking keeps the first path and turns each extra copy into a hard link to it, so every path still works and the space is freed.</p>
          <div class="feat-actions"><button class="btn sm primary" id="cuIdentBtn" type="button">Find identical copies</button></div>
          <div id="cuIdentOut"></div>
        </section>
        <section class="feat-section" aria-labelledby="cuLeftH">
          <h3 id="cuLeftH">Leftovers</h3>
          <p>Empty folders, stray sidecar files and partial downloads. Tick what to remove, then move it to quarantine. Undo restores it.</p>
          <div class="feat-actions"><button class="btn sm primary" id="cuLeftBtn" type="button">Scan for leftovers</button></div>
          <div id="cuLeftOut"></div>
        </section>
        <section class="feat-section" aria-labelledby="cuRetH">
          <h3 id="cuRetH">Quarantine retention</h3>
          <p>Quarantined files stay until they are purged. Purging deletes them from disk permanently.</p>
          <div id="cuRetOut"><p class="feat-status">Loading…</p></div>
        </section>
        <section class="feat-section" aria-labelledby="cuRenH">
          <h3 id="cuRenH">Rename films and TV</h3>
          <p>Previews the moves for films and TV files. Sidecar files such as subtitles move with their video. Conflicts and skipped items are listed with reasons and are not moved.</p>
          <div class="feat-actions">
            <button class="btn sm" id="cuRenPreviewBtn" type="button">Preview renames</button>
            <button class="btn sm primary" id="cuRenApplyBtn" type="button" disabled>Apply renames</button>
          </div>
          <div id="cuRenOut"></div>
        </section>
        <section class="feat-section" aria-labelledby="cuMusH">
          <h3 id="cuMusH">Music tidy</h3>
          <p><b>Report only:</b> artist name variants and compilation candidates are listed for review and are never changed here. Albums without cover art can be fixed with Save cover art.</p>
          <div id="cuMusOut"><p class="feat-status">Loading…</p></div>
        </section>
      </div>`,
    );
    bindIdentical(gen);
    bindLeftovers(gen);
    bindRename(gen);
    loadRetention(gen);
    loadMusicTidy(gen);
  }

  function bindIdentical(gen) {
    $("cuIdentBtn").onclick = async (e) => {
      const btn = e.currentTarget;
      const label = btn.textContent;
      btn.disabled = true;
      try {
        await saveConfig();
        const job = await runJob("identical", libraryKind, btn);
        if (gen !== utilGen) return;
        cleanup.groups = (job.result?.groups || []).map((g) => ({ ...g, done: false, actionId: null }));
        renderIdentical(gen);
      } catch (err) {
        if (gen === utilGen) $("cuIdentOut").innerHTML = `<p class="feat-status error">Search failed: ${esc(errMsg(err))}</p>`;
      } finally {
        btn.disabled = false;
        btn.textContent = label;
      }
    };
  }

  function renderIdentical(gen) {
    const out = $("cuIdentOut");
    if (!out || gen !== utilGen) return;
    const groups = cleanup.groups;
    if (!groups.length) {
      out.innerHTML = '<p class="feat-status">No identical copies found in this library.</p>';
      return;
    }
    const reclaim = groups.reduce((a, g) => a + (+g.reclaimable || 0), 0);
    const shown = groups.slice(0, DISPLAY_CAP);
    out.innerHTML =
      `<p class="feat-status"><b>${fmtNum(groups.length)}</b> group(s) · <b>${fmtBytes(reclaim)}</b> reclaimable</p>` +
      shown
        .map((g, i) => {
          const paths = g.paths || [];
          const action = g.done
            ? '<span class="pill stream">Hardlinked</span>'
            : `<button class="btn sm" type="button" data-hl="${i}">Hardlink extra copies</button>`;
          return `<article class="feat-group">
            <div class="feat-group-head">
              <span><b>${fmtNum(paths.length)} copies</b> · ${fmtBytes(g.size)} each · ${fmtBytes(g.reclaimable)} reclaimable</span>
              ${action}
            </div>
            <ul class="feat-list">${paths.map((p) => `<li class="feat-path" title="${esc(p)}">${esc(p)}</li>`).join("")}</ul>
            <p class="feat-note">Keeps the first path. The other ${fmtNum(Math.max(0, paths.length - 1))} copy(ies) become hard links to it.</p>
          </article>`;
        })
        .join("") +
      capNote(groups.length, shown.length);
    out.querySelectorAll("[data-hl]").forEach((b) => {
      b.onclick = () => hardlinkGroup(gen, +b.dataset.hl);
    });
  }

  async function hardlinkGroup(gen, i) {
    const g = cleanup.groups[i];
    if (!g || g.done || !(g.paths || []).length) return;
    const keep = g.paths[0];
    const pairs = g.paths.slice(1).map((dup) => ({ keep, dup }));
    if (!pairs.length) return;
    let dry;
    try {
      dry = await postJson("/api/cleanup/hardlink", { pairs });
    } catch (err) {
      toast("Hardlink preview failed: " + errMsg(err));
      return;
    }
    const items = dry.items || [];
    showModal(
      "Hardlink identical copies?",
      `<p>Each extra copy is <b>replaced with a hard link</b> to the first path below. Every path keeps working and the content does not change. Undo restores the separate copies.</p>
      <p class="feat-path">${esc(keep)}</p>
      <p><b>${fmtNum(dry.count ?? items.length)} file(s) · ${fmtBytes(dry.bytes)}</b> will be freed.</p>
      <pre>${esc(items.slice(0, 20).map((x) => middlTruncate(x.dup, 80)).join("\n"))}</pre>
      ${items.length > 20 ? `<p class="muted">…and ${fmtNum(items.length - 20)} more</p>` : ""}
      <div class="feat-actions" style="margin-top:14px">
        <button class="btn sm primary" id="hlConfirm" type="button">Hardlink copies</button>
        <button class="btn sm ghost" type="button" onclick="closeModal()">Cancel</button>
      </div>`,
    );
    $("hlConfirm").onclick = async () => {
      try {
        const r = await postJson("/api/cleanup/hardlink", { pairs, confirm: true });
        closeModal();
        g.done = !!r.count;
        g.actionId = r.action_id || null;
        if (gen === utilGen) renderIdentical(gen);
        const failed = (r.failed || []).length;
        const summary = `Hardlinked ${fmtNum(r.count)} copy(ies) · ${fmtBytes(r.bytes)} freed${failed ? ` · ${failed} failed` : ""}`;
        if (!r.action_id) {
          toast(summary);
          return;
        }
        actionToast(summary, "Undo", async () => {
          const u = await postJson("/api/cleanup/hardlink/undo", { action_id: r.action_id });
          g.done = false;
          g.actionId = null;
          if (gen === utilGen) renderIdentical(gen);
          toast(`Restored ${fmtNum(u.restored)} copy(ies)`);
        });
      } catch (err) {
        toast("Hardlink failed: " + errMsg(err));
      }
    };
  }

  function bindLeftovers(gen) {
    $("cuLeftBtn").onclick = async (e) => {
      const btn = e.currentTarget;
      const label = btn.textContent;
      btn.disabled = true;
      try {
        await saveConfig();
        const job = await runJob("leftovers", libraryKind, btn);
        if (gen !== utilGen) return;
        cleanup.leftovers = job.result?.items || [];
        cleanup.picked = new Set(
          cleanup.leftovers.filter((i) => i.kind === "file").map((i) => i.path),
        );
        renderLeftovers(gen);
      } catch (err) {
        if (gen === utilGen)
          $("cuLeftOut").innerHTML = `<p class="feat-status error">Leftover scan failed: ${esc(errMsg(err))}</p>`;
      } finally {
        btn.disabled = false;
        btn.textContent = label;
      }
    };
  }

  function renderLeftovers(gen) {
    const out = $("cuLeftOut");
    if (!out || gen !== utilGen) return;
    const items = cleanup.leftovers;
    if (!items.length) {
      out.innerHTML = '<p class="feat-status">No leftovers found. Nothing partial, orphaned or empty under the library folders.</p>';
      return;
    }
    const shown = items.slice(0, DISPLAY_CAP);
    out.innerHTML =
      `<p class="feat-status"><b>${fmtNum(items.length)}</b> leftover item(s)</p>` +
      `<div class="feat-actions"><button class="btn sm" type="button" id="cuLeftAll">Select all files</button>` +
      `<button class="btn sm danger" type="button" id="cuLeftQuar">Quarantine selected</button></div>` +
      table(
        ["Keep?", "Path", "Kind", "Size", "Reason"],
        shown.map((it) => {
          const check =
            it.kind === "file"
              ? `<input type="checkbox" class="feat-check" data-left="${esc(it.path)}" ${cleanup.picked.has(it.path) ? "checked" : ""} aria-label="Quarantine ${esc(it.path)}" />`
              : '<span class="muted">folder — quarantine the files inside it, or leave it</span>';
          return `<tr><td>${check}</td><td class="feat-path" title="${esc(it.path)}">${esc(it.path)}</td><td>${esc(it.kind)}</td><td>${fmtBytes(it.bytes)}</td><td>${esc(it.reason)}</td></tr>`;
        }),
      ) +
      capNote(items.length, shown.length);
    out.querySelectorAll("[data-left]").forEach((c) => {
      c.onchange = () => {
        if (c.checked) cleanup.picked.add(c.dataset.left);
        else cleanup.picked.delete(c.dataset.left);
      };
    });
    $("cuLeftAll").onclick = () => {
      cleanup.leftovers.filter((i) => i.kind === "file").forEach((i) => cleanup.picked.add(i.path));
      renderLeftovers(gen);
    };
    $("cuLeftQuar").onclick = () => quarantineLeftovers(gen);
  }

  async function quarantineLeftovers(gen) {
    const paths = [...cleanup.picked];
    if (!paths.length) {
      toast("Tick at least one leftover file first");
      return;
    }
    let dry;
    try {
      dry = await postJson("/api/quarantine", { paths });
    } catch (err) {
      toast("Quarantine preview failed: " + errMsg(err));
      return;
    }
    const items = dry.items || [];
    showModal(
      "Quarantine leftovers?",
      `<p>These files will be <b>moved to quarantine</b>, not deleted. Undo restores them.</p>
      <p><b>${fmtNum(dry.count ?? items.length)} file(s) · ${fmtBytes(dry.bytes)}</b></p>
      <pre>${esc(items.slice(0, 20).map((i) => `${middlTruncate(i.path, 70)} (${fmtBytes(i.bytes)})`).join("\n"))}</pre>
      ${items.length > 20 ? `<p class="muted">…and ${fmtNum(items.length - 20)} more</p>` : ""}
      <div class="feat-actions" style="margin-top:14px">
        <button class="btn sm primary" id="cuLeftConfirm" type="button">Quarantine files</button>
        <button class="btn sm ghost" type="button" onclick="closeModal()">Cancel</button>
      </div>`,
    );
    $("cuLeftConfirm").onclick = async () => {
      try {
        const r = await postJson("/api/quarantine", { paths, confirm: true });
        closeModal();
        cleanup.leftovers = cleanup.leftovers.filter((i) => !cleanup.picked.has(i.path));
        cleanup.picked.clear();
        if (gen === utilGen) renderLeftovers(gen);
        const summary = `Quarantined ${fmtNum(r.count)} file(s) · ${fmtBytes(r.bytes)}`;
        if (!r.action_id) {
          toast(summary);
          return;
        }
        actionToast(summary, "Undo", async () => {
          const u = await postJson("/api/quarantine/undo", { action_id: r.action_id });
          toast(`Restored ${fmtNum(u.restored)} file(s)`);
          loadResults();
        });
      } catch (err) {
        toast("Quarantine failed: " + errMsg(err));
      }
    };
  }

  async function loadRetention(gen) {
    const out = $("cuRetOut");
    if (!out) return;
    let s;
    try {
      s = await api("/api/quarantine/status");
    } catch (err) {
      out.innerHTML = `<p class="feat-status error">Could not read quarantine: ${esc(errMsg(err))}</p>`;
      return;
    }
    if (gen !== utilGen) return;
    out.innerHTML =
      `<p class="feat-status"><b>${fmtNum(s.count)}</b> file(s) · <b>${fmtBytes(s.bytes)}</b> held` +
      (s.oldest ? ` · oldest ${esc(fmtWhen(s.oldest))}` : "") +
      ` · purge anything older than <b>${fmtNum(s.retention_days)} days</b></p>` +
      `<div class="feat-actions"><button class="btn sm danger" type="button" id="cuPurgeBtn">Preview purge…</button></div>`;
    $("cuPurgeBtn").onclick = async () => {
      let dry;
      try {
        dry = await postJson("/api/quarantine/purge", { confirm: false });
      } catch (err) {
        toast("Purge preview failed: " + errMsg(err));
        return;
      }
      if (!dry.count) {
        toast("Nothing older than the retention period to purge");
        return;
      }
      showModal(
        "Delete quarantined files permanently?",
        `<p><b>${fmtNum(dry.count)} folder(s) · ${fmtBytes(dry.bytes)}</b> will be <b>deleted from disk permanently</b>. This cannot be undone — unlike quarantine, purged files are not recoverable.</p>
        <pre>${esc((dry.items || []).slice(0, 20).map((i) => `${middlTruncate(i.path, 70)} (${fmtBytes(i.bytes)})`).join("\n"))}</pre>
        <div class="feat-actions" style="margin-top:14px">
          <button class="btn sm danger" id="cuPurgeConfirm" type="button">Delete permanently</button>
          <button class="btn sm ghost" type="button" onclick="closeModal()">Cancel</button>
        </div>`,
      );
      $("cuPurgeConfirm").onclick = async () => {
        try {
          const r = await postJson("/api/quarantine/purge", { confirm: true });
          closeModal();
          toast(`Purged ${fmtNum(r.purged)} folder(s) · ${fmtBytes(r.bytes)} freed`);
          loadRetention(gen);
        } catch (err) {
          toast("Purge failed: " + errMsg(err));
        }
      };
    };
  }

  function bindRename(gen) {
    $("cuRenPreviewBtn").onclick = async (e) => {
      const btn = e.currentTarget;
      const label = btn.textContent;
      btn.disabled = true;
      $("cuRenApplyBtn").disabled = true;
      cleanup.plan = null;
      try {
        await saveConfig();
        const plan = await postJson("/api/cleanup/rename-plan", { library: "video" });
        if (gen !== utilGen) return;
        cleanup.plan = plan;
        renderRename(gen);
        $("cuRenApplyBtn").disabled = !(plan.moves || []).length;
      } catch (err) {
        if (gen === utilGen)
          $("cuRenOut").innerHTML = `<p class="feat-status error">Rename preview failed: ${esc(errMsg(err))}</p>`;
      } finally {
        btn.disabled = false;
        btn.textContent = label;
      }
    };
    $("cuRenApplyBtn").onclick = () => applyRenameFlow(gen);
  }

  function renderRename(gen) {
    const out = $("cuRenOut");
    const plan = cleanup.plan;
    if (!out || !plan || gen !== utilGen) return;
    const moves = plan.moves || [];
    const conflicts = plan.conflicts || [];
    const skipped = plan.skipped || [];
    let html = `<p class="feat-status"><b>${fmtNum(moves.length)}</b> move(s) planned · ${fmtNum(conflicts.length)} conflict(s) · ${fmtNum(skipped.length)} skipped</p>`;
    if (moves.length) {
      html +=
        `<h4>Moves</h4>` +
        table(
          ["From", "To", "Sidecars"],
          moves.slice(0, DISPLAY_CAP).map(
            (m) =>
              `<tr><td class="feat-path" title="${esc(m.src)}">${esc(m.src)}</td><td class="feat-path" title="${esc(m.dst)}">${esc(m.dst)}</td><td>${(m.sidecars || []).length}</td></tr>`,
          ),
        ) +
        capNote(moves.length, Math.min(moves.length, DISPLAY_CAP));
    }
    if (conflicts.length) {
      html +=
        `<h4>Conflicts — not moved</h4>` +
        table(
          ["File", "Target", "Reason"],
          conflicts.slice(0, 100).map(
            (c) =>
              `<tr><td class="feat-path">${esc(c.src)}</td><td class="feat-path">${esc(c.dst || "")}</td><td>${esc(c.reason)}</td></tr>`,
          ),
        );
    }
    if (skipped.length) {
      html +=
        `<h4>Skipped</h4>` +
        table(
          ["File", "Reason"],
          skipped.slice(0, 100).map(
            (s) => `<tr><td class="feat-path">${esc(s.src)}</td><td>${esc(s.reason)}</td></tr>`,
          ),
        );
    }
    if (!moves.length && !conflicts.length && !skipped.length)
      html += '<p class="feat-status">Nothing to rename. Scan Films &amp; TV first.</p>';
    out.innerHTML = html;
  }

  async function applyRenameFlow(gen) {
    const moves = cleanup.plan?.moves || [];
    if (!moves.length) return;
    let dry;
    try {
      dry = await postJson("/api/cleanup/rename", { moves });
    } catch (err) {
      toast("Rename preview failed: " + errMsg(err));
      return;
    }
    const items = dry.items || [];
    showModal(
      "Apply renames?",
      `<p><b>${fmtNum(dry.count ?? items.length)} file(s)</b> will be moved to their new names, with sidecars. Decisions and match history move with each file. Undo moves everything back.</p>
      <pre>${esc(items.slice(0, 20).map((i) => `${middlTruncate(i.src, 45)} → ${middlTruncate(i.dst, 45)}`).join("\n"))}</pre>
      ${items.length > 20 ? `<p class="muted">…and ${fmtNum(items.length - 20)} more</p>` : ""}
      <div class="feat-actions" style="margin-top:14px">
        <button class="btn sm primary" id="cuRenConfirm" type="button">Apply renames</button>
        <button class="btn sm ghost" type="button" onclick="closeModal()">Cancel</button>
      </div>`,
    );
    $("cuRenConfirm").onclick = async () => {
      try {
        const r = await postJson("/api/cleanup/rename", { moves, confirm: true });
        closeModal();
        loadResults();
        const failed = (r.failed || []).length;
        const summary = `Renamed ${fmtNum(r.count)} file(s)${failed ? ` · ${failed} failed` : ""}`;
        if (!r.action_id) {
          toast(summary);
          bindRenameRefresh(gen);
          return;
        }
        actionToast(summary, "Undo", async () => {
          const u = await postJson("/api/cleanup/rename/undo", { action_id: r.action_id });
          toast(`Restored ${fmtNum(u.restored)} file(s)`);
          loadResults();
          bindRenameRefresh(gen);
        });
        bindRenameRefresh(gen);
      } catch (err) {
        toast("Rename failed: " + errMsg(err));
      }
    };
  }

  function bindRenameRefresh(gen) {
    cleanup.plan = null;
    const apply = $("cuRenApplyBtn");
    if (apply) apply.disabled = true;
    if (gen === utilGen && $("cuRenOut"))
      $("cuRenOut").innerHTML = '<p class="feat-status">Renames applied. Preview again to check what remains.</p>';
  }

  async function loadMusicTidy(gen) {
    const out = $("cuMusOut");
    if (!out) return;
    let d;
    try {
      d = await api("/api/music/tidy");
    } catch (err) {
      out.innerHTML = `<p class="feat-status error">Music tidy failed: ${esc(errMsg(err))}</p>`;
      return;
    }
    if (gen !== utilGen) return;
    const variants = d.artist_variants || [];
    const comps = d.compilations || [];
    const missing = d.missing_cover || [];
    let html = "<h4>Artist name variants (report only)</h4>";
    html += variants.length
      ? table(
          ["Canonical key", "Spellings"],
          variants.slice(0, 100).map(
            (v) =>
              `<tr><td>${esc(v.key)}</td><td>${(v.names || []).map((n) => `${esc(n.name)} (${fmtNum(n.count)})`).join(", ")}</td></tr>`,
          ),
        )
      : '<p class="feat-status">No artist appears under multiple spellings.</p>';
    html += "<h4>Compilation candidates (report only)</h4>";
    html += comps.length
      ? table(
          ["Album", "Folder", "Artists", "Tracks"],
          comps.slice(0, 100).map(
            (c) =>
              `<tr><td>${esc(c.album)}</td><td class="feat-path">${esc(c.folder)}</td><td>${fmtNum(c.artists)}</td><td>${fmtNum(c.tracks)}</td></tr>`,
          ),
        )
      : '<p class="feat-status">No compilation candidates found.</p>';
    html += "<h4>Albums missing cover art</h4>";
    html += missing.length
      ? table(
          ["Album", "Artist", "Folder", ""],
          missing.slice(0, DISPLAY_CAP).map(
            (m, i) =>
              `<tr><td>${esc(m.album)}</td><td>${esc(m.artist || "—")}</td><td class="feat-path">${esc(m.folder)}</td><td><button class="btn sm" type="button" data-cover="${i}">Save cover art</button></td></tr>`,
          ),
        ) + capNote(missing.length, Math.min(missing.length, DISPLAY_CAP))
      : '<p class="feat-status">Every album folder already has cover art (or no artwork URL is known).</p>';
    out.innerHTML = html;
    out.querySelectorAll("[data-cover]").forEach((b) => {
      b.onclick = () => saveCoverArt(gen, missing[+b.dataset.cover], b);
    });
  }

  async function saveCoverArt(gen, album, btn) {
    if (!album) return;
    let dry;
    try {
      dry = await postJson("/api/music/cover-art", { albums: [album] });
    } catch (err) {
      toast("Cover art preview failed: " + errMsg(err));
      return;
    }
    const item = (dry.items || [])[0] || {};
    showModal(
      "Save cover art?",
      `<p>Download artwork for <b>${esc(album.album)}</b> into <span class="feat-path">${esc(item.target || album.folder)}</span>? Undo deletes the saved file.</p>
      <div class="feat-actions" style="margin-top:14px">
        <button class="btn sm primary" id="cuCoverConfirm" type="button">Save cover art</button>
        <button class="btn sm ghost" type="button" onclick="closeModal()">Cancel</button>
      </div>`,
    );
    $("cuCoverConfirm").onclick = async () => {
      try {
        const r = await postJson("/api/music/cover-art", { albums: [album], confirm: true });
        closeModal();
        if (btn) {
          btn.disabled = true;
          btn.textContent = "Saved";
        }
        const summary = `Saved cover art for ${fmtNum(r.saved)} album(s)`;
        if (!r.action_id) {
          toast(summary);
          return;
        }
        actionToast(summary, "Undo", async () => {
          const u = await postJson("/api/music/cover-art/undo", { action_id: r.action_id });
          toast(`Removed ${fmtNum(u.restored)} cover file(s)`);
          loadMusicTidy(gen);
        });
      } catch (err) {
        toast("Cover art failed: " + errMsg(err));
      }
    };
  }

  async function showCompleteness() {
    const gen = ++utilGen;
    showUtility(
      "Completeness",
      `<div class="feat-stack">
        <p class="muted">Gaps in your collections. Comic gaps and discographies read the current scan; the franchise check compares owned films against TMDb collections.</p>
        <section class="feat-section" aria-labelledby="cpComicH">
          <h3 id="cpComicH">Comic issue gaps</h3>
          <div id="cpComicOut"><p class="feat-status">Loading…</p></div>
        </section>
        <section class="feat-section" aria-labelledby="cpFranH">
          <h3 id="cpFranH">Film franchise gaps</h3>
          <p>Runs as a background job against TMDb collections for films you already own.</p>
          <div class="feat-actions"><button class="btn sm primary" id="cpFranBtn" type="button">Check franchises</button></div>
          <div id="cpFranOut"></div>
        </section>
        <section class="feat-section" aria-labelledby="cpDiscH">
          <h3 id="cpDiscH">Artist discography</h3>
          <div class="feat-actions">
            <label for="cpArtist">Artist</label>
            <input id="cpArtist" type="text" list="cpArtistList" placeholder="e.g. Daft Punk" />
            <datalist id="cpArtistList"></datalist>
            <button class="btn sm" id="cpDiscBtn" type="button">Check discography</button>
          </div>
          <div id="cpDiscOut"></div>
        </section>
      </div>`,
    );
    const list = $("cpArtistList");
    if (list) {
      const artists = [...new Set((typeof displayRows !== "undefined" ? displayRows : []).map((r) => r.artist || r.album_artist).filter(Boolean))].sort();
      list.innerHTML = artists.slice(0, 500).map((a) => `<option value="${esc(a)}"></option>`).join("");
    }
    try {
      const d = await api("/api/gaps/comics?library=comic");
      if (gen !== utilGen) return;
      const series = d.series || [];
      $("cpComicOut").innerHTML = series.length
        ? table(
            ["Series", "Volume", "Owned", "Range", "Missing"],
            series.map(
              (s) =>
                `<tr><td><b>${esc(s.series)}</b></td><td>${esc(s.volume)}</td><td>${fmtNum(s.owned)}</td><td>${esc(s.min)}–${esc(s.max)}</td><td>${missingText(s.missing)}</td></tr>`,
            ),
          )
        : '<p class="feat-status">No comic issue gaps found. (Series need at least two owned issues to check.)</p>';
    } catch (err) {
      if (gen === utilGen)
        $("cpComicOut").innerHTML = `<p class="feat-status error">Comic gaps failed: ${esc(errMsg(err))}</p>`;
    }
    $("cpFranBtn").onclick = async (e) => {
      const btn = e.currentTarget;
      const label = btn.textContent;
      btn.disabled = true;
      try {
        await saveConfig();
        const job = await runJob("franchises", "video", btn);
        if (gen !== utilGen) return;
        const cols = job.result?.collections || [];
        $("cpFranOut").innerHTML = cols.length
          ? table(
              ["Collection", "Owned", "Released total", "Missing films"],
              cols.map(
                (c) =>
                  `<tr><td><b>${esc(c.name)}</b></td><td>${fmtNum(c.owned)}</td><td>${fmtNum(c.total)}</td><td>${(c.missing || []).map((m) => `${esc(m.title)} (${esc(m.year || "")})`).join(", ")}</td></tr>`,
              ),
            )
          : '<p class="feat-status">No franchise gaps found — every collection you partly own is complete for released films.</p>';
      } catch (err) {
        if (gen === utilGen)
          $("cpFranOut").innerHTML = `<p class="feat-status error">Franchise check failed: ${esc(errMsg(err))}</p>`;
      } finally {
        btn.disabled = false;
        btn.textContent = label;
      }
    };
    $("cpDiscBtn").onclick = async () => {
      const artist = $("cpArtist").value.trim();
      const out = $("cpDiscOut");
      if (!artist) {
        toast("Enter an artist name first");
        return;
      }
      out.innerHTML = '<p class="feat-status">Looking up MusicBrainz…</p>';
      try {
        const d = await api("/api/gaps/discography?artist=" + encodeURIComponent(artist));
        if (gen !== utilGen) return;
        if (d.error) {
          out.innerHTML = `<p class="feat-status error">${esc(d.error)}</p>`;
          return;
        }
        out.innerHTML =
          `<p class="feat-status">You own <b>${fmtNum((d.owned || []).length)}</b> of <b>${fmtNum(d.total)}</b> studio albums by <b>${esc(d.artist)}</b>.</p>` +
          ((d.missing || []).length
            ? `<h4>Missing (${fmtNum(d.missing.length)})</h4><ul class="feat-list">${d.missing.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>`
            : '<p class="feat-status">Complete discography.</p>');
      } catch (err) {
        if (gen === utilGen)
          out.innerHTML = `<p class="feat-status error">Discography failed: ${esc(errMsg(err))}</p>`;
      }
    };
  }

  async function showDiskUsage() {
    const gen = ++utilGen;
    showUtility(
      "Disk usage",
      `<div class="feat-stack">
        <p class="muted">Where the current library's bytes live, biggest folder first. Click a tile to copy its path.</p>
        <div class="feat-actions">
          <label for="duDepth">Depth</label>
          <select id="duDepth"><option value="1">1 folder level</option><option value="2">2 folder levels</option></select>
          <button class="btn sm primary" id="duLoadBtn" type="button">Load disk usage</button>
        </div>
        <div id="duOut"><p class="feat-status">Choose a depth and load.</p></div>
      </div>`,
    );
    const load = async () => {
      const out = $("duOut");
      const depth = $("duDepth").value;
      out.innerHTML = '<p class="feat-status">Loading…</p>';
      try {
        await saveConfig();
        const d = await api(`/api/disk-usage?library=${encodeURIComponent(libraryKind)}&depth=${encodeURIComponent(depth)}`);
        if (gen !== utilGen) return;
        renderDisk(out, d);
      } catch (err) {
        if (gen === utilGen)
          out.innerHTML = `<p class="feat-status error">Disk usage failed: ${esc(errMsg(err))}</p>`;
      }
    };
    $("duLoadBtn").onclick = load;
    $("duDepth").onchange = load;
  }

  function renderDisk(out, d) {
    const folders = d.folders || [];
    const total = +d.total_bytes || 0;
    if (!folders.length) {
      out.innerHTML = '<p class="feat-status">No files in the current library yet — run a scan first.</p>';
      return;
    }
    const tiles = folders
      .slice(0, TREEMAP_LIMIT)
      .map(
        (f) =>
          `<button class="feat-tile" type="button" style="flex:${Math.max(0.02, (+f.bytes || 0) / (total || 1))} 1 0" title="${esc(f.folder)} — ${esc(fmtBytes(f.bytes))} · ${esc(fmtNum(f.files))} files" data-folder="${esc(f.folder)}">${esc(pathBase(f.folder))} · ${sharePct(f.bytes, total)}%</button>`,
      )
      .join("");
    out.innerHTML =
      `<p class="feat-status"><b>${fmtBytes(total)}</b> total across <b>${fmtNum(folders.length)}</b> folder(s)</p>` +
      `<div class="feat-treemap" role="group" aria-label="Disk usage treemap">${tiles}</div>` +
      `<p class="feat-status" id="duPicked"></p>` +
      table(
        ["Folder", "Size", "Share", "Files"],
        folders.slice(0, DISPLAY_CAP).map(
          (f) =>
            `<tr><td class="feat-path" title="${esc(f.folder)}">${esc(f.folder)}</td><td>${fmtBytes(f.bytes)}</td><td>${sharePct(f.bytes, total)}%</td><td>${fmtNum(f.files)}</td></tr>`,
        ),
      ) +
      capNote(folders.length, Math.min(folders.length, DISPLAY_CAP));
    out.querySelectorAll("[data-folder]").forEach((t) => {
      t.onclick = async () => {
        const p = t.dataset.folder;
        const picked = $("duPicked");
        try {
          await navigator.clipboard.writeText(p);
          if (picked) picked.textContent = `Copied: ${p}`;
        } catch (_) {
          if (picked) picked.textContent = p;
        }
      };
    });
  }

  async function loadHistSummary() {
    const el = $("histSummary");
    if (!el) return;
    try {
      const d = await api("/api/history/summary?library=video");
      const parts = (d.sources || []).map(
        (s) => `${esc(s.source)}: ${fmtNum(s.entries)} entries${s.last ? ` (latest ${esc(fmtWhen(s.last))})` : ""}`,
      );
      el.innerHTML = parts.length
        ? parts.join("<br>") + `<br>${fmtNum(d.titles)} distinct title(s) remembered`
        : "No imported history yet.";
    } catch (_) {
      el.textContent = "";
    }
  }

  function wireSettings() {
    const lastfmBtn = $("lastfmSyncBtn");
    if (lastfmBtn) {
      lastfmBtn.onclick = async () => {
        const label = lastfmBtn.textContent;
        lastfmBtn.disabled = true;
        try {
          await saveConfig();
          const job = await runJob("lastfm", "music", lastfmBtn);
          toast(`Last.fm: ${fmtNum(job.result?.tracks)} plays, ${fmtNum(job.result?.matched)} tracks matched`);
          refreshProgress();
        } catch (err) {
          toast("Last.fm sync failed: " + errMsg(err));
        } finally {
          lastfmBtn.disabled = false;
          lastfmBtn.textContent = label;
        }
      };
    }
    const serverBtn = $("serverSyncBtn");
    if (serverBtn) {
      serverBtn.onclick = async () => {
        const label = serverBtn.textContent;
        serverBtn.disabled = true;
        try {
          await saveConfig();
          const started = await postJson("/api/history/sync-server", {});
          const job = await finishJob(started, serverBtn);
          toast(`Server play data for ${fmtNum(job.result?.files)} file(s), ${fmtNum(job.result?.matched)} matched`);
          loadResults();
        } catch (err) {
          toast("Server sync failed: " + errMsg(err));
        } finally {
          serverBtn.disabled = false;
          serverBtn.textContent = label;
        }
      };
    }
    const importBtn = $("histImportBtn");
    if (importBtn) {
      importBtn.onclick = async () => {
        const file = $("histFile")?.files?.[0];
        if (!file) {
          toast("Choose a Letterboxd CSV or Trakt JSON file first");
          return;
        }
        try {
          const content = await file.text();
          const r = await postJson("/api/history/import", {
            source: $("histSource").value,
            content,
            library: "video",
          });
          toast(r.message || `Imported ${fmtNum(r.entries)} entries, matched ${fmtNum(r.matched)} titles`);
          loadHistSummary();
          loadResults();
        } catch (err) {
          toast("History import failed: " + errMsg(err));
        }
      };
    }
    loadHistSummary();
  }

  function wireButtons() {
    const cleanupBtn = $("cleanupBtn");
    if (cleanupBtn) cleanupBtn.onclick = showCleanup;
    const completenessBtn = $("completenessBtn");
    if (completenessBtn) completenessBtn.onclick = showCompleteness;
    const diskBtn = $("diskBtn");
    if (diskBtn) diskBtn.onclick = showDiskUsage;
    const dismiss = $("heldDismiss");
    if (dismiss) {
      dismiss.onclick = () => {
        heldDismissedKey = heldKey;
        const banner = $("heldBanner");
        if (banner) banner.hidden = true;
      };
    }
  }

  window.StreamCheckFeatures = {
    showCleanup,
    showCompleteness,
    showDiskUsage,
    refreshProgress,
    onFeatureState,
    openArchive,
  };
  wireButtons();
  wireSettings();
})();
