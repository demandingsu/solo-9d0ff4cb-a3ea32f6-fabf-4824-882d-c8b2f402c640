/* 剧场字幕屏可视性管理 —— 前端逻辑 */
"use strict";

const SVGNS = "http://www.w3.org/2000/svg";
const W = 920, H = 430, M = 46;
let STATE = null;
let TRIAL_PREVIEW = null; // 试摆预览的虚线屏位

const $ = (sel) => document.querySelector(sel);

function el(name, attrs = {}, text = null) {
  const node = document.createElementNS(SVGNS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== null) node.textContent = text;
  return node;
}

async function api(path, body) {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  return resp.json();
}

function showMsg(text, ok) {
  const box = $("#msg");
  box.textContent = text;
  box.className = "msg " + (ok ? "ok" : "err");
}
function clearMsg() { $("#msg").className = "msg hidden"; }

async function refresh() {
  const resp = await fetch("/api/state");
  STATE = await resp.json();
  renderAll();
}

/* ---------- 侧视图 ---------- */

function scales() {
  const xs = [0], zs = [0, 1];
  for (const s of STATE.screens) { xs.push(s.x); zs.push(s.zone_bottom, s.zone_top); }
  for (const s of STATE.seats) { xs.push(s.x); zs.push(s.z); }
  for (const b of STATE.baffles) { xs.push(b.x); zs.push(b.z_bottom, b.z_top); }
  if (TRIAL_PREVIEW) { xs.push(TRIAL_PREVIEW.x); zs.push(TRIAL_PREVIEW.zone_bottom, TRIAL_PREVIEW.zone_top); }
  let minX = Math.min(...xs) - 1.5, maxX = Math.max(...xs) + 2.5;
  let maxZ = Math.max(...zs) + 1.2;
  if (maxX - minX < 1) maxX = minX + 1;
  return {
    X: (x) => M + ((x - minX) / (maxX - minX)) * (W - 2 * M),
    Z: (z) => H - M - (z / maxZ) * (H - 2 * M),
  };
}

function renderView() {
  const svg = $("#view");
  svg.innerHTML = "";
  const { X, Z } = scales();

  // 地面与坐标轴标注
  svg.appendChild(el("line", { x1: M - 10, y1: Z(0), x2: W - M + 10, y2: Z(0), class: "ground" }));
  svg.appendChild(el("text", { x: W - M + 8, y: Z(0) - 6, class: "axis" }, "x →（离屏水平距离）"));
  svg.appendChild(el("text", { x: 6, y: M - 18, class: "axis" }, "z 高"));

  // 字幕席到所属屏字幕区上下端的视线
  for (const seat of STATE.seats) {
    if (seat.status === "normal" || !seat.screen_id) continue;
    const scr = STATE.screens.find((s) => s.id === seat.screen_id);
    if (!scr) continue;
    const cls = seat.visible ? "sight ok" : "sight bad";
    for (const z of [scr.zone_bottom, scr.zone_top]) {
      svg.appendChild(el("line", {
        x1: X(seat.x), y1: Z(seat.z), x2: X(scr.x), y2: Z(z), class: cls,
      }));
    }
  }

  // 挡板
  for (const b of STATE.baffles) {
    svg.appendChild(el("line", {
      x1: X(b.x), y1: Z(b.z_bottom), x2: X(b.x), y2: Z(b.z_top), class: "baffle-line",
    }));
    svg.appendChild(el("text", { x: X(b.x) + 4, y: Z(b.z_top) - 4, class: "lbl" }, b.label));
  }

  // 两块屏
  for (const scr of STATE.screens) {
    const cls = scr.id === 1 ? "screen-line s1" : "screen-line s2";
    svg.appendChild(el("line", {
      x1: X(scr.x), y1: Z(0), x2: X(scr.x), y2: Z(scr.zone_top) - 12,
      class: "screen-pole",
    }));
    svg.appendChild(el("line", {
      x1: X(scr.x), y1: Z(scr.zone_bottom), x2: X(scr.x), y2: Z(scr.zone_top), class: cls,
    }));
    svg.appendChild(el("text", {
      x: X(scr.x) + 5, y: Z(scr.zone_top) - 16, class: "lbl strong",
    }, `${scr.name} 字幕区 ${scr.zone_bottom}~${scr.zone_top}`));
  }

  // 试摆预览（虚线）
  if (TRIAL_PREVIEW) {
    const p = TRIAL_PREVIEW;
    svg.appendChild(el("line", {
      x1: X(p.x), y1: Z(p.zone_bottom), x2: X(p.x), y2: Z(p.zone_top),
      class: "trial-line",
    }));
    svg.appendChild(el("text", { x: X(p.x) + 5, y: Z(p.zone_top) - 4, class: "lbl trial" }, "试摆位置"));
  }

  // 座位眼点
  for (const seat of STATE.seats) {
    const c = el("circle", {
      cx: X(seat.x), cy: Z(seat.z), r: 7, class: "seat " + seat.status,
    });
    const title = el("title", {},
      `${seat.label} 眼点(${seat.x}, ${seat.z}) 状态:${statusText(seat)}`);
    c.appendChild(title);
    svg.appendChild(c);
    svg.appendChild(el("text", { x: X(seat.x), y: Z(seat.z) + 20, class: "lbl seat-lbl" }, seat.label));
  }
}

