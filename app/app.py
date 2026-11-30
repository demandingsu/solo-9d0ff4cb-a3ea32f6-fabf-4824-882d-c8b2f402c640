"""Flask 入口：网页 + JSON API。"""
import math

from flask import Flask, abort, jsonify, render_template, request

import ops
import playback
from db import connect, init_db, write_tx
from geometry import blocking_baffles

app = Flask(__name__)


@app.errorhandler(ops.OpError)
def handle_op_error(exc):
    """业务校验错误统一返回 400 + 中文消息。"""
    return jsonify({"ok": False, "message": str(exc)}), 400


@app.errorhandler(playback.PlaybackError)
def handle_playback_error(exc):
    """播放业务校验错误统一返回 400 + 中文消息。"""
    return jsonify({"ok": False, "message": str(exc)}), 400


def get_conn():
    conn = connect()
    init_db(conn)
    return conn


def num(data, key):
    """解析数值字段，非法输入抛 OpError。"""
    raw = data.get(key)
    if raw is None or raw == "":
        raise ops.OpError(f"缺少数值字段: {key}")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ops.OpError(f"字段 {key} 不是数字: {raw!r}")
    if not math.isfinite(value):
        raise ops.OpError(f"字段 {key} 非法: {raw!r}")
    return value


def run_write(fn):
    """在写事务里执行操作，统一错误处理。"""
    conn = get_conn()
    try:
        with write_tx(conn):
            result = fn(conn)
        return jsonify(result)
    except ops.OpError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    finally:
        conn.close()


# ---------- 页面 ----------

@app.get("/")
def index():
    return render_template("index.html")


@app.get("/control")
def control_page():
    """舞监控制页：开播正稿、插播/换/撤通知。"""
    return render_template("control.html")


@app.get("/display")
def display_page():
    """屏上显示页：靠轮询服务器状态呈现当下该播的内容。"""
    screen_id = request.args.get("screen_id", type=int)
    conn = get_conn()
    try:
        if screen_id is None:
            abort(400)
        screen = ops.get_screen(conn, screen_id)  # 不存在会抛 OpError → 400
    finally:
        conn.close()
    return render_template("display.html", screen_id=screen_id, screen_name=screen["name"])


# ---------- 状态查询 ----------

@app.get("/api/state")
def api_state():
    conn = get_conn()
    try:
        screens = ops.all_screens(conn)
        baffles = ops.all_baffles(conn)
        seats = []
        for seat in ops.all_seats(conn):
            item = dict(seat)
            item["screen_name"] = None
            item["visible"] = None
            item["blocking"] = []
            if seat["status"] in (ops.STATUS_CONFIRMED, ops.STATUS_PENDING):
                screen = ops.get_screen(conn, seat["screen_id"])
                item["screen_name"] = screen["name"]
                blockers = blocking_baffles(
                    baffles, seat["x"], seat["z"],
                    screen["x"], screen["zone_bottom"], screen["zone_top"],
                )
                item["blocking"] = [b["label"] or f"#{b['id']}" for b in blockers]
                item["visible"] = not blockers
            seats.append(item)
        subs = ops.subtitle_seats(conn)
        return jsonify({
            "screens": screens,
            "seats": seats,
            "baffles": baffles,
            "summary": {
                "subtitle_total": len(subs),  # 含待处理（仍算已确认）
                "pending": sum(1 for s in subs if s["status"] == "pending"),
            },
        })
    finally:
        conn.close()


# ---------- 录入 ----------

@app.post("/api/seats")
def api_add_seat():
    data = request.get_json(force=True)
    label = str(data.get("label", ""))
    x, z = num(data, "x"), num(data, "z")
    return run_write(lambda c: ops.op_add_seat(c, label, x, z))


@app.post("/api/seats/delete")
def api_delete_seat():
    data = request.get_json(force=True)
    seat_id = int(num(data, "id"))
    return run_write(lambda c: ops.op_delete_seat(c, seat_id))


@app.post("/api/baffles")
def api_add_baffle():
    data = request.get_json(force=True)
    label = str(data.get("label", ""))
    x = num(data, "x")
    zb, zt = num(data, "z_bottom"), num(data, "z_top")
    return run_write(lambda c: ops.op_add_baffle(c, label, x, zb, zt))


@app.post("/api/baffles/delete")
def api_delete_baffle():
    data = request.get_json(force=True)
    baffle_id = int(num(data, "id"))
    return run_write(lambda c: ops.op_delete_baffle(c, baffle_id))


@app.post("/api/screens/set")
def api_set_screen():
    data = request.get_json(force=True)
    screen_id = int(num(data, "screen_id"))
    x = num(data, "x")
    zb, zt = num(data, "zone_bottom"), num(data, "zone_top")
    return run_write(lambda c: ops.op_set_screen(c, screen_id, x, zb, zt))


# ---------- 字幕席 ----------

@app.post("/api/confirm")
def api_confirm():
    data = request.get_json(force=True)
    seat_id = int(num(data, "seat_id"))
    screen_id = int(num(data, "screen_id"))
    return run_write(lambda c: ops.op_confirm_seat(c, seat_id, screen_id))


