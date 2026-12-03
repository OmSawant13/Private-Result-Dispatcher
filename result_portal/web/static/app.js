/**
 * app.js — Result Distribution Portal (ITM Skills University)
 * Flow: 1 upload result sheet → 2 upload email list → 3 review doubtful rows → 4 send.
 */

import { initializeApp } from "https://www.gstatic.com/firebasejs/10.14.1/firebase-app.js";
import { getAuth, signInWithPopup, GoogleAuthProvider, signOut, onAuthStateChanged }
  from "https://www.gstatic.com/firebasejs/10.14.1/firebase-auth.js";

// -----------------------------------------------------------------------------
// Firebase (Google sign-in; the Gmail token is used to send from the admin's account)
// -----------------------------------------------------------------------------
const firebaseApp = initializeApp({
  apiKey: "AIzaSyA7lu4Q29sCV7Apfc7_6ZrMj-K3FZ9jGU4",
  authDomain: "result-6edca.firebaseapp.com",
  projectId: "result-6edca",
  storageBucket: "result-6edca.firebasestorage.app",
  messagingSenderId: "172306588841",
  appId: "1:172306588841:web:4ba1ed30b740de24e8b5b8",
  measurementId: "G-55KEB1GEHJ",
});
const auth = getAuth(firebaseApp);
const google = new GoogleAuthProvider();
google.addScope("https://www.googleapis.com/auth/gmail.send");
google.setCustomParameters({ prompt: "select_account" });

// Every /api call carries the Firebase ID token (the server checks it when ADMIN_EMAILS is set).
const rawFetch = window.fetch.bind(window);
window.fetch = async (url, opts = {}) => {
  if (typeof url === "string" && url.startsWith("/api/")) {
    if (auth.currentUser) {
      const token = await auth.currentUser.getIdToken();
      opts = { ...opts, headers: { ...(opts.headers || {}), Authorization: `Bearer ${token}` } };
    }
    const res = await rawFetch(url, opts);
    if (res.status === 401 || res.status === 403) {
      const body = await res.clone().json().catch(() => ({}));
      notifyAuth(body.detail || "Not allowed.", "error");
      if (res.status === 403) { await signOut(auth).catch(() => {}); showView("auth"); }
    }
    return res;
  }
  return rawFetch(url, opts);
};

// -----------------------------------------------------------------------------
// Helpers and state
// -----------------------------------------------------------------------------
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const gmailToken = () => sessionStorage.getItem("google_access_token");
const isVerified = (s) => s.review_status === "VERIFIED";
const isReady = (s) => isVerified(s) && !!s.email;
const isPass = (s) => s.overall_result === "PASS" && !s.total_fail;

const State = {
  user: null,
  stats: {},
  students: [],
  tab: "ALL",
  query: "",
  busy: false,
  current: null,         // student open in the dialog
  reviewMode: false,     // dialog opened from "Start review": Save & next walks the review queue
  selected: new Set(),   // roll numbers the admin ticked for "Send to selected" (ready students only)
};

// -----------------------------------------------------------------------------
// Start
// -----------------------------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  if (location.hostname === "127.0.0.1") { location.href = location.href.replace("127.0.0.1", "localhost"); return; }
  wire();
  onAuthStateChanged(auth, (user) => {
    if (user) {
      State.user = { name: user.displayName || user.email.split("@")[0], email: user.email, photo: user.photoURL || "" };
      showUser(State.user);
      showView("portal");
    } else {
      State.user = null;
      showUser(null);
      showView("auth");
    }
  });
});

