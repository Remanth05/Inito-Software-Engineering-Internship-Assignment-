(() => {
  const state = {
    status: "all",
    search: "",
    selectedId: null,
    detailTab: "overview",
    repOffset: 0,
    repLimit: 25,
    repTotal: 0,
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function pillClass(status) {
    return `pill pill-${status}`;
  }

  async function apiGet(url) {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    return res.json();
  }

  async function loadState() {
    const qs = new URLSearchParams({ status: state.status, search: state.search });
    const data = await apiGet(`/api/state?${qs}`);
    renderSummary(data.last_file, data.files);
    renderCounts(data.status_counts);
    renderTable(data.issues, data.files.length > 0);
    if (state.selectedId) {
      const stillExists = data.issues.some((i) => i.issue_id === state.selectedId);
      if (stillExists || state.status !== "all" || state.search) {
        await loadDetail(state.selectedId, false);
      } else {
        closeDetail();
      }
    }
  }

  function renderSummary(last, files) {
    const bar = $("summary-bar");
    const strip = $("files-strip");
    if (!last) {
      bar.classList.add("hidden");
      strip.classList.add("hidden");
      return;
    }
    bar.classList.remove("hidden");
    bar.innerHTML = [
      `<span class="sum-file">File #${last.file_seq}: ${esc(last.filename)}</span>`,
      `<span class="sum-item">Added <strong>${last.added_count.toLocaleString()}</strong></span>`,
      `<span class="sum-item">Duplicates <strong>${last.duplicate_count.toLocaleString()}</strong></span>`,
      `<span class="sum-item">Invalid <strong>${last.invalid_count.toLocaleString()}</strong></span>`,
      `<span class="sum-item">Blocks <strong>${last.total_blocks.toLocaleString()}</strong></span>`,
    ].join("");

    strip.classList.remove("hidden");
    strip.innerHTML = files
      .map((f, i) => {
        const cls = i === files.length - 1 ? "file-chip latest" : "file-chip";
        return `<span class="${cls}">#${f.file_seq} ${esc(f.filename)} (+${f.added_count})</span>`;
      })
      .join("");
  }

  function renderCounts(counts) {
    const total = (counts.new || 0) + (counts.ongoing || 0) + (counts.back || 0) + (counts.quiet || 0);
    $("cnt-all").textContent = total;
    $("cnt-new").textContent = counts.new || 0;
    $("cnt-ongoing").textContent = counts.ongoing || 0;
    $("cnt-back").textContent = counts.back || 0;
    $("cnt-quiet").textContent = counts.quiet || 0;
  }

  function renderTable(issues, hasFiles) {
    const empty = $("empty-state");
    const table = $("issues-table");
    const tbody = $("issues-tbody");

    if (!issues.length) {
      table.classList.add("hidden");
      empty.classList.remove("hidden");
      empty.querySelector("h2").textContent = hasFiles
        ? "No matching issues"
        : "No reports imported yet";
      empty.querySelector("p").textContent = hasFiles
        ? "Try another status filter or search query."
        : "Import a weekly crash report file to group reports into issues and track them across releases.";
      return;
    }

    empty.classList.add("hidden");
    table.classList.remove("hidden");

    tbody.innerHTML = issues
      .map((iss, idx) => {
        const crashPct = iss.total_reports
          ? Math.round((100 * iss.crashed_reports) / iss.total_reports)
          : 0;
        const rowCls = [
          iss.issue_id === state.selectedId ? "selected" : "",
          iss.status === "quiet" ? "is-quiet" : "",
        ]
          .filter(Boolean)
          .join(" ");
        const rels = iss.releases
          .map((r) => `<span class="rel-badge">${esc(r)}</span>`)
          .join("");
        return `
          <tr data-id="${esc(iss.issue_id)}" class="${rowCls}">
            <td class="col-rank">${idx + 1}</td>
            <td>
              <div class="issue-title">${esc(iss.title)}</div>
              <div class="issue-sub">
                <code>${esc(iss.issue_id)}</code>
                <span>${crashPct}% crashed</span>
              </div>
            </td>
            <td><span class="${pillClass(iss.status)}">${esc(iss.status)}</span></td>
            <td class="num">${iss.score.toFixed(1)}</td>
            <td class="num">${iss.cur_users} / ${iss.cur_reports}</td>
            <td class="num">${iss.total_users} / ${iss.total_reports}</td>
            <td>${rels}</td>
          </tr>`;
      })
      .join("");

    tbody.querySelectorAll("tr").forEach((tr) => {
      tr.addEventListener("click", () => {
        state.selectedId = tr.dataset.id;
        state.repOffset = 0;
        tbody.querySelectorAll("tr").forEach((r) => r.classList.remove("selected"));
        tr.classList.add("selected");
        loadDetail(state.selectedId, true);
      });
    });
  }

  async function loadDetail(issueId, switchOverview) {
    let issue;
    try {
      issue = await apiGet(`/api/issues/${encodeURIComponent(issueId)}`);
    } catch {
      closeDetail();
      return;
    }

    document.querySelector(".workspace").classList.add("with-detail");
    $("detail-panel").classList.remove("hidden");

    $("detail-id").textContent = issue.issue_id;
    const statusEl = $("detail-status");
    statusEl.textContent = issue.status;
    statusEl.className = pillClass(issue.status);
    $("detail-title").textContent = issue.title;
    $("detail-report-count").textContent = issue.total_reports;

    const crashPct = issue.total_reports
      ? `${((100 * issue.crashed_reports) / issue.total_reports).toFixed(0)}%`
      : "0%";
    $("m-score").textContent = issue.score.toFixed(2);
    $("m-cur").textContent = `${issue.cur_users}u / ${issue.cur_reports}r`;
    $("m-tot").textContent = `${issue.total_users}u / ${issue.total_reports}r`;
    $("m-crash").textContent = crashPct;
    $("m-first").textContent = issue.first_seen;
    $("m-last").textContent = issue.last_seen;
    $("m-releases").innerHTML = issue.releases
      .map((r) => `<span class="rel-badge">${esc(r)}</span>`)
      .join("");

    const maxRep = Math.max(1, ...issue.weekly.map((w) => w.reports));
    $("weekly-bars").innerHTML = issue.weekly
      .map((w) => {
        const pct = Math.round((100 * w.reports) / maxRep);
        return `
          <div class="wbar-row">
            <span class="wbar-label" title="${esc(w.filename)}">#${w.file_seq} ${esc(w.filename)}</span>
            <div class="wbar-track"><div class="wbar-fill" style="width:${pct}%"></div></div>
            <span class="wbar-num">${w.users}u / ${w.reports}r</span>
          </div>`;
      })
      .join("");

    $("example-stack").textContent = issue.example_stack;

    if (switchOverview) {
      setDetailTab("overview");
    } else if (state.detailTab === "reports") {
      await loadReports(issueId);
    }
  }

  function closeDetail() {
    state.selectedId = null;
    $("detail-panel").classList.add("hidden");
    document.querySelector(".workspace").classList.remove("with-detail");
    document.querySelectorAll("#issues-tbody tr").forEach((r) => r.classList.remove("selected"));
  }

  function setDetailTab(tab) {
    state.detailTab = tab;
    document.querySelectorAll(".dtab").forEach((b) => {
      b.classList.toggle("active", b.dataset.dtab === tab);
    });
    $("dtab-overview").classList.toggle("hidden", tab !== "overview");
    $("dtab-reports").classList.toggle("hidden", tab !== "reports");
    if (tab === "reports" && state.selectedId) {
      loadReports(state.selectedId);
    }
  }

  async function loadReports(issueId) {
    const qs = new URLSearchParams({ limit: state.repLimit, offset: state.repOffset });
    const data = await apiGet(`/api/issues/${encodeURIComponent(issueId)}/reports?${qs}`);
    state.repTotal = data.total;
    const start = data.total === 0 ? 0 : data.offset + 1;
    const end = Math.min(data.offset + data.reports.length, data.total);
    $("reports-showing").textContent = `Showing ${start}–${end} of ${data.total} reports`;
    $("rep-prev").disabled = data.offset <= 0;
    $("rep-next").disabled = data.offset + data.limit >= data.total;

    $("reports-list").innerHTML = data.reports
      .map((r) => {
        const user = r.user_id || "anonymous";
        const crashLabel = r.crashed
          ? `<span class="rep-crash">crashed</span>`
          : `<span class="rep-caught">caught</span>`;
        return `
          <div class="rep-card">
            <div class="rep-head">
              <span class="rep-id">${esc(r.report_id)}</span>
              ${crashLabel}
              <span class="rep-meta">${esc(r.release)}</span>
              <span class="rep-meta">${esc(user)}</span>
              <span class="rep-meta">${esc(r.device)}</span>
              <span class="rep-meta">${esc(r.time)}</span>
              <span class="rep-meta">#${r.file_seq}</span>
            </div>
            <div class="rep-body hidden"><pre>${esc(r.stack_trace)}</pre></div>
          </div>`;
      })
      .join("");

    document.querySelectorAll(".rep-head").forEach((head) => {
      head.addEventListener("click", () => {
        head.nextElementSibling.classList.toggle("hidden");
      });
    });
  }

  async function ingestFiles(fileList) {
    const files = Array.from(fileList);
    if (!files.length) return;
    const statusEl = $("upload-status");
    for (let i = 0; i < files.length; i++) {
      const file = files[i];
      statusEl.textContent = `Processing ${file.name} (${i + 1}/${files.length})...`;
      const res = await fetch(`/api/ingest?filename=${encodeURIComponent(file.name)}`, {
        method: "POST",
        headers: {
          "Content-Type": "text/plain; charset=utf-8",
        },
        body: file,
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ error: res.statusText }));
        statusEl.textContent = `Failed: ${err.error}`;
        return;
      }
      await loadState();
    }
    statusEl.textContent = `Imported ${files.length} file${files.length === 1 ? "" : "s"}.`;
    setTimeout(() => {
      if (statusEl.textContent.startsWith("Imported")) statusEl.textContent = "";
    }, 4000);
  }

  $("file-input").addEventListener("change", (e) => {
    ingestFiles(e.target.files);
    e.target.value = "";
  });

  const drop = $("drop-zone");
  drop.addEventListener("dragover", (e) => {
    e.preventDefault();
    drop.classList.add("dragover");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("dragover"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("dragover");
    ingestFiles(e.dataTransfer.files);
  });

  $("reset-btn").addEventListener("click", async () => {
    if (!confirm("Clear all imported files and reset all issues?")) return;
    await fetch("/api/reset", { method: "POST" });
    closeDetail();
    state.status = "all";
    state.search = "";
    $("search-input").value = "";
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.status === "all"));
    await loadState();
  });

  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.status = btn.dataset.status;
      document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t === btn));
      loadState();
    });
  });

  let searchTimer = null;
  $("search-input").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.search = e.target.value;
      loadState();
    }, 150);
  });

  $("close-detail").addEventListener("click", closeDetail);

  document.querySelectorAll(".dtab").forEach((btn) => {
    btn.addEventListener("click", () => setDetailTab(btn.dataset.dtab));
  });

  $("rep-prev").addEventListener("click", () => {
    state.repOffset = Math.max(0, state.repOffset - state.repLimit);
    if (state.selectedId) loadReports(state.selectedId);
  });
  $("rep-next").addEventListener("click", () => {
    if (state.repOffset + state.repLimit < state.repTotal) {
      state.repOffset += state.repLimit;
      if (state.selectedId) loadReports(state.selectedId);
    }
  });

  loadState();
})();