function statusText(seat) {
  if (seat.status === "confirmed") return "字幕席·已确认";
  if (seat.status === "pending") return "字幕席·待处理";
  return "普通座位";
}

/* ---------- 表格与表单 ---------- */

function renderTables() {
  const sb = $("#seats tbody");
  sb.innerHTML = "";
  for (const s of STATE.seats) {
    const tr = document.createElement("tr");
    tr.className = "row-" + s.status;
    const visible = s.visible === null ? "—"
      : s.visible ? "✔ 看全" : `✘ 受挡（${s.blocking.join("、")}）`;
    tr.innerHTML = `<td>${esc(s.label)}</td><td>${s.x}</td><td>${s.z}</td>` +
      `<td>${statusText(s)}</td><td>${s.screen_name || "—"}</td><td>${visible}</td><td></td>`;
    const td = tr.lastChild;
    if (s.status !== "normal") {
      td.appendChild(button("取消字幕席", async () => {
        show(await api("/api/unconfirm", { seat_id: s.id })); await refresh();
      }));
    }
    td.appendChild(button("删除", async () => {
      show(await api("/api/seats/delete", { id: s.id })); await refresh();
    }, "danger"));
    sb.appendChild(tr);
  }

  const bb = $("#baffles tbody");
  bb.innerHTML = "";
  for (const b of STATE.baffles) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${esc(b.label)}</td><td>${b.x}</td><td>${b.z_bottom}</td><td>${b.z_top}</td><td></td>`;
    tr.lastChild.appendChild(button("删除", async () => {
      show(await api("/api/baffles/delete", { id: b.id })); await refresh();
    }, "danger"));
    bb.appendChild(tr);
  }

  const scb = $("#screens tbody");
  scb.innerHTML = "";
  for (const s of STATE.screens) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${esc(s.name)}</td><td>${s.x}</td><td>${s.zone_bottom}</td><td>${s.zone_top}</td>`;
    scb.appendChild(tr);
  }

  // 下拉框
  fillSelect($('#f-confirm select[name=seat_id]'),
    STATE.seats.filter((s) => s.status === "normal").map((s) => [s.id, `${s.label} (${s.x}, ${s.z})`]));
  const screenOpts = STATE.screens.map((s) => [s.id, s.name]);
  fillSelect($('#f-confirm select[name=screen_id]'), screenOpts);
  fillSelect($('#f-screen select[name=screen_id]'), screenOpts);
  fillSelect($('#f-trial select[name=screen_id]'), screenOpts);

  $("#summary").textContent =
    `字幕席共 ${STATE.summary.subtitle_total} 个（含待处理 ${STATE.summary.pending} 个，待处理仍算已确认）`;
}

