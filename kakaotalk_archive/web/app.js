"use strict";
// 서버가 보낸 값은 textContent로만 넣는다(로그 등에 어떤 글자가 있어도 화면 코드로 실행되지 않게).
const token = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);
const tabButtons = {};
let meta = null; // /api/features: 기능 목록과 멈춤 키
let job = null; // 최근 작업
let dismissed = null; // 사용자가 닫은 작업(시작 시각)
let failures = 0;
let jobUI = null;

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && typeof v === "boolean") el[k] = v;
    else if (v !== null && v !== undefined) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid);
  return el;
}
const tag = (t) => h("span", { class: `tag${t.warn ? " tag--warn" : ""}`, text: t.text });
const callout = (items, ...extra) => h("div", { class: "callout callout--warn" }, h("ul", {}, items.map((n) => h("li", { text: n }))), ...extra);
const choice = (input, label) => h("span", { class: "choice" }, input, h("label", { for: input.id, text: label }));

async function api(path, body) {
  let r;
  try {
    r = await fetch(path, { method: body === undefined ? "GET" : "POST", headers: { "X-Token": token, "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw Object.assign(new Error("대시보드와 연결할 수 없습니다"), { offline: true });
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "요청에 실패했습니다");
  return data;
}

const pad = (n) => String(n).padStart(2, "0");
function when(iso) {
  if (!iso) return ["없음", ""];
  const d = new Date(iso), days = Math.floor((Date.now() - d) / 86400000);
  return [`${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`, `${pad(d.getHours())}:${pad(d.getMinutes())} (${days <= 0 ? "오늘" : `${days}일 전`})`];
}
const duration = (sec) => (sec >= 60 ? `${Math.floor(sec / 60)}분 ${sec % 60}초` : `${sec}초`);

// ---- 현황 ----
function renderStatus(s) {
  const tiles = [
    ["백업된 방", `${s.rooms.toLocaleString()}개`, ""],
    ["마지막 확인", ...when(s.coveredThrough)],
    ["실패한 방", s.failed ? `${s.failed}개` : "없음", s.failed ? "내보내기 탭에서 다시 시도" : "", s.failed > 0],
    ["첨부 목록 수집", ...when(s.snapshotAt)],
    ["마지막 검증", ...when(s.verifiedAt)],
  ];
  if (s.pendingExports) tiles.push(["저장 대기", `${s.pendingExports}개`, "‘받아 둔 내보내기 저장’ 실행", true]);
  $("status").replaceChildren(
    h("div", { class: "stats" }, tiles.map(([label, value, sub, alert]) => h("div", { class: `stat${alert ? " stat--alert" : ""}` },
      h("span", { class: "stat-label", text: label }), h("span", { class: "stat-value", text: value }), h("span", { class: "stat-sub", text: sub })))),
    ...(s.rooms === 0 ? [h("div", { class: "callout", text: "아직 백업이 없습니다. ‘대화 내보내기’에서 최대 행 수를 3~5로 시험해 보세요." })] : []),
  );
}

// ---- 기능 목록 ----
function field(feature, o, planned) {
  const id = `${feature.id}-${o.key}`;
  const radios = o.kind === "choice" && o.choices.length <= 4;
  let control;
  if (o.kind === "flag") control = choice(h("input", { type: "checkbox", id, checked: o.default === true, disabled: planned }), o.label);
  else if (radios) {
    control = h("div", { class: "choices", id, role: "radiogroup" }, o.choices.map((c, i) =>
      choice(h("input", { type: "radio", name: id, id: `${id}-${i}`, value: c.value, checked: c.value === o.default, disabled: planned }), c.label)));
  } else if (o.kind === "choice" || o.kind === "room") {
    const options = o.kind === "room" ? [{ value: "", label: "방을 고르세요" }] : o.choices;
    control = h("select", { id, disabled: planned }, options.map((c) => h("option", { value: c.value, text: c.label, selected: c.value === o.default })));
  } else if (o.kind === "date" || o.kind === "time") control = h("input", { type: o.kind, id, disabled: planned });
  else control = h("input", { type: "number", id, min: o.min, max: o.max, step: o.kind === "float" ? "any" : "1", inputmode: "decimal", value: o.default, disabled: planned });
  const label = o.kind === "flag" ? null : radios ? h("span", { class: "label", text: o.label }) : h("label", { for: id, text: o.label });
  return h("div", { class: "field" }, label, control, o.help ? h("span", { class: "help", text: o.help }) : null);
}

function readValues(feature) {
  const values = {};
  for (const o of feature.options) {
    const el = $(`${feature.id}-${o.key}`);
    if (o.kind === "flag") values[o.key] = el.checked;
    else if (o.kind === "choice" && o.choices.length <= 4) values[o.key] = el.querySelector("input:checked").value;
    else if (el.value !== "") values[o.key] = el.value;
  }
  return values;
}

function featureRow(f) {
  const planned = f.status !== "ready";
  const fields = (list) => h("div", { class: "fields" }, list.map((o) => field(f, o, planned)));
  const primary = planned ? f.options : f.options.filter((o) => o.primary);
  const more = planned ? [] : f.options.filter((o) => !o.primary);
  const error = h("span", { class: "error", role: "alert" });
  const confirm = f.notice.length && !planned ? h("input", { type: "checkbox", id: `${f.id}-confirm` }) : null;
  const run = h("button", { type: "button", class: "btn", "data-run": f.id, disabled: planned, text: planned ? "준비 중" : "실행", onclick: async () => {
    error.textContent = "";
    try {
      render(await api("/api/run", { feature: f.id, values: readValues(f), confirmed: confirm ? confirm.checked : true }));
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { error.textContent = e.message; }
  } });
  return h("article", { class: `feature${planned ? " feature--planned" : ""}` },
    h("div", { class: "feature-head" }, h("h3", { text: f.title }), planned ? h("span", { class: "tag", text: "준비 중" }) : null, f.tags.map(tag)),
    h("p", { class: "muted", text: planned && f.plannedNote ? `${f.summary} ${f.plannedNote}` : f.summary }),
    primary.length ? fields(primary) : null,
    more.length ? h("details", {}, h("summary", { text: "더 많은 설정" }), fields(more)) : null,
    confirm ? callout(f.notice, choice(confirm, "위 안내를 읽었고 진행합니다")) : null,
    h("div", { class: "feature-actions" }, run, error));
}

function selectTab(id) {
  for (const g of meta.groups) {
    const on = g.id === id;
    tabButtons[g.id].setAttribute("aria-selected", on);
    tabButtons[g.id].tabIndex = on ? 0 : -1;
    $(`panel-${g.id}`).hidden = !on;
  }
  const bar = $("tabs"), tab = tabButtons[id];
  bar.scrollLeft = tab.offsetLeft - (bar.clientWidth - tab.clientWidth) / 2; // 좁은 화면에서 탭 줄이 밀릴 때 선택한 탭이 보이게 한다
  history.replaceState(null, "", `#${id}`);
}

function renderFeatures() {
  const ids = meta.groups.map((g) => g.id);
  $("tabs").replaceChildren(...meta.groups.map((g, i) => (tabButtons[g.id] = h("button", {
    type: "button", class: "tab", role: "tab", id: `tab-${g.id}`, "aria-controls": `panel-${g.id}`, text: g.title, onclick: () => selectTab(g.id),
    onkeydown: (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      const next = ids[(i + step + ids.length) % ids.length];
      selectTab(next);
      tabButtons[next].focus();
    },
  }))));
  $("panels").replaceChildren(...meta.groups.map((g) => {
    const items = meta.features.filter((f) => f.group === g.id);
    const planned = items.filter((f) => f.status !== "ready");
    return h("div", { class: "card panel", role: "tabpanel", id: `panel-${g.id}`, "aria-labelledby": `tab-${g.id}`, hidden: true },
      items.filter((f) => f.status === "ready").map(featureRow),
      planned.length ? h("p", { class: "panel-sub", text: "준비 중인 기능" }) : null,
      planned.map(featureRow));
  }));
  selectTab(ids.includes(location.hash.slice(1)) ? location.hash.slice(1) : ids[0]);
}

// ---- 실행 중인 작업 ----
function buildJobPanel() {
  const ui = {
    title: h("h2"), elapsed: h("span", { class: "muted" }), warning: h("div", { class: "callout callout--warn" }),
    stats: h("p", { class: "job-stats" }), detail: h("p", { class: "muted" }), bar: h("progress"), guide: h("p"), result: h("p"),
    stop: h("button", { type: "button", class: "btn btn--danger", text: "멈추기", onclick: () => control({}) }),
    force: h("button", { type: "button", class: "btn btn--ghost", text: "강제 종료", onclick: () => confirmForce() }),
    close: h("button", { type: "button", class: "btn btn--ghost", text: "닫기", onclick: () => { dismissed = job.startedAt; render(); } }),
    log: h("pre", { class: "log" }), logSummary: h("summary"),
  };
  ui.logBox = h("details", {}, ui.logSummary, ui.log);
  ui.actions = h("div", { class: "feature-actions" }, ui.stop, ui.force, ui.close);
  $("job").replaceChildren(h("div", { class: "row" }, ui.title, ui.elapsed), ui.warning, ui.stats, ui.detail, ui.bar, ui.guide, ui.result, ui.actions, ui.logBox);
  return ui;
}

async function control(body) {
  try { render(await api("/api/stop", body)); } catch (e) { alert(e.message); }
}
function confirmForce() {
  if (confirm("강제로 종료하면 처리 중이던 방과 저장을 마치지 못할 수 있고, 카카오톡에 저장 창이 남을 수 있습니다. 종료할까요?")) control({ force: true });
}

function progressText(p) {
  switch (p.phase) {
    case "순회": return [`확인한 방 ${p.rows ?? 0}개 · 내보냄 ${p.exported ?? 0} · 안읽음 건너뜀 ${p.skippedUnread ?? 0} · 실패 ${p.failures ?? 0}`,
      p.autoStop ? `바뀌지 않은 방이 연속 ${p.unchanged}/${p.unchangedLimit}개 — ${p.unchangedLimit}개가 되면 자동 종료` : "목록 끝까지 처리합니다."];
    case "안읽은 방 읽기": return [`읽어서 내보냄 ${p.exported ?? 0} · 실패 ${p.failures ?? 0} · 반복 ${p.rounds ?? 0}회`, "안읽음 탭이 빌 때까지 반복합니다."];
    case "실패한 방 다시 시도": return [`${p.done ?? 0}/${p.total ?? 0}개 시도`, p.current ? `지금: ${p.current}` : ""];
    case "저장 처리": return ["방 폴더에 저장하는 중", "방이 많으면 몇 분 걸립니다."];
    default: return ["진행 중", "로그에서 상황을 볼 수 있습니다."];
  }
}

function resultText(job, p) {
  if (job.forced) return ["bad", "강제로 종료했습니다. 카카오톡에 저장 창이 남아 있으면 직접 닫으세요."];
  if (job.stopRequested || p.stopped) return ["ok", "멈췄습니다. 그때까지 내보낸 내용은 저장했습니다."];
  switch (job.exitCode) {
    case 0: return ["ok", "끝났습니다."];
    case 1: return ["bad", "끝났지만 확인할 항목이나 오류가 있습니다. 로그를 확인하세요."];
    case 3: return ["bad", "내보낸 방이 거의 없습니다. 카카오톡이 로그인되어 ‘채팅 > 전체’가 보이는지 확인하세요."];
    default: return ["bad", "중단되었습니다. 로그에서 이유를 확인하세요."];
  }
}

function renderJob() {
  const panel = $("job");
  if (!job || job.startedAt === dismissed) { panel.hidden = true; document.title = "KakaoTalk Archive"; return; }
  panel.hidden = false;
  jobUI = jobUI || buildJobPanel();
  const ui = jobUI, p = job.progress || {}, done = job.state === "done";
  const screen = (meta.features.find((f) => f.id === job.feature) || {}).screen;
  const [kind, text] = done ? resultText(job, p) : ["", ""];
  panel.className = `card job${kind ? ` job--${kind}` : ""}`;
  ui.title.textContent = `${done ? "끝남" : job.state === "stopping" ? "멈추는 중" : "실행 중"}: ${job.title}`;
  document.title = done ? "KakaoTalk Archive" : `(실행 중) ${job.title}`;
  ui.elapsed.textContent = `경과 ${duration(job.elapsed)}`;
  ui.warning.hidden = done || !screen;
  ui.warning.textContent = `지금은 PC를 쓰지 마세요(멈춤 키 ${meta.stopKey} 제외).`;
  const [stats, detail] = done ? ["", ""] : progressText(p);
  ui.stats.textContent = done && p.rows != null ? `확인한 방 ${p.rows}개 · 내보냄 ${p.exported ?? 0} · 안읽음 건너뜀 ${p.skippedUnread ?? 0} · 실패 ${p.failures ?? 0}` : stats;
  ui.stats.hidden = !ui.stats.textContent;
  ui.detail.textContent = detail;
  ui.detail.hidden = !detail;
  ui.bar.hidden = done;
  if (!done) { if (p.total) { ui.bar.max = p.total; ui.bar.value = p.done ?? 0; } else ui.bar.removeAttribute("value"); }
  ui.guide.hidden = done;
  ui.guide.textContent = job.state === "stopping" ? "멈추는 중입니다. 몇 초~1분 걸릴 수 있습니다."
    : job.graceful ? `멈추려면 ${meta.stopKey} 키 또는 [멈추기]. 처리 중인 방까지 마치고 저장합니다.` : "[멈추기]를 누르면 바로 중단합니다.";
  ui.stop.hidden = done || job.state === "stopping";
  ui.force.hidden = done || !(job.state === "stopping" && job.graceful);
  ui.close.hidden = !done;
  ui.result.hidden = !done;
  ui.result.textContent = text;
  if (kind === "bad" && ui.openedFor !== job.startedAt) ui.logBox.open = true; // 문제가 있으면 로그를 바로 펼친다
  ui.openedFor = done ? job.startedAt : null;
  ui.logSummary.textContent = `자세한 로그 (${job.log.length}줄)`;
  const atEnd = ui.log.scrollTop + ui.log.clientHeight >= ui.log.scrollHeight - 8;
  ui.log.textContent = job.log.join("\n");
  if (atEnd) ui.log.scrollTop = ui.log.scrollHeight;
}

function render(data) {
  if (data) { job = data.job; renderStatus(data.status); }
  renderJob();
  const running = job && job.state !== "done";
  const liveGroup = running ? (meta.features.find((f) => f.id === job.feature) || {}).group : null;
  document.querySelectorAll("button[data-run]").forEach((b) => {
    const planned = meta.features.find((f) => f.id === b.dataset.run).status !== "ready";
    b.disabled = planned || running;
    b.title = running && !planned ? "다른 작업이 실행 중입니다" : "";
  });
  for (const g of meta.groups) {
    const btn = tabButtons[g.id], live = btn.querySelector(".live");
    if (g.id === liveGroup && !live) btn.append(h("span", { class: "live", text: "실행 중" }));
    else if (g.id !== liveGroup && live) live.remove();
  }
  $("quit").disabled = !!running;
  $("quit").title = running ? "작업이 실행 중입니다. 먼저 멈추세요" : "";
}

async function poll() {
  try {
    render(await api("/api/state"));
    failures = 0;
    $("offline").hidden = true;
  } catch (e) {
    if (e.offline && ++failures >= 2) $("offline").hidden = false;
  }
  setTimeout(poll, job && job.state !== "done" ? 1000 : 3000);
}

$("quit").addEventListener("click", async () => {
  if (!confirm("종료할까요? 검은 창도 함께 닫힙니다.")) return;
  try { await api("/api/quit", {}); } catch (e) { if (!e.offline) return alert(e.message); }
  $("offline").hidden = false; // 종료되어 연결이 끊긴 것이 정상이다
});

(async () => {
  try { meta = await api("/api/features"); } catch (e) { $("status").textContent = e.message; return; }
  renderFeatures();
  poll();
})();
