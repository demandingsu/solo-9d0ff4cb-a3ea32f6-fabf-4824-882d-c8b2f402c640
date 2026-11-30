/* 舞监字幕控制台：开播正稿、插播/替换/撤下通知，状态每 0.5s 从服务器拉取。 */
"use strict";

const $ = (sel) => document.querySelector(sel);
let SCREENS = [];
let LAST = null;          // 最近一次服务器状态
let SERVER_OFFSET = 0;    // 服务器单调时钟 - 本地 performance 时钟
let POLL_SENT = 0;

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function showMsg(text, ok) {
  const box = $("#msg");
  box.textContent = text;
  box.className = "msg " + (ok ? "ok" : "err");
}

async function api(path, body) {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  return resp.json();
}

function currentScreenId() {
  return parseInt($("#screen-select").value, 10);
}

function modeText(mode) {
  return { idle: "待机", main: "正稿播放中", notice: "通知插播中", finished: "正稿已播完" }[mode] || mode;
}

function fmt(sec) {
  if (sec === null || sec === undefined) return "—";
  return `${Math.max(0, sec).toFixed(1)}s`;
}

/* 用服务器时钟估算“现在”的剩余秒数（两次轮询之间本地平滑倒计时） */
function syncedRemaining(remainingAtFetch) {
  if (remainingAtFetch === null || remainingAtFetch === undefined) return null;
  const nowServer = SERVER_OFFSET + performance.now() / 1000;
  return Math.max(0, remainingAtFetch + (LAST.server_time - nowServer));
}

function render() {
  if (!LAST) return;
  const panel = $("#status-panel");
  const m = LAST.mode;
  let html = `<div><span class="badge ${m}">${modeText(m)}</span></div>`;

  if (m === "idle") {
    html += `<div class="kv">尚未开播，请在左侧粘贴逐句字幕后点「开播」。</div>`;
  } else {
    html += `<div class="kv">正稿进度：<b>第 ${m === "finished" ? LAST.lines_total : (LAST.current_idx + 1)} / ${LAST.lines_total} 句</b></div>`;
    if (m !== "finished" && LAST.current_text !== null) {
      html += `<div class="big">「${esc(LAST.current_text)}」</div>`;
      html += `<div class="kv">当前句剩余：<b>${fmt(LAST.line_remaining)}</b>` +
              (m === "notice" ? "（通知期间冻结）" : "") + `</div>`;
    }
    if (m === "finished") {
      html += `<div class="kv">正稿已全部播完，显示页已自动清屏。</div>`;
    }
  }

  if (LAST.notice) {
    html += `<hr style="border:none;border-top:1px solid #eee;margin:8px 0">`;
    html += `<div class="kv" style="color:#b45309"><b>通知：${esc(LAST.notice.text)}</b></div>`;
    html += `<div class="kv">通知剩余：<b id="notice-remain">${fmt(LAST.notice.remaining)}</b> / 共 ${fmt(LAST.notice.total)}</div>`;
  }
  panel.innerHTML = html;

  // 分句列表
  const list = $("#lines-list");
  if (!LAST.lines || !LAST.lines.length) {
    list.innerHTML = `<li style="color:#999">暂无正稿</li>`;
  } else {
    list.innerHTML = LAST.lines.map((l) => {
      let cls = "";
      if (m === "finished" || l.idx < LAST.current_idx) cls = "done";
      else if (l.idx === LAST.current_idx && m !== "finished") cls = "current";
      return `<li class="${cls}">${esc(l.text)}<span class="dur">${l.duration}s</span></li>`;
    }).join("");
  }

  $("#btn-notice-remove").disabled = !LAST.notice;
  $("#btn-start").textContent = m === "idle" ? "开播" : "重新开播（替换当前正稿）";
}

/* 本地高频刷新倒计时，状态内容仍以 0.5s 轮询为准 */
function tick() {
  if (LAST && LAST.notice) {
    const el = document.getElementById("notice-remain");
    if (el) el.textContent = fmt(syncedRemaining(LAST.notice.remaining));
  }
}

async function poll() {
  const sid = currentScreenId();
  if (!sid) return;
  POLL_SENT = performance.now() / 1000;
  try {
    const resp = await fetch(`/api/play/state?screen_id=${sid}`);
    const data = await resp.json();
    if (data.ok) {
      LAST = data;
      SERVER_OFFSET = data.server_time - performance.now() / 1000;
      render();
    }
  } catch (err) {
    // 网络抖动：保留上次状态，下轮再试
  }
}

async function loadScreens() {
  const resp = await fetch("/api/state");
  const data = await resp.json();
  SCREENS = data.screens;
  const sel = $("#screen-select");
  sel.innerHTML = SCREENS.map((s) =>
    `<option value="${s.id}">${esc(s.name)}（屏 #${s.id}）</option>`).join("");
  updateDisplayLink();
}

function updateDisplayLink() {
  const sid = currentScreenId();
  $("#display-link").href = `/display?screen_id=${sid}`;
}

const EXAMPLE_LINES = [
  "开场白：欢迎光临今晚的演出 | 3",
  "第一句：大幕拉开，灯光渐亮 | 4",
  "第二句：主角登场，掌声响起 | 4",
  "第三句：今夜的故事从这里开始 | 5",
  "第四句：请各位观众将手机调至静音 | 4",
  "结束语：祝各位观演愉快 | 3",
].join("\n");

window.addEventListener("DOMContentLoaded", async () => {
  await loadScreens();
  $("#screen-select").addEventListener("change", () => {
    updateDisplayLink();
    LAST = null;
    poll();
  });

  $("#btn-lines-example").addEventListener("click", () => {
    $("#lines-text").value = EXAMPLE_LINES;
  });

  $("#btn-start").addEventListener("click", async () => {
    const r = await api("/api/play/start", {
      screen_id: currentScreenId(),
      lines_text: $("#lines-text").value,
    });
    showMsg(r.message, !!r.ok);
    if (r.ok) { LAST = null; await poll(); }
  });

  $("#btn-stop").addEventListener("click", async () => {
    const r = await api("/api/play/stop", { screen_id: currentScreenId() });
    showMsg(r.message, !!r.ok);
    if (r.ok) { LAST = null; await poll(); }
  });

  $("#f-notice").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await api("/api/play/notice", {
      screen_id: currentScreenId(),
      text: $("#notice-text").value,
      duration: $("#notice-duration").value,
    });
    showMsg(r.message, !!r.ok);
    if (r.ok) {
      $("#notice-text").value = "";
      LAST = null;
      await poll();
    }
  });

  $("#btn-notice-remove").addEventListener("click", async () => {
    const r = await api("/api/play/notice/remove", { screen_id: currentScreenId() });
    showMsg(r.message, !!r.ok);
    if (r.ok) { LAST = null; await poll(); }
  });

  await poll();
  setInterval(poll, 500);
  setInterval(tick, 200);
});
