"""字幕播放与通知插播：事件日志 + 单调时钟重放。

计时规则（均由服务器时钟驱动，与前端页面是否打开无关）：
- 正稿逐句轮播，每句有固定显示秒数；通知插播期间正稿暂停在当前句。
- 通知有显示时长，到期自动撤下，也可手动撤下；撤下后当前句只播剩余时间。
- 中途换通知：新通知从替换时刻重新计时，正稿仍停在原处。
- 通知到期与手动撤下都记一条 notice_remove 事件；换通知 = 旧通知撤下 +
  新通知开始（同一写事务内两条事件）。
- 状态不做后台推进：每次读取时按 time.monotonic() 重放事件得到当下内容，
  因此两个页面都关闭也照常计时，重开显示页直接呈现当下该播的内容。

事件类型（play_events 表，只追加）：
- script_start  {lines: [{text, duration}, ...]}：开播一轮新正稿，清掉旧轮次
- notice_start  {text, duration}：开始/换一条通知
- notice_remove {reason: "manual"|"replaced"|"expired"}：撤下通知
"""
import json
import math
import time

MAX_LINES = 500
MAX_DURATION = 86400.0  # 单句/单条通知最长 24 小时，防止误填

KIND_SCRIPT = "script_start"
KIND_NOTICE = "notice_start"
KIND_REMOVE = "notice_remove"


class PlaybackError(Exception):
    """播放业务校验错误，消息直接展示给用户。"""


def now():
    """服务器单调时钟（秒）。"""
    return time.monotonic()


# ---------- 输入解析 ----------