function wire() {
  document.querySelectorAll(".js-signin").forEach(b => b.addEventListener("click", signIn));
  $("btn-sign-out").addEventListener("click", signOutUser);

  // Uploads: both cards post to the same endpoint; the server tells sheet and list apart
  document.querySelectorAll("[data-input]").forEach(el => {
    const input = $(el.dataset.input);
    el.addEventListener("click", () => input.click());
    el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
    if (el.classList.contains("drop")) {
      ["dragenter", "dragover"].forEach(n => el.addEventListener(n, (e) => { e.preventDefault(); el.classList.add("over"); }));
      ["dragleave", "drop"].forEach(n => el.addEventListener(n, (e) => { e.preventDefault(); el.classList.remove("over"); }));
      el.addEventListener("drop", (e) => { if (e.dataTransfer.files[0]) upload(e.dataTransfer.files[0], el); });
    }
  });
  $("file-sheet").addEventListener("change", (e) => { if (e.target.files[0]) upload(e.target.files[0], $("sheet-empty")); e.target.value = ""; });
  $("file-emails").addEventListener("change", (e) => { if (e.target.files[0]) upload(e.target.files[0], $("emails-empty")); e.target.value = ""; });

  $("btn-remove-sheet").addEventListener("click", async () => {
    const ok = await confirmBox("Remove the result sheet?",
      "All student records and reviews from this sheet are deleted. The email list stays.", "Remove");
    if (!ok) return;
    await fetch("/api/clear-db", { method: "POST" });
    log("REMOVED", "Result sheet and its records removed.", "warning");
    await refresh();
  });
  $("btn-remove-emails").addEventListener("click", async () => {
    await fetch("/api/clear-directory", { method: "POST" });
    log("REMOVED", "Email list unlinked. Emails already attached to students stay.", "info");
    await refresh();
  });

  $("btn-start-review").addEventListener("click", () => {
    const first = State.students.find(s => !isVerified(s));
    if (first) openStudent(first.roll_no, true);
  });
  $("btn-send-all").addEventListener("click", () => sendTo(State.students.filter(isReady), "all"));
  $("btn-toggle-test").addEventListener("click", () => $("test-box").classList.toggle("hidden"));
  $("btn-send-test").addEventListener("click", sendTest);

  document.querySelectorAll(".tab").forEach(t => t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
    t.classList.add("active");
    State.tab = t.dataset.tab;
    renderTable();
  }));
  $("search").addEventListener("input", (e) => { State.query = e.target.value.trim().toLowerCase(); renderTable(); });
  $("students-body").addEventListener("change", (e) => {
    if (!e.target.matches("input.row-check")) return;
    e.target.checked ? State.selected.add(e.target.value) : State.selected.delete(e.target.value);
    renderSelection();
  });
  $("sel-all").addEventListener("change", (e) => {
    visibleRows().filter(isReady).forEach(s => e.target.checked ? State.selected.add(s.roll_no) : State.selected.delete(s.roll_no));
    renderTable();
  });
  $("btn-sel-clear").addEventListener("click", () => { State.selected.clear(); renderTable(); });
  $("btn-send-selected").addEventListener("click", () =>
    sendTo(State.students.filter(s => State.selected.has(s.roll_no) && isReady(s)), "selected"));
  $("students-body").addEventListener("click", (e) => {
    if (e.target.closest("td.check")) return;            // ticking a box does not open the student
    const tr = e.target.closest("tr[data-roll]");
    if (tr) openStudent(tr.dataset.roll, false);
  });

  // Dialog
  $("btn-modal-close").addEventListener("click", closeStudent);
  $("student-modal").addEventListener("click", (e) => { if (e.target.id === "student-modal") closeStudent(); });
  $("m-form").addEventListener("submit", (e) => { e.preventDefault(); saveStudent(false); });
  $("btn-save-next").addEventListener("click", () => saveStudent(true));
  $("btn-view-html").addEventListener("click", () => previewMode("html"));
  $("btn-view-text").addEventListener("click", () => previewMode("text"));
  $("btn-dev-desktop").addEventListener("click", () => previewDevice("desktop"));
  $("btn-dev-phone").addEventListener("click", () => previewDevice("phone"));
  $("tab-review").addEventListener("click", () => showPane("review"));
  $("tab-email").addEventListener("click", () => showPane("email"));
  $("btn-to-email").addEventListener("click", () => showPane("email"));
  $("p-html").addEventListener("load", fitPreview);
  window.addEventListener("resize", fitPreview);
  document.addEventListener("keydown", (e) => {
    if ($("student-modal").classList.contains("hidden")) return;
    if (e.key === "Escape") closeStudent();
    if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); saveStudent(true); }
  });
}

// -----------------------------------------------------------------------------
// Sign in / out
// -----------------------------------------------------------------------------
async function signIn() {
  notifyAuth("Opening Google sign-in…", "info");
  try {
    const result = await signInWithPopup(auth, google);
    const cred = GoogleAuthProvider.credentialFromResult(result);
    if (cred?.accessToken) sessionStorage.setItem("google_access_token", cred.accessToken);
    notifyAuth("", "clear");
  } catch (err) {
    const msg = {
      "auth/popup-closed-by-user": "Sign-in was cancelled.",
      "auth/popup-blocked": "The browser blocked the sign-in popup. Allow popups for localhost:8000.",
      "auth/unauthorized-domain": "This address is not allowed in the Firebase project. Open the portal at http://localhost:8000.",
    }[err.code] || `Sign-in failed: ${err.message}`;
    notifyAuth(msg, err.code === "auth/popup-closed-by-user" ? "warning" : "error");
  }
}

async function signOutUser() {
  // Signing out keeps every record and review; it only ends this browser session.
  sessionStorage.removeItem("google_access_token");
  await signOut(auth).catch(() => {});
  notifyAuth("Signed out.", "info");
}

async function gmailAccess() {
  // A Gmail send token, asking Google again only when there is none.
  let token = gmailToken();
  if (token) return token;
  try {
    const result = await signInWithPopup(auth, google);
    token = GoogleAuthProvider.credentialFromResult(result)?.accessToken || "";
    if (token) sessionStorage.setItem("google_access_token", token);
  } catch (err) {
    log("GMAIL", `Gmail permission not given: ${esc(err.message)}`, "atkt");
  }
  return token;
}

async function refreshGmailAccess() {
  sessionStorage.removeItem("google_access_token");
  return gmailAccess();
}

