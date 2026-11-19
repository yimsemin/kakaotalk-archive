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
const callout = (items, title) => h("div", { class: "callout callout--warn callout--strong" }, h("strong", { text: title }), h("ul", {}, items.map((n) => h("li", { text: n }))));
const choice = (input, label, warn) => h("span", { class: "choice" }, input, h("label", { for: input.id, text: label }), warn ? h("span", { class: "tag tag--warn", text: `주의: ${warn}` }) : null);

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
const number = (n) => (n ?? 0).toLocaleString();
function size(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"], i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const v = bytes / 1024 ** i;
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}
const whenText = (iso) => { const [date, time] = when(iso); return time ? `${date} ${time}` : date; };

function dataTable(d) {
  if (d.computing) return h("p", { class: "muted", text: "백업된 데이터를 집계하는 중입니다(방이 많으면 몇 초 걸립니다)…" });
  const span = d.firstDate && d.lastDate ? `${d.firstDate} ~ ${d.lastDate}` : "";
  const rows = [
    ["대화 텍스트", `방 ${number(d.rooms)}개 · 메시지 ${number(d.messages)}건`, size(d.textBytes), span],
    ["사진", `${number(d.photo.count)}개`, size(d.photo.bytes), ""],
    ["동영상", `${number(d.video.count)}개`, size(d.video.bytes), ""],
    ["첨부 파일", `${number(d.file.count)}개`, size(d.file.bytes), ""],
  ];
  const total = d.textBytes + d.photo.bytes + d.video.bytes + d.file.bytes;
  const local = d.localRooms ? ` 방 ${number(d.localRooms)}개는 톡클라우드에 없는 방(PC 전용)이라 사진·첨부가 없습니다.` : "";
  return h("div", {},
    h("table", { class: "data" },
      h("thead", {}, h("tr", {}, ["항목", "저장된 양", "용량"].map((t, i) => h("th", { scope: "col", class: i === 2 ? "num" : "", text: t })))),
      h("tbody", {}, rows.map(([name, count, bytes, note]) => h("tr", {},
        h("th", { scope: "row" }, name, note ? h("span", { class: "muted note", text: note }) : null), h("td", { text: count }), h("td", { class: "num", text: bytes })))),
      h("tfoot", {}, h("tr", {}, h("th", { scope: "row", text: "합계" }), h("td"), h("td", { class: "num", text: size(total) })))),
    h("p", { class: "muted", text: `이 PC의 백업 폴더에 실제로 저장된 것만 셉니다. 사진과 동영상은 파일 확장자로 나눕니다.${local}` }));
}

// 작업별 상태는 아래 작업 탭과 같은 이름·순서로 보인다. 행: [이름, 값, 설명, 주의 표시]
function statusGroups(s, d) {
  const changedAt = [d.lastBackupAt, s.syncAt].filter(Boolean).sort().pop();
  const stale = s.verifiedAt && changedAt && changedAt > s.verifiedAt;
  const v = s.verify;
  return [
    ["export", [
      ["마지막 내보내기 완료", whenText(s.coveredThrough), "‘지난번 이후’ 내보내기는 이 시각 이후 바뀐 방부터 처리합니다"],
      ["내보내기에 실패한 방", s.failed ? `${s.failed}개` : "없음", s.failed ? "‘지난번에 실패한 방만 다시 시도’로 다시 내보냅니다" : "", s.failed > 0],
      ...(s.pendingExports ? [["저장 대기 중인 내보내기", `${s.pendingExports}개`, "archive/_inbox에 있습니다. ‘기존 백업을 갱신하기’로 내보내면 함께 저장됩니다", true]] : []),
    ]],
    ["cloud_backup", [
      ["톡클라우드 방 목록 수집", whenText(s.snapshotAt), "방 이름을 맞추는 데 쓰는 목록입니다"],
      ["마지막 첨부 받기", whenText(s.syncAt), "받다 실패한 항목은 실행 로그에 나옵니다. 다시 실행하면 이어서 받습니다"],
    ]],
    ["cloud_trash", [
      ["톡클라우드 휴지통으로 옮긴 항목", d.computing ? "집계 중" : `${number(d.trashed)}개`, "정리 기능은 준비 중입니다"],
    ]],
    ["check", [
      ["마지막 점검", whenText(s.verifiedAt), stale ? "점검 뒤에 백업이 바뀌었습니다. 다시 점검하세요" : "", !!stale],
      ...(v ? [["점검 결과", `일치 ${number(v.ok)} · 의심 ${number(v.suspect)} · 판정 불가 ${number(v.undecidable)}`, `방 ${number(v.rooms)}개 기준. 자세한 내용은 archive/verify.md`, v.suspect > 0]] : []),
    ]],
  ];
}