function fillSelect(sel, pairs) {
  const cur = sel.value;
  sel.innerHTML = "";
  for (const [v, text] of pairs) {
    const o = document.createElement("option");
    o.value = v; o.textContent = text;
    sel.appendChild(o);
  }
  if ([...sel.options].some((o) => o.value === cur)) sel.value = cur;
}

function button(text, onclick, cls = "") {
  const b = document.createElement("button");
  b.type = "button"; b.textContent = text; b.className = cls;
  b.addEventListener("click", onclick);
  return b;
}

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function show(result) {
  if (result.message !== undefined) showMsg(result.message, !!result.ok);
  return result;
}

function renderAll() { renderView(); renderTables(); }

function formData(form) {
  const data = {};
  for (const el of form.elements) if (el.name) data[el.name] = el.value;
  return data;
}

/* ---------- 事件 ---------- */

window.addEventListener("DOMContentLoaded", async () => {
  $("#f-seat").addEventListener("submit", async (e) => {
    e.preventDefault();
    show(await api("/api/seats", formData(e.target)));
    e.target.reset(); await refresh();
  });

  $("#f-baffle").addEventListener("submit", async (e) => {
    e.preventDefault();
    show(await api("/api/baffles", formData(e.target)));
    e.target.reset(); await refresh();
  });

  $("#f-screen").addEventListener("submit", async (e) => {
    e.preventDefault();
    show(await api("/api/screens/set", formData(e.target)));
    await refresh();
  });

  $("#f-confirm").addEventListener("submit", async (e) => {
    e.preventDefault();
    show(await api("/api/confirm", formData(e.target)));
    await refresh();
  });

  $("#btn-preview").addEventListener("click", async () => {
    const data = formData($("#f-trial"));
    const r = await api("/api/screens/trial", { ...data, commit: false });
    show(r);
    TRIAL_PREVIEW = {
      x: parseFloat(data.x),
      zone_bottom: parseFloat(data.zone_bottom),
      zone_top: parseFloat(data.zone_top),
    };
    renderView();
  });

  $("#f-trial").addEventListener("submit", async (e) => {
    e.preventDefault();
    const data = formData(e.target);
    const r = await api("/api/screens/trial", { ...data, commit: true });
    show(r);
    if (r.committed) TRIAL_PREVIEW = null;
    await refresh();
    if (TRIAL_PREVIEW) renderView();
  });

  $("#btn-batch-example").addEventListener("click", () => {
    $("#batch-json").value = JSON.stringify([
      { op: "move_screen", screen_id: 2, x: 2, zone_bottom: 4.5, zone_top: 6.5 },
      { op: "add_baffle", label: "新装灯杆", x: 6, z_bottom: 2.5, z_top: 4.0 },
      { op: "confirm_seat", seat_id: 1, screen_id: 2 },
    ], null, 2);
  });

  $("#btn-batch").addEventListener("click", async () => {
    let opsList;
    try {
      opsList = JSON.parse($("#batch-json").value);
    } catch (err) {
      showMsg("JSON 解析失败: " + err.message, false);
      return;
    }
    const r = await api("/api/batch", { ops: opsList });
    const ul = $("#batch-result");
    ul.innerHTML = "";
    for (const item of r.results || []) {
      const li = document.createElement("li");
      li.className = item.ok ? "ok" : "err";
      li.textContent = `#${item.index + 1} [${item.op}] ${item.message}`;
      ul.appendChild(li);
    }
    showMsg(r.ok ? "批量操作全部成功" : "批量操作部分失败（见下）", !!r.ok);
    await refresh();
  });

  $("#btn-seed").addEventListener("click", async () => {
    show(await api("/api/seed")); await refresh();
  });
  $("#btn-reset").addEventListener("click", async () => {
    show(await api("/api/reset")); TRIAL_PREVIEW = null; await refresh();
  });

  await refresh();
});