const tokenExpired = (res) => {
  const e = res?.delivery?.error || "";
  return res?.delivery && !res.delivery.success && /401|authentication credentials|OAuth|invalid_grant|UNAUTHENTICATED/i.test(e);
};

function notifyAuth(msg, type) {
  const el = $("auth-status");
  if (type === "clear" || !msg) { el.classList.add("hidden"); return; }
  el.className = `notice ${type}`;
  el.textContent = msg;
}

function showUser(u) {
  $("user-pill").classList.toggle("hidden", !u);
  if (!u) return;
  $("user-name").textContent = u.name;
  $("user-email").textContent = u.email;
  $("user-photo").classList.toggle("hidden", !u.photo);
  if (u.photo) $("user-photo").src = u.photo;
}

async function showView(view) {
  $("view-auth").classList.toggle("hidden", view !== "auth");
  $("landing-nav").classList.toggle("hidden", view !== "auth");
  $("view-portal").classList.toggle("hidden", view !== "portal");
  if (view === "portal") await refresh();
}

// -----------------------------------------------------------------------------
// Data
// -----------------------------------------------------------------------------
async function refresh() {
  try {
    const t = Date.now();
    const [stats, list] = await Promise.all([
      fetch(`/api/stats?_t=${t}`, { cache: "no-store" }).then(r => r.json()),
      fetch(`/api/students?_t=${t}`, { cache: "no-store" }).then(r => r.json()),
    ]);
    State.stats = stats || {};
    State.students = list.students || [];
  } catch (err) {
    log("ERROR", `Could not load records: ${esc(err.message)}`, "atkt");
  }
  renderAll();
  renderMapping().catch(() => {});
}

function counts() {
  const s = State.students;
  return {
    total: s.length,
    ready: s.filter(isReady).length,
    review: s.filter(x => !isVerified(x)).length,
    noemail: s.filter(x => isVerified(x) && !x.email).length,
    failed: s.filter(x => !isPass(x)).length,
  };
}

function renderAll() {
  const c = counts();
  const meta = State.stats.metadata || {};
  const docs = State.stats.documents || {};
  const sheet = docs.marksheet && docs.marksheet.active && c.total ? docs.marksheet : null;
  const list = docs.directory && docs.directory.active && docs.directory.filename ? docs.directory : null;

  // Heading
  $("sheet-kicker").textContent = sheet
    ? [meta.semester_name, /\d/.test(meta.batch || "") && `Batch ${meta.batch}`, meta.university].filter(Boolean).join(" · ")
    : "No result sheet yet";
  $("sheet-title").textContent = sheet ? (meta.program || "Result dispatch") : "Result dispatch";

  // Readiness meter
  const pct = (n) => c.total ? `${(n / c.total) * 100}%` : "0%";
  $("meter-ready").style.width = pct(c.ready);
  $("meter-review").style.width = pct(c.review);
  $("meter-noemail").style.width = pct(c.noemail);
  $("n-ready").textContent = c.ready;
  $("n-review").textContent = c.review;
  $("n-noemail").textContent = c.noemail;
  let headline = "Upload a result sheet to begin";
  let detail = "";
  if (c.total) {
    headline = c.ready === c.total ? `All ${c.total} results are ready to send`
      : `${c.ready} of ${c.total} results are ready to send`;
    const todo = [];
    if (c.review) todo.push(`${c.review} to review`);
    if (c.noemail) todo.push(`${c.noemail} without an email${list ? "" : " (add the email list)"}`);
    detail = todo.join(" · ");
  }
  $("ready-headline").textContent = headline;
  $("ready-detail").textContent = detail;

  // Step 1: sheet
  $("sheet-empty").classList.toggle("hidden", !!sheet);
  $("sheet-file").classList.toggle("hidden", !sheet);
  $("step-sheet").classList.toggle("done", !!sheet);
  if (sheet) {
    $("sheet-name").textContent = sheet.filename;
    $("sheet-name").title = sheet.filename;
    $("sheet-info").textContent = `${c.total} students · ${sheet.size_mb || ""}`;
  }

  // Step 2: emails
  $("emails-empty").classList.toggle("hidden", !!list);
  $("emails-file").classList.toggle("hidden", !list);
  $("step-emails").classList.toggle("done", !!list);
  if (list) {
    $("emails-name").textContent = list.filename;
    $("emails-name").title = list.filename;
    const withEmail = State.students.filter(s => s.email).length;
    $("emails-info").textContent = c.total ? `${withEmail} of ${c.total} students have an email` : "Saved. It links when a sheet is uploaded.";
  }

  // Step 3: review
  $("review-count").textContent = c.review;
  $("review-caption").textContent = c.review === 1 ? "row needs a look" : "rows need a look";
  $("btn-start-review").disabled = !c.review;
  $("btn-start-review").textContent = c.review ? `Start review (${c.review})` : (c.total ? "Nothing to review ✓" : "Start review");
  $("step-review").classList.toggle("attention", c.review > 0);
  $("step-review").classList.toggle("done", c.total > 0 && c.review === 0);

  // Step 4: send
  $("send-count").textContent = c.ready;
  $("btn-send-all").disabled = !c.ready || State.busy;
  $("btn-send-all").textContent = c.ready ? `Send ${c.ready} result${c.ready === 1 ? "" : "s"}` : "Send results";

  // Summary
  const st = State.stats;
  $("st-total").textContent = st.total_students || 0;
  $("st-passed").textContent = st.passed || 0;
  $("st-failed").textContent = st.failed_or_atkt || 0;
  $("st-rate").textContent = st.pass_percentage || "0%";
  renderBacklogs(st.subject_backlogs || {});

  // Tabs
  const tabCount = { ALL: c.total, REVIEW: c.review, READY: c.ready, NOEMAIL: c.noemail, FAIL: c.failed };
  document.querySelectorAll(".tab").forEach(t => { t.querySelector("b").textContent = tabCount[t.dataset.tab] ?? 0; });
  renderTable();
}