@app.post("/api/unconfirm")
def api_unconfirm():
    data = request.get_json(force=True)
    seat_id = int(num(data, "seat_id"))
    return run_write(lambda c: ops.op_unconfirm_seat(c, seat_id))


# ---------- 舞监试摆 ----------

@app.post("/api/screens/trial")
def api_trial():
    data = request.get_json(force=True)
    screen_id = int(num(data, "screen_id"))
    x = num(data, "x")
    zb, zt = num(data, "zone_bottom"), num(data, "zone_top")
    commit = bool(data.get("commit"))
    return run_write(
        lambda c: ops.op_trial_screen(c, screen_id, x, zb, zt, commit)
    )


# ---------- 批量同时提交 ----------

@app.post("/api/batch")
def api_batch():
    data = request.get_json(force=True)
    op_list = data.get("ops")
    if not isinstance(op_list, list):
        return jsonify({"ok": False, "message": "ops 必须是操作列表"}), 400
    return run_write(lambda c: ops.op_batch(c, op_list))


# ---------- 字幕播放 / 通知插播 ----------

def _screen_id(data):
    raw = data.get("screen_id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise playback.PlaybackError(f"screen_id 不是整数: {raw!r}")


@app.get("/api/play/state")
def api_play_state():
    """单块屏的当下播放状态；不带 screen_id 时返回全部屏。"""
    conn = get_conn()
    try:
        sid = request.args.get("screen_id", type=int)
        t = playback.now()
        if sid is None:
            screens = ops.all_screens(conn)
            return jsonify({
                "ok": True,
                "server_time": t,
                "screens": [
                    {"id": s["id"], "name": s["name"],
                     **playback.get_screen_state(conn, s["id"], t)}
                    for s in screens
                ],
            })
        playback.require_screen(conn, sid)
        result = playback.get_screen_state(conn, sid, t)
        result["lines"] = playback.current_lines(conn, sid)
        return jsonify({"ok": True, **result})
    finally:
        conn.close()


@app.post("/api/play/start")
def api_play_start():
    data = request.get_json(force=True)
    sid = _screen_id(data)
    raw_text = data.get("lines_text", "")
    return run_write(lambda c: playback.op_start_script(c, sid, raw_text))


@app.post("/api/play/notice")
def api_play_notice():
    data = request.get_json(force=True)
    sid = _screen_id(data)
    return run_write(lambda c: playback.op_start_notice(
        c, sid, data.get("text", ""), data.get("duration")))


@app.post("/api/play/notice/remove")
def api_play_notice_remove():
    data = request.get_json(force=True)
    sid = _screen_id(data)
    return run_write(lambda c: playback.op_remove_notice(c, sid))


@app.post("/api/play/stop")
def api_play_stop():
    data = request.get_json(force=True)
    sid = _screen_id(data)
    return run_write(lambda c: playback.op_stop(c, sid))


# ---------- 演示数据 ----------

SEED_SEATS = [
    ("池座A1", 8.0, 1.6),
    ("池座A2", 12.0, 2.0),
    ("池座B1", 16.0, 2.4),
    ("池座B2", 20.0, 2.8),
    ("池座C1", 24.0, 3.2),
    ("楼座D1", 14.0, 4.5),
]
SEED_BAFFLES = [
    ("楼座挑台沿", 10.0, 3.0, 4.2),
]


@app.post("/api/seed")
def api_seed():
    def _seed(conn):
        conn.execute("DELETE FROM seats")
        conn.execute("DELETE FROM baffles")
        conn.execute("DELETE FROM screens")
        conn.executemany(
            "INSERT INTO screens (id, name, x, zone_bottom, zone_top)"
            " VALUES (?, ?, ?, ?, ?)",
            [(1, "主屏", 0.0, 4.0, 6.0), (2, "备用屏", 0.0, 4.0, 6.0)],
        )
        conn.executemany(
            "INSERT INTO seats (label, x, z) VALUES (?, ?, ?)", SEED_SEATS
        )
        conn.executemany(
            "INSERT INTO baffles (label, x, z_bottom, z_top) VALUES (?, ?, ?, ?)",
            SEED_BAFFLES,
        )
        ops.refresh_statuses(conn)
        return {
            "ok": True,
            "message": "已载入示例：2 块屏、6 个座位眼点、1 道挡板（楼座挑台沿）",
        }
    return run_write(_seed)


@app.post("/api/reset")
def api_reset():
    def _reset(conn):
        conn.execute("DELETE FROM seats")
        conn.execute("DELETE FROM baffles")
        conn.execute("DELETE FROM screens")
        conn.executemany(
            "INSERT INTO screens (id, name, x, zone_bottom, zone_top)"
            " VALUES (?, ?, ?, ?, ?)",
            [(1, "主屏", 0.0, 4.0, 6.0), (2, "备用屏", 0.0, 4.0, 6.0)],
        )
        return {"ok": True, "message": "已清空座位与挡板，屏位恢复默认"}
    return run_write(_reset)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=True)