let lastStatus = "";
function renderStatus(s, d) {
  const key = JSON.stringify([s, d]);
  if (key === lastStatus) return; // 바뀐 것이 없으면 다시 그리지 않는다(누르고 있는 버튼이 풀리지 않게)
  lastStatus = key;
  const titles = Object.fromEntries(meta.groups.map((g) => [g.id, g.title]));
  $("status").replaceChildren(
    ...(d.rooms === 0 ? [h("div", { class: "callout", text: "아직 백업이 없습니다. ‘대화 내보내기’에서 ‘처리할 최대 방 수’를 3~5로 줄여 먼저 시험해 보세요." })] : []),
    h("h3", { text: "백업된 데이터" }), dataTable(d),
    h("h3", { text: "작업별 상태" }),
    ...statusGroups(s, d).map(([group, rows]) => h("div", { class: "status-group" },
      h("button", { type: "button", class: "link", text: `${titles[group]} ›`, title: "이 작업으로 이동", onclick: () => { selectTab(group); $("h-work").scrollIntoView({ behavior: "smooth" }); } }),
      h("dl", {}, rows.map(([label, value, sub, alert]) => h("div", { class: `kv${alert ? " kv--alert" : ""}` },
        h("dt", { text: label }), h("dd", {}, h("strong", { text: value }), sub ? h("span", { class: "muted", text: sub }) : null)))))));
}

// ---- 기능 목록 ----
function field(feature, o, planned) {
  const id = `${feature.id}-${o.key}`;
  const radios = o.kind === "choice" && o.choices.length <= 4;
  let control;
  if (o.kind === "flag") control = choice(h("input", { type: "checkbox", id, checked: o.default === true, disabled: planned }), o.label, o.warn);
  else if (radios) {
    control = h("div", { class: "choices", id, role: "radiogroup" }, o.choices.map((c, i) =>
      choice(h("input", { type: "radio", name: id, id: `${id}-${i}`, value: c.value, checked: c.value === o.default, disabled: planned }), c.label, c.warn)));
  } else if (o.kind === "choice" || o.kind === "room") {
    const options = o.kind === "room" ? [{ value: "", label: "방을 고르세요" }] : o.choices;
    control = h("select", { id, disabled: planned }, options.map((c) => h("option", { value: c.value, text: c.label, selected: c.value === o.default })));
  } else if (o.kind === "date" || o.kind === "time") control = h("input", { type: o.kind, id, disabled: planned });
  else control = h("input", { type: "number", id, min: o.min, max: o.max, step: o.kind === "float" ? "any" : "1", inputmode: "decimal", value: o.default, disabled: planned });
  const label = o.kind === "flag" ? null : radios ? h("span", { class: "label", text: o.label }) : h("label", { for: id, text: o.label });
  const presets = o.presets.length ? h("div", { class: "presets" }, o.presets.map((p) => h("button", { type: "button", class: "btn btn--ghost btn--small", text: `최근 ${p.label}`, disabled: planned,
    onclick: () => { const d = new Date(Date.now() - p.days * 86400000); control.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; } }))) : null;
  return h("div", { class: "field", id: `${id}-field`, hidden: !!o.showWhen }, label, control, presets, o.help ? h("span", { class: "help", text: o.help }) : null);
}

function readValues(feature) {
  const values = {};
  for (const o of feature.options) {
    if ($(`${feature.id}-${o.key}-field`).hidden) continue; // 지금 고른 것과 상관없어 숨겨진 설정은 보내지 않는다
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
  const wire = (root) => { // '이 값을 골랐을 때만 보이는' 설정을 고른 값에 맞춰 보이거나 숨긴다
    for (const o of f.options.filter((x) => x.showWhen)) {
      const controller = root.querySelector(`#${f.id}-${o.showWhen.key}`), target = root.querySelector(`#${f.id}-${o.key}-field`);
      controller.addEventListener("change", () => { target.hidden = controller.querySelector("input:checked").value !== o.showWhen.value; });
    }
  };
  const run = h("button", { type: "button", class: "btn", "data-run": f.id, disabled: planned, text: planned ? "준비 중" : "실행", onclick: async () => {
    error.textContent = "";
    try {
      render(await api("/api/run", { feature: f.id, values: readValues(f), confirmed: confirm ? confirm.checked : true }));
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { error.textContent = e.message; }
  } });
  const article = h("article", { class: `feature${planned ? " feature--planned" : ""}` },
    h("div", { class: "feature-head" }, h("h3", { text: f.title }), planned ? h("span", { class: "tag", text: "준비 중" }) : null, f.tags.map(tag)),
    h("p", { class: "muted", text: planned && f.plannedNote ? `${f.summary} ${f.plannedNote}` : f.summary }),
    confirm ? callout(f.notice, "시작 전 준비와 주의") : null,
    primary.length ? fields(primary) : null,
    more.length ? h("details", {}, h("summary", { text: "더 많은 설정" }), fields(more)) : null,
    confirm ? choice(confirm, "위 준비·주의사항을 읽었고 진행합니다") : null,
    h("div", { class: "feature-actions" }, run, error));
  wire(article);
  return article;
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
  ui.warning.textContent = `지금은 PC를 쓰지 말고, 휴대폰으로 대화를 읽거나 보내지 마세요(멈춤 키 ${meta.stopKey} 제외).`;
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
  if (data) { job = data.job; renderStatus(data.status, data.data); }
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

$("open-archive").addEventListener("click", async () => {
  try { await api("/api/open", {}); } catch (e) { alert(e.message); }
});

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