function renderBacklogs(backlogs) {
  const el = $("backlog-bars");
  const rows = Object.entries(backlogs).filter(([, n]) => n > 0).sort((a, b) => b[1] - a[1]);
  if (!rows.length) { el.innerHTML = `<span class="muted small">${State.students.length ? "No backlogs." : "No data yet."}</span>`; return; }
  const max = rows[0][1];
  el.innerHTML = rows.map(([name, n]) => `
    <div class="bar-row" title="${esc(name)}">
      <span class="name">${esc(name)}</span><span class="count">${n}</span>
      <span class="track"><span class="fill" style="width:${(n / max) * 100}%"></span></span>
    </div>`).join("");
}

function visibleRows() {
  const q = State.query;
  return State.students.filter(s => {
    if (q && !(`${s.name} ${s.roll_no} ${s.email || ""}`.toLowerCase().includes(q))) return false;
    switch (State.tab) {
      case "REVIEW": return !isVerified(s);
      case "READY": return isReady(s);
      case "NOEMAIL": return isVerified(s) && !s.email;
      case "FAIL": return !isPass(s);
      default: return true;
    }
  });
}

function renderTable() {
  const body = $("students-body");
  // a ticked student who is no longer ready (or no longer exists) is dropped from the selection
  const ready = new Set(State.students.filter(isReady).map(s => s.roll_no));
  State.selected.forEach(r => { if (!ready.has(r)) State.selected.delete(r); });
  const rows = visibleRows();
  renderSelection(rows);
  if (!State.students.length) {
    body.innerHTML = `<tr class="empty-row"><td colspan="8"><strong>No students yet.</strong><br>Upload a result sheet in step 1.</td></tr>`;
    return;
  }
  if (!rows.length) {
    body.innerHTML = `<tr class="empty-row"><td colspan="8">${State.tab === "REVIEW" ? "Nothing left to review ✓" : "No matching students."}</td></tr>`;
    return;
  }
  body.innerHTML = rows.map(s => {
    const status = !isVerified(s)
      ? `<span class="pill pill-amber" title="${esc((s.review_issues || []).join("\n"))}">Needs review</span>`
      : s.email ? `<span class="pill pill-green">Ready</span>` : `<span class="pill pill-grey">No email</span>`;
    const backlogs = isPass(s) ? `<span class="muted">0</span>` : `<span class="c-rose">${s.total_fail || "–"}</span>`;
    return `
      <tr data-roll="${esc(s.roll_no)}" class="${State.selected.has(s.roll_no) ? "selected" : ""}">
        <td class="check"><input class="row-check" type="checkbox" value="${esc(s.roll_no)}" aria-label="Select ${esc(s.name)}"
          ${State.selected.has(s.roll_no) ? "checked" : ""} ${isReady(s) ? "" : `disabled title="${isVerified(s) ? "No email linked" : "Needs review first"}"`}></td>
        <td class="mono">${esc(s.roll_no)}</td>
        <td class="name-cell">${esc(s.name)}</td>
        <td class="mono">${s.email ? esc(s.email) : `<span class="no-email">no email</span>`}</td>
        <td class="num">${s.sgpa != null ? Number(s.sgpa).toFixed(2) : `<span class="muted">–</span>`}</td>
        <td class="num">${backlogs}</td>
        <td>${status}</td>
        <td class="num"><span class="row-action ${isVerified(s) ? "" : "amber"}">${isVerified(s) ? "Open" : "Review"} →</span></td>
      </tr>`;
  }).join("");
}