def parse_lines(raw):
    """解析逐句字幕文本。

    每行形如「字幕内容 | 秒数」，分隔符支持 | 、｜ 或制表符，按最后一个
    分隔符切分（字幕里仍可含 |）。返回 [{text, duration}, ...]。
    """
    if not isinstance(raw, str):
        raise PlaybackError("字幕内容必须是文本")
    lines = []
    for lineno, raw_line in enumerate(raw.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        sep_pos = max(line.rfind("|"), line.rfind("｜"), line.rfind("\t"))
        if sep_pos < 0:
            raise PlaybackError(
                f"第 {lineno} 行缺少分隔符「|」与秒数，格式应为：字幕 | 秒数"
            )
        text = line[:sep_pos].strip()
        sec_raw = line[sep_pos + 1:].strip()
        if not text:
            raise PlaybackError(f"第 {lineno} 行字幕内容为空")
        try:
            duration = float(sec_raw)
        except ValueError:
            raise PlaybackError(f"第 {lineno} 行秒数不是数字: {sec_raw!r}")
        if not math.isfinite(duration) or duration <= 0:
            raise PlaybackError(f"第 {lineno} 行秒数必须是正数: {sec_raw!r}")
        if duration > MAX_DURATION:
            raise PlaybackError(f"第 {lineno} 行秒数超出上限 {MAX_DURATION:g}s")
        lines.append({"text": text, "duration": duration})
    if not lines:
        raise PlaybackError("至少需要一句字幕")
    if len(lines) > MAX_LINES:
        raise PlaybackError(f"字幕句数超出上限 {MAX_LINES} 句")
    return lines


def parse_notice(text, duration):
    text = (text or "").strip()
    if not text:
        raise PlaybackError("通知内容不能为空")
    try:
        duration = float(duration)
    except (TypeError, ValueError):
        raise PlaybackError(f"通知时长不是数字: {duration!r}")
    if not math.isfinite(duration) or duration <= 0:
        raise PlaybackError("通知时长必须是正数（秒）")
    if duration > MAX_DURATION:
        raise PlaybackError(f"通知时长超出上限 {MAX_DURATION:g}s")
    return text, duration


# ---------- 事件读取 ----------

def _events_of(conn, screen_id):
    rows = conn.execute(
        "SELECT id, kind, t, payload FROM play_events"
        " WHERE screen_id = ? ORDER BY id",
        (screen_id,),
    ).fetchall()
    events = []
    for r in rows:
        try:
            payload = json.loads(r["payload"])
        except (ValueError, TypeError):
            payload = {}
        events.append({
            "id": r["id"], "kind": r["kind"], "t": r["t"], "payload": payload,
        })
    return events


def current_lines(conn, screen_id):
    return [
        {"idx": r["idx"], "text": r["text"], "duration": r["duration"]}
        for r in conn.execute(
            "SELECT idx, text, duration FROM play_lines"
            " WHERE screen_id = ? ORDER BY idx",
            (screen_id,),
        ).fetchall()
    ]


def _add_event(conn, screen_id, kind, t, payload):
    cur = conn.execute(
        "INSERT INTO play_events (screen_id, kind, t, payload) VALUES (?, ?, ?, ?)",
        (screen_id, kind, t, json.dumps(payload, ensure_ascii=False)),
    )
    return cur.lastrowid


# ---------- 核心：按事件重放当下状态（纯函数，便于自测） ----------

def _line_at(lines, elapsed):
    """正稿有效播放 elapsed 秒后落在哪一句。

    返回 (idx, text, remaining)；整稿播完返回 (None, None, 0.0)。
    """
    acc = 0.0
    for line in lines:
        if elapsed < acc + line["duration"]:
            return line["idx"], line["text"], line["duration"] - (elapsed - acc)
        acc += line["duration"]
    return None, None, 0.0


def compute_state(events, lines, t):
    """重放事件，返回 t 时刻该屏的播放状态（纯函数）。

    返回字段：
    - mode: idle（未开播/已停）| main（正稿）| notice（通知）| finished（正稿播完）
    - current_idx/current_text/line_remaining：正稿当前句与剩余秒（暂停时冻结）
    - notice: {text, remaining, total, started_at} 或 None
    - script_started_at/finished_at/last_event_id
    """
    idle = {
        "mode": "idle",
        "script_started_at": None,
        "finished_at": None,
        "current_idx": None,
        "current_text": None,
        "line_remaining": None,
        "notice": None,
        "last_event_id": None,
    }
    if not events or not lines:
        return idle

    # 1) 重放事件，定位最近一轮正稿，并归并通知区间 [start, end)
    started_at = None
    notice_intervals = []  # 已结束的区间
    active = None          # 进行中的区间（可能已到期但未结算）
    last_event_id = None
    for ev in events:
        if ev["t"] > t:
            break  # 未来事件在查询时刻 t 尚未发生，不参与重放
        last_event_id = ev["id"]
        if ev["kind"] == KIND_SCRIPT:
            started_at = ev["t"]
            notice_intervals = []
            active = None
        elif ev["kind"] == KIND_NOTICE:
            if started_at is None:
                continue  # 防御：开播前的脏事件忽略
            if active is not None:
                # 换通知：旧区间在替换时刻截断
                notice_intervals.append({
                    "start": active["start"],
                    "end": min(ev["t"], active["end"]),
                })
            total = float(ev["payload"].get("duration", 0.0))
            active = {
                "start": ev["t"],
                "end": ev["t"] + max(total, 0.0),
                "text": ev["payload"].get("text", ""),
                "total": total,
            }
        elif ev["kind"] == KIND_REMOVE:
            if active is not None:
                notice_intervals.append({
                    "start": active["start"],
                    "end": min(ev["t"], active["end"]),
                })
                active = None

    if started_at is None:
        return {**idle, "last_event_id": last_event_id}

    # 2) 活动通知在 t 时刻是否仍在显示
    notice_out = None
    if active is not None and t < active["end"]:
        notice_out = {
            "text": active["text"],
            "started_at": active["start"],
            "total": active["total"],
            "remaining": active["end"] - t,
        }

    # 3) 计算正稿有效播放时长（扣除通知占用）
    if notice_out is not None:
        # 活动通知自身的时间不计入已发生暂停；当前句冻结在通知开始前的位置。
        # 通知开始前的有效播放时间 = 自然经过时间 - 此前各通知区间占用。
        paused_before = 0.0
        for iv in notice_intervals:
            s = max(iv["start"], started_at)
            e = min(iv["end"], notice_out["started_at"])
            if e > s:
                paused_before += e - s
        frozen_elapsed = max(
            0.0, notice_out["started_at"] - started_at - paused_before
        )
        f_idx, f_text, f_remaining = _line_at(lines, frozen_elapsed)
        return {
            "mode": "notice",
            "script_started_at": started_at,
            "finished_at": None,
            "current_idx": f_idx,
            "current_text": f_text,
            "line_remaining": f_remaining,
            "notice": notice_out,
            "last_event_id": last_event_id,
        }

    if active is not None:
        # 通知已到期、remove 事件尚未落库：惰性结算
        notice_intervals = notice_intervals + [{
            "start": active["start"], "end": active["end"],
        }]
        active = None

    paused = 0.0
    for iv in notice_intervals:
        # 只统计正稿开播之后、且已经发生的区间
        s = max(iv["start"], started_at)
        e = min(iv["end"], t)
        if e > s:
            paused += e - s

    elapsed = max(0.0, t - started_at - paused)
    idx, text, remaining = _line_at(lines, elapsed)

    if idx is None:
        total_main = sum(l["duration"] for l in lines)
        return {
            "mode": "finished",
            "script_started_at": started_at,
            "finished_at": started_at + total_main + paused,
            "current_idx": len(lines),
            "current_text": None,
            "line_remaining": 0.0,
            "notice": None,
            "last_event_id": last_event_id,
        }

    return {
        "mode": "main",
        "script_started_at": started_at,
        "finished_at": None,
        "current_idx": idx,
        "current_text": text,
        "line_remaining": remaining,
        "notice": None,
        "last_event_id": last_event_id,
    }


def get_screen_state(conn, screen_id, t=None):
    """读取某块屏的当下播放状态（含服务端时间戳，供前端校时）。"""
    if t is None:
        t = now()
    events = _events_of(conn, screen_id)
    lines = current_lines(conn, screen_id)
    state = compute_state(events, lines, t)
    state["server_time"] = t
    state["lines_total"] = len(lines)
    return state


# ---------- 写操作（在调用方的写事务内执行） ----------

def require_screen(conn, screen_id):
    row = conn.execute(
        "SELECT id, name FROM screens WHERE id = ?", (screen_id,)
    ).fetchone()
    if row is None:
        raise PlaybackError(f"屏不存在: id={screen_id}")
    return dict(row)


def op_start_script(conn, screen_id, raw_text, t=None):
    """开播一轮新正稿：替换字幕与全部播放事件，正稿立即从第 1 句开始。"""
    if t is None:
        t = now()
    screen = require_screen(conn, screen_id)
    lines = parse_lines(raw_text)
    conn.execute("DELETE FROM play_events WHERE screen_id = ?", (screen_id,))
    conn.execute("DELETE FROM play_lines WHERE screen_id = ?", (screen_id,))
    conn.executemany(
        "INSERT INTO play_lines (screen_id, idx, text, duration) VALUES (?, ?, ?, ?)",
        [(screen_id, i, l["text"], l["duration"]) for i, l in enumerate(lines)],
    )
    _add_event(conn, screen_id, KIND_SCRIPT, t, {"lines": lines})
    return {
        "ok": True,
        "message": f"「{screen['name']}」已开播：共 {len(lines)} 句，"
                   f"正稿总时长 {sum(l['duration'] for l in lines):g}s",
        "line_count": len(lines),
    }


def op_start_notice(conn, screen_id, text, duration, t=None):
    """插播通知。已有通知在播则替换：旧通知立即结束、新通知重新计时。"""
    if t is None:
        t = now()
    screen = require_screen(conn, screen_id)
    text, duration = parse_notice(text, duration)
    state = get_screen_state(conn, screen_id, t)
    if state["script_started_at"] is None:
        raise PlaybackError(f"「{screen['name']}」尚未开播正稿，无法插播通知")
    if state["mode"] == "finished":
        raise PlaybackError(f"「{screen['name']}」正稿已播完，请重新开播后再插播")
    replacing = state["notice"] is not None
    if replacing:
        _add_event(conn, screen_id, KIND_REMOVE, t, {"reason": "replaced"})
    _add_event(conn, screen_id, KIND_NOTICE, t, {"text": text, "duration": duration})
    verb = "已替换通知并重新计时" if replacing else "已插播通知，正稿暂停"
    return {
        "ok": True,
        "replacing": replacing,
        "message": f"「{screen['name']}」{verb}：通知显示 {duration:g}s，"
                   f"正稿停在第 {state['current_idx'] + 1} 句",
    }


def op_remove_notice(conn, screen_id, t=None):
    """手动撤下通知；正稿当前句从剩余时间继续。"""
    if t is None:
        t = now()
    screen = require_screen(conn, screen_id)
    state = get_screen_state(conn, screen_id, t)
    if state["notice"] is None:
        if state["script_started_at"] is None:
            raise PlaybackError(f"「{screen['name']}」没有在播的通知")
        raise PlaybackError(f"「{screen['name']}」当前没有在播的通知（可能已到期）")
    _add_event(conn, screen_id, KIND_REMOVE, t, {"reason": "manual"})
    return {
        "ok": True,
        "message": f"「{screen['name']}」通知已撤下，正稿从第"
                   f" {state['current_idx'] + 1} 句剩余 {state['line_remaining']:.1f}s 继续",
    }


def op_stop(conn, screen_id, t=None):
    """停止并清屏：清掉该屏的播放事件与字幕。"""
    if t is None:
        t = now()
    screen = require_screen(conn, screen_id)
    conn.execute("DELETE FROM play_events WHERE screen_id = ?", (screen_id,))
    conn.execute("DELETE FROM play_lines WHERE screen_id = ?", (screen_id,))
    return {"ok": True, "message": f"「{screen['name']}」已停止并清屏"}
