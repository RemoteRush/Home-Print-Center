/* Home Print Center — vanilla JS dashboard (no framework, per project rules). */
"use strict";

const $ = (sel) => document.querySelector(sel);

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function fmtBytes(n) {
  if (n == null) return "—";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i ? 1 : 0)} ${u[i]}`;
}

let activePrinter = "";
async function api(path, opts = {}) {
  const target = activePrinter;
  const queueHeader = target ? { "X-HPC-Queue": target } : {};
  try {
    const res = await fetch(path, { ...opts, redirect: "error",
      headers: { "X-Requested-With": "XMLHttpRequest", ...queueHeader, ...opts.headers } });
    const text = await res.text();
    let body = null;
    try { body = text ? JSON.parse(text) : null; } catch { /* non-JSON */ }
    return { ok: res.ok, status: res.status, body, text };
  } catch {
    return {ok:false, status:0, body:{detail:"Connection lost. Check the queue before retrying."}};
  }
}

function newIdemKey(prefix) {
  const rand = crypto.getRandomValues(new Uint8Array(6));
  const hex = [...rand].map((b) => b.toString(16).padStart(2, "0")).join("");
  return `${prefix}-${Date.now()}-${hex}`.slice(0, 64);
}

/* ---------- status ---------- */
async function loadStatus(fresh = false) {
  const url = fresh ? "/api/admin/status" : "/api/status";
  const target = activePrinter;
  const r = await api(url);
  if (target !== activePrinter) return;
  const el = $("#status-body");
  if (!r.ok || !r.body) { el.textContent = `error ${r.status}`; $("#conn-state").textContent = "offline"; return; }
  const s = r.body;
  $("#conn-state").textContent = s.source === "cups" ? "CUPS connected" : s.state === 3 ? "printer idle"
    : s.state === 4 ? "printing" : s.state === 5 ? "stopped" : "printer unreachable";
  const empty = (s.ink || []).filter(m => m.level === 0).map(m => m.name);
  $("#phone-ink").textContent = empty.length
    ? "Empty cartridge: " + empty.join(", ") + ". Check the printer before continuing."
    : "Check ink and paper before printing.";
  const inkHtml = (s.ink || []).map((m) => {
    if (!Number.isFinite(m.level) || m.level < 0 || m.level > 100) {
      return `<div class="muted">${esc(m.name)} — unknown</div>`;
    }
    const pct = m.level;
    const low = pct <= 10 ? " ink-low" : "";
    return `<div class="ink${low}">
      <div class="ink-label"><span>${esc(m.name)}</span><span>${pct}%</span></div>
      <div class="ink-bar"><div style="width:${pct}%"></div></div>
    </div>`;
  }).join("") || '<div class="muted">Ink levels unavailable</div>';
  el.innerHTML = `
    <div class="status-grid">
      <div><strong>${esc(s.make_and_model || "Printer")}</strong></div>
      <div>state: <strong>${esc(s.state_text || "?")}</strong>${s.state_reasons?.length ? ` <span class="muted">(${esc(s.state_reasons.join(", "))})</span>` : ""}</div>
      <div>accepting jobs: ${s.accepting_jobs === true ? "yes" : s.accepting_jobs === false ? "<strong>no</strong>" : "?"}</div>
      <div>checked: <span class="muted">${esc(s.checked_at || "")}</span></div>
      ${s.error ? `<div class="warn">${esc(s.error)}</div>` : ""}
    </div>
    <div class="ink-wrap">${inkHtml}</div>`;
}

/* ---------- queue ---------- */
async function loadQueue() {
  const target = activePrinter;
  const r = await api("/api/queue");
  if (target !== activePrinter) return;
  const el = $("#queue-body");
  $("#queue-name").textContent = r.body?.queue ? `(${r.body.queue})` : "";
  if (!r.ok || !r.body) { el.textContent = `error ${r.status}`; return; }
  const jobs = r.body.jobs || [];
  el.innerHTML = jobs.length
    ? `<table><thead><tr><th>Job</th><th>User</th><th>Size</th><th>When</th><th></th></tr></thead><tbody>${
        jobs.map((j) => `<tr><td>${esc(j.job)}</td><td>${esc(j.user)}</td>
          <td>${fmtBytes(j.bytes)}</td><td class="muted">${esc(j.when)}</td>
          <td>${j.cancelable ? `<button class="small danger" data-cancel="${esc(j.job)}">Cancel</button>` : ""}</td></tr>`).join("")
      }</tbody></table>`
    : '<div class="muted">queue empty</div>';
  el.querySelectorAll("[data-cancel]").forEach((btn) => {
    btn.onclick = async () => {
      if (activePrinter !== target) return;
      const r2 = await api("/api/queue/cancel", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job: btn.dataset.cancel }),
      });
      showResult($("#queue-body"), r2.ok ? "Cancelled" : (r2.body?.detail || "Cancel failed"), !r2.ok);
      setTimeout(loadQueue, 1500);
    };
  });
}

function showResult(el, msg, isError = false) {
  el.innerHTML = `<div class="${isError ? "warn" : "ok"}">${esc(msg)}</div>`;
}

/* ---------- print ---------- */
$("#print-form").addEventListener("change", () => { delete $("#print-submit").dataset.key; });
$("#print-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if ($("#printer").value !== activePrinter) return;
  const file = $("#print-file").files[0];
  if (!file) return;
  const btn = $("#print-submit");
  if (btn.disabled) return;
  btn.disabled = true;
  const key = btn.dataset.key ||= newIdemKey("print");
  const fd = new FormData();
  fd.append("file", file);
  fd.append("copies", $("#print-copies").value || "1");
  if ($("#print-sides").value) fd.append("sides", $("#print-sides").value);
  const r = await api("/api/print", {
    method: "POST",
    headers: { "X-Idempotency-Key": key },
    body: fd,
  });
  btn.disabled = false;
  const out = $("#print-result");
  if (r.ok && r.body?.status === "submitted") {
    delete btn.dataset.key;
    showResult(out, `submitted as CUPS job ${r.body.cups_job || "?"}` +
      (r.body.duplicate ? " (duplicate key — original returned)" : ""));
  } else {
    showResult(out, r.body?.detail || r.body?.error || r.body?.status || "Request failed", true);
  }
});

/* ---------- scan ---------- */
$("#scan-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const btn = $("#scan-submit");
  btn.disabled = true;
  showResult($("#scan-result"), "scanning… (may take a while at high dpi)");
  const r = await api("/api/scan", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source: $("#scan-source").value,
      resolution: Number($("#scan-res").value),
      mode: $("#scan-mode").value,
      format: $("#scan-fmt").value,
      pages: Number($("#scan-pages").value),
      title: $("#scan-title").value || "scan",
    }),
  });
  btn.disabled = false;
  const out = $("#scan-result");
  if (r.ok) {
    showResult(out, r.body.warning || "Saved " + r.body.name, !!r.body.warning);
    const download = document.createElement("button");
    download.type = "button";
    download.textContent = "Download";
    download.onclick = async () => {
      try {
        const res = await fetch(r.body.download, {redirect:"error"});
        if (!res.ok) throw Error();
        const link = document.createElement("a");
        link.href = URL.createObjectURL(await res.blob());
        link.download = r.body.name;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      } catch { showResult(out, "Download failed. Check the connection.", true); }
    };
    out.append(download);
  } else {
    showResult(out, r.body?.detail || r.body?.error || r.body?.status || "Request failed", true);
  }
});

/* ---------- copy ---------- */
$("#copy-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  if ($("#printer").value !== activePrinter) return;
  const btn = $("#copy-submit");
  btn.disabled = true;
  showResult($("#copy-result"), "copying… (scan then print; do not close)");
  const key = $("#copy-idem").value ||= newIdemKey("copy");
  const r = await api("/api/copy", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      idempotency_key: key,
      source: $("#copy-source").value,
      resolution: Number($("#copy-res").value),
      mode: "Color",
      copies: Number($("#copy-copies").value),
      sides: $("#copy-sides").value || undefined,
    }),
  });
  btn.disabled = false;
  const out = $("#copy-result");
  if (r.ok && r.body?.status === "submitted") {
    $("#copy-idem").value = "";
    showResult(out, r.body.duplicate
      ? "duplicate key — original result returned (no reprint)"
      : `copy submitted as CUPS job ${r.body.cups_job || "?"}`);
  } else {
    showResult(out, r.body?.detail || r.body?.error || r.body?.status || "Request failed", true);
  }
});

/* ---------- admin ---------- */
function showAdmin(obj) {
  $("#admin-output").innerHTML = `<pre>${esc(JSON.stringify(obj, null, 2))}</pre>`;
}

$("#admin-status").onclick = async () => {
  const r = await api("/api/admin/status");
  showAdmin(r.body || { error: r.status });
  loadStatus();
};
$("#admin-history").onclick = async () => {
  const r = await api("/api/admin/history?limit=50");
  showAdmin(r.body || { error: r.status });
};
$("#admin-cleanup").onclick = async () => {
  const r = await api("/api/admin/cleanup", { method: "POST" });
  showAdmin(r.body || { error: r.status });
};
$("#admin-retention").onclick = async () => {
  const r = await api("/api/admin/retention", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ days: Number($("#retention-days").value) }),
  });
  showAdmin(r.body || { error: r.status });
};

/* ---------- theme ---------- */
function applyTheme(t) {
  document.documentElement.dataset.theme = t;
  localStorage.setItem("hpc-theme", t);
}
$("#theme-toggle").onclick = () => {
  const cur = document.documentElement.dataset.theme || "auto";
  applyTheme(cur === "dark" ? "light" : "dark");
};
applyTheme(localStorage.getItem("hpc-theme") || "auto");

/* ---------- boot ---------- */
$("#refresh-status").onclick = () => loadStatus(true).catch(() => {});
$("#refresh-queue").onclick = () => loadQueue();
let refreshing = false;
async function refresh() {
  if (!activePrinter || refreshing || document.hidden) return;
  refreshing = true;
  try { await Promise.all([loadStatus(),loadQueue()]); }
  finally { refreshing = false; }
}
document.addEventListener("visibilitychange", refresh);
setInterval(refresh, 60000);
/* Share Sheet sends a temporary PDF and opens this page. Only a deliberate
   submit reaches the confirmation route. Reloads only read the job state. */
const phoneUrl = $("#phone-url");
phoneUrl.value = location.origin + "/api/iphone";
$("#phone-copy").onclick = async () => {
  phoneUrl.focus();
  phoneUrl.select();
  phoneUrl.setSelectionRange(0, phoneUrl.value.length);
  let copied = false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(phoneUrl.value);
      copied = true;
    } else {
      copied = document.execCommand("copy");
    }
  } catch { /* HTTP over a private tunnel may lack clipboard access. */ }
  $("#phone-hint").textContent = copied ? "Copied" : "Touch and hold the address to copy.";
};

const sheet = $("#phone-review");
const info = $("#phone-info");
const options = $("#phone-options");
let draft = "";
let sending = false;

function describeJob(job) {
  if (job.status === "submitted") return "Sent to the queue as " + job.cups_job + ".";
  if (job.status === "discarded") return "PDF discarded. Nothing printed.";
  return "Submission " + job.status + ". Check the queue before starting another job.";
}

async function reviewPhone() {
  if (sending || !activePrinter) return;
  const match = /^#review=([a-f0-9]{32})$/.exec(location.hash);
  $("#phone-guide").open = location.hash === "#iphone";
  if (!match) {
    if (sheet.open) sheet.close();
    return;
  }
  const id = draft = match[1];
  options.hidden = true;
  options.reset();
  $("#phone-printer").value = activePrinter;
  $("#phone-print").textContent = "Print 1 copy";
  info.textContent = "Checking your PDF…";
  if (!sheet.open) sheet.showModal();
  const result = await api("/api/iphone/" + id);
  if (draft !== id || !sheet.open) return;
  if (!result.ok || !result.body) {
    info.textContent = result.body?.detail || "Cannot open the draft. Check Tailscale.";
  } else if (result.body.status === "ready") {
    const end = new Date(result.body.expires * 1000);
    info.textContent = "PDF · " + fmtBytes(result.body.bytes) +
      " · Confirm by " + end.toLocaleTimeString([], {hour:"numeric",minute:"2-digit"});
    options.hidden = false;
  } else {
    info.textContent = describeJob(result.body);
  }
}

$("#phone-copies").oninput = (event) => {
  const n = event.target.value;
  $("#phone-print").textContent = "Print " + n + (n === "1" ? " copy" : " copies");
};
async function finishPhone(action) {
  if (sending || !draft || options.hidden) return;
  if (action === "confirm" && $("#phone-printer").value !== activePrinter) return;
  sending = true;
  const body = {draft};
  if (action === "confirm") {
    body.copies = Number($("#phone-copies").value);
    body.sides = $("#phone-sides").value;
  }
  options.hidden = true;
  $("#phone-close").disabled = true;
  info.textContent = action === "confirm" ? "Sending to the queue…" : "Discarding…";
  try {
    const result = await api("/api/iphone/" + action, {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
    });
    if (result.ok && result.body) {
      info.textContent = describeJob(result.body);
      if (action === "confirm") loadQueue();
    } else {
      info.textContent = result.body?.detail || "Check the queue before trying again.";
      if (result.status === 409) options.hidden = false;
    }
  } finally {
    sending = false;
    $("#phone-close").disabled = false;
  }
}
options.onsubmit = event => event.preventDefault();
$("#phone-print").onclick = () => { if (options.reportValidity()) finishPhone("confirm"); };
$("#phone-discard").onclick = () => finishPhone("discard");
$("#phone-close").onclick = () => sheet.close();
sheet.oncancel = event => { if (sending) event.preventDefault(); };
sheet.onclose = () => {
  draft = "";
  if (location.hash.startsWith("#review=")) history.replaceState(null, "", location.pathname);
};
function choosePrinter(name) {
  activePrinter = name;
  $("#printer").value = $("#phone-printer").value = name;
  $("#queue-body").textContent = $("#status-body").textContent = "Checking printer…";
  $("#phone-ink").textContent = "Check ink and paper before printing.";
  $("#print-submit").textContent = "Print to " + name;
  $("#copy-submit").textContent = "Copy to " + name;
  loadQueue();
  loadStatus();
}

async function startDashboard() {
  const result = await api("/api/devices");
  const names = result.body?.queues;
  if (!result.ok || !Array.isArray(names) || !names.length) {
    $("#device-note").textContent = "Cannot load printers. Check the service and reload.";
    $("#conn-state").textContent = "offline";
    return;
  }
  for (const el of [$("#printer"), $("#phone-printer")]) {
    el.replaceChildren(...names.map(name => new Option(name, name)));
    el.disabled = names.length === 1;
    el.onchange = () => {
      if (sending || $("#print-submit").disabled || $("#copy-submit").disabled) {
        el.value = activePrinter;
        return;
      }
      choosePrinter(el.value);
    };
  }
  $("#retention-days").value = result.body.retention;
  $("#scan-card").hidden = $("#copy-card").hidden = !result.body.scanner;
  $("#device-note").textContent = result.body.scanner ? "Shared scanner enabled" : "Print only";
  $("#print-submit").disabled = false;
  choosePrinter(names[0]);
  window.addEventListener("hashchange", reviewPhone);
  reviewPhone();
}
startDashboard();

/* An explicit check never installs anything or grants the web app Docker access. */
const updates = $("#updates");
$("#update-close").onclick = () => updates.close();
$("#check-updates").onclick = async function () {
  const status = $("#update-status");
  const notes = $("#update-notes");
  const repo = "https://github.com/RemoteRush/Home-Print-Center";
  const version = value => typeof value === "string" && /^[a-f0-9]{40}$/.test(value) ? value : "";
  this.disabled = true;
  $("#update-help").hidden = true;
  $("#installed-version").textContent = $("#latest-version").textContent = "…";
  status.textContent = "Checking GitHub…";
  notes.href = repo + "/blob/main/CHANGELOG.md";
  updates.showModal();
  try {
    const result = await api("/api/updates/check", {method:"POST", body:"{}", signal:globalThis.AbortSignal?.timeout?.(12000)});
    const installed = version(result.body?.installed);
    const latest = version(result.body?.latest);
    $("#installed-version").textContent = installed.slice(0, 12) || "Unknown";
    $("#latest-version").textContent = latest.slice(0, 12) || "Unavailable";
    if (!result.ok || !latest) {
      status.textContent = "Couldn’t check for updates. Try again in a minute.";
    } else if (!installed) {
      status.textContent = "This build has no Git revision. Run the server updater with --check to compare versions.";
    } else if (installed === latest) {
      status.textContent = "You’re up to date.";
    } else {
      status.textContent = "A different version is available on GitHub.";
      $("#update-command").textContent = "python3 -IB scripts/update.py" + (result.body.production ? " --production" : "");
      $("#update-help").hidden = false;
    }
  } catch {
    status.textContent = "Couldn’t reach Home Print Center. Try again.";
  } finally {
    this.disabled = false;
  }
};