function renderSelection(rows = visibleRows()) {
  const n = State.selected.size;
  $("selection-bar").classList.toggle("hidden", n === 0);
  $("sel-count").textContent = n;
  $("btn-send-selected").textContent = `Send to selected (${n})`;
  $("btn-send-selected").disabled = !n || State.busy;
  document.querySelectorAll("#students-body tr[data-roll]").forEach(tr =>
    tr.classList.toggle("selected", State.selected.has(tr.dataset.roll)));
  // header box: ticked when every ready row in view is ticked, half-ticked when some are
  const readyHere = rows.filter(isReady);
  const ticked = readyHere.filter(s => State.selected.has(s.roll_no)).length;
  $("sel-all").disabled = !readyHere.length;
  $("sel-all").checked = readyHere.length > 0 && ticked === readyHere.length;
  $("sel-all").indeterminate = ticked > 0 && ticked < readyHere.length;
}

// -----------------------------------------------------------------------------
// Activity log
// -----------------------------------------------------------------------------
function log(tag, msg, type = "info") {
  const el = $("log");
  const line = document.createElement("div");
  line.className = type;
  line.innerHTML = `<span class="t">${new Date().toTimeString().slice(0, 8)}</span><span class="tag">${esc(tag)}</span>${msg}`;
  el.appendChild(line);
  el.scrollTop = el.scrollHeight;
}

function activity(status, pct = null, error = false) {
  $("activity").open = true;
  $("activity-status").textContent = status;
  const bar = $("activity-bar");
  if (pct !== null) bar.style.width = `${pct}%`;
  bar.classList.toggle("error", error);
}

// -----------------------------------------------------------------------------
// Upload (sheet or email list; the server decides which it is)
// -----------------------------------------------------------------------------
async function upload(file, zone) {
  if (State.busy) return;
  State.busy = true;
  zone?.classList.add("busy");
  activity(`Reading ${file.name}…`, 5);
  log("UPLOAD", `${esc(file.name)} (${(file.size / 1048576).toFixed(2)} MB)`);
  let finished = false;
  try {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch("/api/upload", { method: "POST", body: form });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `Upload failed (${res.status})`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "", seen = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop();
      for (const block of blocks) {
        if (!block.trim()) continue;
        let p;
        try { p = JSON.parse(block.replace(/^data:\s*/, "")); } catch { continue; }
        if (p.log) {
          log(p.log.tag, esc(p.log.msg), p.log.type || "info");
          seen++;
          activity(p.log.msg.slice(0, 90), Math.min(92, 5 + seen * 7));
        }
        if (p.done) {
          finished = true;
          const ok = p.status === "success";
          (p.warnings || []).forEach(w => log("WARNING", esc(w), "warning"));
          activity(ok ? (p.type === "EMAIL_DIRECTORY"
              ? `Email list linked: ${p.matched_count || 0} students have an email`
              : `Sheet read: ${p.analytics?.verified ?? "?"} verified, ${p.analytics?.needs_review ?? "?"} to review`)
            : "Could not read this PDF", 100, !ok);
        }
      }
    }
    if (!finished) activity("The upload stopped before finishing", 100, true);
  } catch (err) {
    log("ERROR", esc(err.message), "atkt");
    activity(err.message, 100, true);
  } finally {
    State.busy = false;
    zone?.classList.remove("busy");
    await refresh();
  }
}

// -----------------------------------------------------------------------------
// Sending
// -----------------------------------------------------------------------------
async function sendTo(queue, scope) {
  // scope "all": every ready student; "selected": the ready students the admin ticked
  if (!queue.length || State.busy) return;
  const n = queue.length;
  const plural = n === 1 ? "" : "s";
  const notReady = State.students.length - counts().ready;
  const text = scope === "selected"
    ? `${n} selected student${plural} will each get only their own result, from ${State.user?.email || "your Gmail"}.`
    : `Each student gets only their own result, from ${State.user?.email || "your Gmail"}.` +
      (notReady ? ` ${notReady} student${notReady === 1 ? " is" : "s are"} not sent yet (needs review or no email).` : "");
  const ok = await confirmBox(scope === "selected" ? `Send to ${n} selected student${plural}?` : `Send ${n} result${plural}?`,
    text, `Send ${n}`);
  if (!ok) return;

  State.busy = true;
  $("btn-send-all").disabled = $("btn-send-selected").disabled = true;
  let token = await gmailAccess();
  if (!token) { activity("Gmail permission is needed to send", 0, true); State.busy = false; renderAll(); return; }

  let sent = 0, failed = 0, skipped = 0;
  log("SEND", `Sending ${queue.length} result(s)…`);
  for (let i = 0; i < queue.length; i++) {
    const s = queue[i];
    activity(`Sending ${i + 1} of ${queue.length}: ${s.name}`, Math.round(((i + 1) / queue.length) * 100));
    const send = () => fetch("/api/dispatch-student", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ roll_no: s.roll_no, accessToken: token, sender_name: State.user?.name || "", sender_email: State.user?.email || "" }),
    }).then(r => r.json());
    try {
      let r = await send();
      if (tokenExpired(r)) {
        log("GMAIL", "Gmail permission expired. Asking Google again…", "warning");
        token = await refreshGmailAccess();
        if (token) r = await send();
      }
      if (r.status === "skipped") { skipped++; log("SKIPPED", `${esc(s.name)}: ${esc((r.reasons || []).join("; "))}`, "warning"); }
      else if (r.delivery?.success) { sent++; log("SENT", `${esc(s.name)} → ${esc(s.email)}`, "pass"); }
      else { failed++; log("FAILED", `${esc(s.name)}: ${esc(r.delivery?.error || r.detail || "unknown error")}`, "atkt"); }
    } catch (err) {
      failed++;
      log("FAILED", `${esc(s.name)}: ${esc(err.message)}`, "atkt");
    }
  }
  activity(`${sent} sent · ${failed} failed · ${skipped} skipped`, 100, failed > 0);
  log("DONE", `${sent} sent, ${failed} failed, ${skipped} skipped.`, failed ? "warning" : "pass");
  if (scope === "selected") State.selected.clear();
  State.busy = false;
  await refresh();
}

