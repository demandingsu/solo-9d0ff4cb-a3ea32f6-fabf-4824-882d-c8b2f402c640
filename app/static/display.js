/* 字幕屏显示页：只负责按服务器状态渲染，计时完全以服务器为准。
 * 轮询 /api/play/state；页面随时关掉再开，重开即显示当下内容。 */
"use strict";

const SCREEN_ID = window.SCREEN_ID;
const $ = (sel) => document.querySelector(sel);

function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

function render(data) {
  document.body.dataset.mode = data.mode;
  const subtitle = $("#subtitle");
  const noticeBanner = $("#notice-banner");
  const standby = $("#standby");

  // 通知层
  if (data.notice) {
    noticeBanner.classList.remove("hidden");
    $("#notice-text").textContent = data.notice.text;
    $("#notice-countdown").textContent = `剩余 ${Math.ceil(data.notice.remaining)} 秒`;
  } else {
    noticeBanner.classList.add("hidden");
  }

  // 正稿层：finished / idle 清屏
  if (data.mode === "main" || data.mode === "notice") {
    subtitle.textContent = data.current_text || "";
    standby.classList.add("hidden");
  } else {
    subtitle.textContent = "";
    if (data.mode === "idle") standby.classList.remove("hidden");
    else standby.classList.add("hidden"); // finished：完全清屏，不留字
  }

  $("#clock").textContent = new Date().toLocaleTimeString();
}

async function poll() {
  try {
    const resp = await fetch(`/api/play/state?screen_id=${SCREEN_ID}`);
    const data = await resp.json();
    if (data.ok) render(data);
  } catch (err) {
    // 网络抖动时保持原画面，下轮再拉
  }
}

window.addEventListener("DOMContentLoaded", () => {
  poll();
  setInterval(poll, 500);
});