async function sendTest() {
  const who = $("test-student").value.trim();
  const to = $("test-email").value.trim();
  if (!who) { activity("Type a student's name or roll number for the test", null, true); $("test-student").focus(); return; }
  let token = await gmailAccess();
  const send = () => fetch("/api/dispatch-targeted", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ target_name: who.toUpperCase(), override_email: to, accessToken: token || "",
                           sender_name: State.user?.name || "", sender_email: State.user?.email || "" }),
  }).then(r => r.json());
  activity(`Sending a test for "${who}"…`, 40);
  try {
    let r = await send();
    if (tokenExpired(r)) { token = await refreshGmailAccess(); if (token) r = await send(); }
    if (r.status === "success" && r.delivery?.success) {
      log("TEST", `Test result of ${esc(r.student?.name)} sent to ${esc(r.recipient)}`, "pass");
      activity(`Test sent to ${r.recipient}`, 100);
    } else if (r.status === "ambiguous") {
      log("TEST", `${esc(r.message)} ${(r.candidates || []).map(x => `${esc(x.name)} (${esc(x.roll_no)})`).join(", ")}`, "warning");
      activity("More than one student matches. Use the roll number.", 100, true);
    } else {
      const why = r.delivery?.error || r.message || r.detail || "Not sent.";
      log("TEST", esc(why), "atkt");
      if (/Gmail API has not been used|disabled/i.test(why)) {
        log("ACTION", `Turn on the Gmail API for this Google project: <a href="https://console.developers.google.com/apis/api/gmail.googleapis.com/overview?project=172306588841" target="_blank" rel="noopener" style="color:#a5b4fc">open Google Cloud</a>`, "warning");
      }
      activity("Test not sent", 100, true);
    }
  } catch (err) {
    log("TEST", esc(err.message), "atkt");
    activity("Test not sent", 100, true);
  }
}

// -----------------------------------------------------------------------------
// Student dialog: scan, review form, email preview
// -----------------------------------------------------------------------------
let scanUrl = null;

async function openStudent(roll, reviewMode) {
  State.reviewMode = reviewMode;
  const res = await fetch(`/api/student/${encodeURIComponent(roll)}`);
  if (!res.ok) {
    const b = await res.json().catch(() => ({}));
    activity(b.detail || "Could not open this student", null, true);
    return;
  }
  const s = await res.json();
  State.current = s;
  const verified = isVerified(s);

  $("m-name").textContent = s.name || "—";
  $("m-sub").textContent = [s.roll_no, s.sr ? `Sr. ${s.sr}` : null, s.email || "no email"].filter(Boolean).join(" · ");
  const queue = State.students.filter(x => !isVerified(x));
  const pos = queue.findIndex(x => x.roll_no === s.roll_no);
  $("m-position").textContent = !verified && pos >= 0 ? `${pos + 1} of ${queue.length} to review` : "";
  $("m-page").textContent = s.page ? `· page ${s.page}` : "";

  // Status banner
  const issues = (s.review_issues || []).filter(i => !i.startsWith("Suggested ID"));
  const blockers = s.dispatch_blockers || [];
  const banner = $("m-status");
  if (!verified) {
    banner.className = "banner review";
    banner.innerHTML = `<strong>Check this row against the scan</strong><ul>${issues.map(i => `<li>${esc(i)}</li>`).join("")}</ul>`;
  } else if (blockers.length) {
    banner.className = "banner block";
    banner.innerHTML = `<strong>Verified${s.reviewed_by ? ` by ${esc(s.reviewed_by)}` : ""}, but not sendable yet</strong><ul>${blockers.map(i => `<li>${esc(i)}</li>`).join("")}</ul>`;
  } else {
    banner.className = "banner ok";
    banner.innerHTML = `<strong>Verified${s.reviewed_by ? ` by ${esc(s.reviewed_by)}` : ": every check on the sheet passed"}</strong>Ready to send.`;
  }

  fillForm(s);
  fillPreview(s);
  loadScan(s);
  $("btn-save-next").classList.toggle("hidden", !(reviewMode || !verified));
  $("btn-save").textContent = verified ? "Save changes" : "Save & verify";
  $("f-msg").innerHTML = reviewMode || !verified ? `<span class="kbd-hint"><kbd>⌘/Ctrl</kbd> + <kbd>Enter</kbd> saves and opens the next</span>` : "";
  $("f-msg").className = "small";
  $("student-modal").classList.remove("hidden");
  showPane(verified && !reviewMode ? "email" : "review");
  document.querySelector("#student-modal .modal-body").scrollTop = 0;
  document.body.style.overflow = "hidden";
}

function closeStudent() {
  $("student-modal").classList.add("hidden");
  document.body.style.overflow = "";
  State.current = null;
  if (scanUrl) { URL.revokeObjectURL(scanUrl); scanUrl = null; }
}

async function loadScan(s) {
  const frame = $("m-scan");
  if (scanUrl) { URL.revokeObjectURL(scanUrl); scanUrl = null; }
  frame.innerHTML = `<span class="muted small">Loading scan…</span>`;
  const res = await fetch(`/api/student/${encodeURIComponent(s.roll_no)}/scan`);
  if (State.current?.roll_no !== s.roll_no) return;
  if (!res.ok) {
    const b = await res.json().catch(() => ({}));
    frame.innerHTML = `<span class="muted small">${esc(b.detail || "No scan available for this row.")}</span>`;
    return;
  }
  scanUrl = URL.createObjectURL(await res.blob());
  frame.classList.remove("zoom");
  frame.innerHTML = `<img src="${scanUrl}" alt="Scanned row of ${esc(s.name)} with the column titles above it">`;
  frame.querySelector("img").onclick = () => frame.classList.toggle("zoom");
}

function fillForm(s) {
  const suggested = (s.review_issues || []).join("\n").match(/Suggested ID: (\S+)/);
  $("f-name").value = s.name || "";
  $("f-roll").value = suggested && !isVerified(s) ? suggested[1] : s.roll_no;
  $("f-roll").classList.toggle("suggested", !!(suggested && !isVerified(s)));
  $("f-roll-hint").classList.toggle("hidden", !(suggested && !isVerified(s)));
  $("f-roll-hint").innerHTML = suggested ? `Suggested from the roll numbers around it. The sheet read <b>${esc(s.roll_no)}</b>. Check the scan.` : "";
  $("f-email").value = s.email || "";

  const options = s.valid_grades?.length ? s.valid_grades : ["O", "A+", "A", "B+", "B", "C+", "C", "P", "F", "AB"];
  const doubtful = (sub) => (s.review_issues || []).some(i => i.startsWith(`${sub}:`));
  $("f-grades").innerHTML = Object.entries(s.grades || {}).map(([sub, g]) => `
    <label class="grade" title="${esc(sub)}">
      <span>${esc(sub)}</span>
      <select data-subject="${esc(sub)}" data-orig="${esc(g)}" class="${g === "?" || doubtful(sub) ? "doubt" : ""}">
        ${g === "?" || !options.includes(g) ? `<option value="${esc(g)}" selected>${g === "?" ? "?" : esc(g)}</option>` : ""}
        ${options.map(v => `<option value="${esc(v)}" ${v === g ? "selected" : ""}>${esc(v)}</option>`).join("")}
      </select>
    </label>`).join("");
  $("f-grades").querySelectorAll("select").forEach(sel => sel.addEventListener("change", () => {
    sel.classList.toggle("changed", sel.value !== sel.dataset.orig);
  }));
  ["f-name", "f-roll", "f-email"].forEach(id => {
    const el = $(id);
    el.dataset.orig = el.value;
    el.classList.remove("changed");
    el.oninput = () => el.classList.toggle("changed", el.value !== el.dataset.orig);
  });
}

function fillPreview(s) {
  const meta = State.stats.metadata || {};
  $("p-from").textContent = State.user?.email || "Your Gmail";
  $("p-to").textContent = s.email ? `${s.name} <${s.email}>` : "No email linked";
  $("p-subject").textContent = `Result Declaration: ${[meta.program, meta.semester_name].filter(Boolean).join(" ")} — ${s.roll_no}`;
  $("p-html").srcdoc = s.html_email || "";
  $("p-text").textContent = s.plain_email || "";
  previewMode("html");
  $("btn-open-tab").onclick = () => {
    const url = URL.createObjectURL(new Blob([s.html_email || ""], { type: "text/html" }));
    window.open(url, "_blank", "noopener");
  };
}

function showPane(pane) {
  $("pane-review").classList.toggle("hidden", pane !== "review");
  $("pane-email").classList.toggle("hidden", pane !== "email");
  $("tab-review").classList.toggle("active", pane === "review");
  $("tab-email").classList.toggle("active", pane === "email");
  if (pane === "email") fitPreview();
}

function previewMode(mode) {
  $("p-device").classList.toggle("hidden", mode !== "html");
  $("p-text").classList.toggle("hidden", mode !== "text");
  $("btn-view-html").classList.toggle("active", mode === "html");
  $("btn-view-text").classList.toggle("active", mode === "text");
  if (mode === "html") fitPreview();
}

function previewDevice(device) {
  $("p-device").classList.toggle("phone", device === "phone");
  $("btn-dev-desktop").classList.toggle("active", device === "desktop");
  $("btn-dev-phone").classList.toggle("active", device === "phone");
  fitPreview();
  setTimeout(fitPreview, 300);     // after the width transition
}

function fitPreview() {
  // Show the whole email without an inner scrollbar: the frame grows to its content.
  const frame = $("p-html");
  const doc = frame.contentDocument;
  if (!doc || !doc.body || $("pane-email").classList.contains("hidden")) return;
  frame.style.height = "200px";
  frame.style.height = `${Math.max(200, doc.documentElement.scrollHeight)}px`;
}

async function saveStudent(goNext) {
  const s = State.current;
  if (!s) return;
  const msg = $("f-msg");
  const say = (text, ok) => { msg.textContent = text; msg.className = `small ${ok ? "msg-ok" : "msg-err"}`; };
  const name = $("f-name").value.trim();
  if (!name) return say("Name cannot be empty.", false);
  const grades = {};
  $("f-grades").querySelectorAll("select").forEach(sel => { grades[sel.dataset.subject] = sel.value; });
  if (Object.values(grades).includes("?")) return say("Pick every grade marked ? first.", false);
  const failSet = s.fail_values || ["F", "AB"];
  const fails = Object.values(grades).filter(v => failSet.includes(v)).length;

  $("btn-save").disabled = $("btn-save-next").disabled = true;
  const res = await fetch(`/api/student/${encodeURIComponent(s.roll_no)}`, {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ grades, total_fail: fails, overall_result: fails ? "UNSUCCESSFUL" : "PASS", name,
                           email: $("f-email").value.trim(), roll_no: $("f-roll").value.trim() }),
  });
  const body = await res.json().catch(() => ({}));
  $("btn-save").disabled = $("btn-save-next").disabled = false;
  if (!res.ok) return say(body.detail || "Could not save.", false);

  await refresh();
  if (goNext) {
    const next = State.students.find(x => !isVerified(x));
    if (next) return openStudent(next.roll_no, true);
  }
  closeStudent();
  activity(`Saved ${name}${goNext ? ". Nothing left to review." : "."}`, 100);
}

// -----------------------------------------------------------------------------
// How the sheet was read (column roles and discovered rules)
// -----------------------------------------------------------------------------
async function renderMapping() {
  const card = $("mapping-card");
  const res = await fetch("/api/mapping");
  if (!res.ok) return;
  const data = await res.json();
  card.classList.toggle("hidden", !data.columns?.length);
  if (!data.columns?.length) return;
  $("mapping-notes").innerHTML = (data.rule_notes || []).map(n => `<li>${esc(n)}</li>`).join("")
    || "<li>No checking rule was found on this sheet. Spot-check rows before sending.</li>";
  $("mapping-columns").innerHTML = data.columns.map(c => `
    <label class="mapcol">
      <b title="${esc(c.title)}">${esc(c.title)}</b>
      <span>e.g. ${esc((c.sample || []).filter(Boolean).slice(0, 3).join(", ") || "—")}${c.credit ? ` · credit ${esc(c.credit)}` : ""}</span>
      <select data-col="${esc(c.id)}">${data.roles.map(r => `<option value="${r}" ${r === c.role ? "selected" : ""}>${r}</option>`).join("")}</select>
    </label>`).join("");
  $("btn-mapping-apply").onclick = async () => {
    const ok = await confirmBox("Rebuild the records?", "Rules and checks run again with these column roles. Reviews you saved are reset.", "Rebuild");
    if (!ok) return;
    const roles = {};
    card.querySelectorAll("select[data-col]").forEach(sel => { roles[sel.dataset.col] = sel.value; });
    const m = $("mapping-msg");
    m.textContent = "Rebuilding…";
    const r = await fetch("/api/mapping", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ roles }) });
    const b = await r.json().catch(() => ({}));
    m.textContent = r.ok ? `Done: ${b.verified} verified, ${b.needs_review} to review.` : (b.detail || "Could not apply.");
    m.className = `small ${r.ok ? "msg-ok" : "msg-err"}`;
    if (r.ok) await refresh();
  };
}

// -----------------------------------------------------------------------------
// Confirm dialog
// -----------------------------------------------------------------------------
function confirmBox(title, text, okLabel = "OK") {
  return new Promise(resolve => {
    $("c-title").textContent = title;
    $("c-text").textContent = text;
    $("c-ok").textContent = okLabel;
    $("confirm-modal").classList.remove("hidden");
    const done = (v) => {
      $("confirm-modal").classList.add("hidden");
      $("c-ok").onclick = $("c-cancel").onclick = null;
      resolve(v);
    };
    $("c-ok").onclick = () => done(true);
    $("c-cancel").onclick = () => done(false);
    $("c-ok").focus();
  });
}
