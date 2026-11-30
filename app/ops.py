"""业务操作层：所有改变状态的操作都走这里，单个接口与批量提交共用。

规则汇总：
- 只有能看全“同一块屏”整个字幕区的座位才能确认为字幕席；
- 补录挡板后，受挡的字幕席标为“待处理”，但仍算已确认字幕席；
- 舞监试摆屏位：提交时必须让所有字幕席（含待处理）都能看全，
  否则不生效、保留正式屏位，并列出受挡席位；
- 任何状态变化后重算：看全的待处理席位恢复为已确认，
  不再看全的已确认席位转为待处理。
"""
from geometry import sees_full_zone, blocking_baffles

STATUS_NORMAL = "normal"
STATUS_CONFIRMED = "confirmed"
STATUS_PENDING = "pending"  # 待处理（仍算已确认）


class OpError(Exception):
    """业务校验错误，消息直接展示给用户。"""


# ---------- 查询 ----------

def get_screen(conn, screen_id):
    row = conn.execute(
        "SELECT * FROM screens WHERE id = ?", (screen_id,)
    ).fetchone()
    if row is None:
        raise OpError(f"屏不存在: id={screen_id}")
    return dict(row)


def get_seat(conn, seat_id):
    row = conn.execute(
        "SELECT * FROM seats WHERE id = ?", (seat_id,)
    ).fetchone()
    if row is None:
        raise OpError(f"座位不存在: id={seat_id}")
    return dict(row)


def all_baffles(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM baffles").fetchall()]


def all_screens(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM screens ORDER BY id").fetchall()]


def all_seats(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM seats ORDER BY id").fetchall()]


def subtitle_seats(conn, screen_id=None):
    """字幕席 = 已确认 + 待处理（待处理仍算已确认）。"""
    sql = "SELECT * FROM seats WHERE status IN ('confirmed', 'pending')"
    args = ()
    if screen_id is not None:
        sql += " AND screen_id = ?"
        args = (screen_id,)
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def _screen_label(conn, screen_id):
    try:
        return get_screen(conn, screen_id)["name"]
    except OpError:
        return "?"


# ---------- 状态重算 ----------

def refresh_statuses(conn):
    """按当前挡板与屏位重算所有字幕席状态，返回变化列表。"""
    baffles = all_baffles(conn)
    changes = []
    for seat in subtitle_seats(conn):
        screen = get_screen(conn, seat["screen_id"])
        visible = sees_full_zone(
            baffles, seat["x"], seat["z"],
            screen["x"], screen["zone_bottom"], screen["zone_top"],
        )
        new_status = STATUS_CONFIRMED if visible else STATUS_PENDING
        if new_status != seat["status"]:
            conn.execute(
                "UPDATE seats SET status = ? WHERE id = ?",
                (new_status, seat["id"]),
            )
            changes.append({
                "seat_id": seat["id"],
                "label": seat["label"],
                "from": seat["status"],
                "to": new_status,
            })
    return changes


# ---------- 校验 ----------

def validate_zone(zone_bottom, zone_top):
    if not zone_top > zone_bottom:
        raise OpError(
            f"字幕区/挡板上端({zone_top})必须大于下端({zone_bottom})"
        )


# ---------- 操作 ----------

def op_add_seat(conn, label, x, z):
    label = (label or "").strip() or f"座位{x:g},{z:g}"
    cur = conn.execute(
        "INSERT INTO seats (label, x, z) VALUES (?, ?, ?)", (label, x, z)
    )
    return {"ok": True, "seat_id": cur.lastrowid, "message": f"已录入座位眼点「{label}」"}


def op_delete_seat(conn, seat_id):
    seat = get_seat(conn, seat_id)
    conn.execute("DELETE FROM seats WHERE id = ?", (seat_id,))
    return {"ok": True, "message": f"已删除座位「{seat['label']}」"}


def op_confirm_seat(conn, seat_id, screen_id):
    """确认字幕席：必须能看全同一块屏的整个字幕区。"""
    seat = get_seat(conn, seat_id)
    screen = get_screen(conn, screen_id)
    if seat["status"] in (STATUS_CONFIRMED, STATUS_PENDING):
        raise OpError(
            f"「{seat['label']}」已是「{_screen_label(conn, seat['screen_id'])}」"
            "的字幕席，请先取消再改认"
        )
    blockers = blocking_baffles(
        all_baffles(conn), seat["x"], seat["z"],
        screen["x"], screen["zone_bottom"], screen["zone_top"],
    )
    if blockers:
        names = "、".join(b["label"] or f"#{b['id']}" for b in blockers)
        raise OpError(
            f"「{seat['label']}」看不全「{screen['name']}」的字幕区"
            f"（受挡于：{names}），不能确认为字幕席"
        )
    conn.execute(
        "UPDATE seats SET status = 'confirmed', screen_id = ? WHERE id = ?",
        (screen_id, seat_id),
    )
    return {
        "ok": True,
        "message": f"已确认「{seat['label']}」为「{screen['name']}」字幕席",
    }


def op_unconfirm_seat(conn, seat_id):
    seat = get_seat(conn, seat_id)
    if seat["status"] not in (STATUS_CONFIRMED, STATUS_PENDING):
        raise OpError(f"「{seat['label']}」不是字幕席")
    conn.execute(
        "UPDATE seats SET status = 'normal', screen_id = NULL WHERE id = ?",
        (seat_id,),
    )
    return {"ok": True, "message": f"已取消「{seat['label']}」的字幕席"}


def op_add_baffle(conn, label, x, z_bottom, z_top):
    """补录竖直挡板：受挡的字幕席转为待处理（仍算已确认）。"""
    validate_zone(z_bottom, z_top)
    label = (label or "").strip() or f"挡板@{x:g}"
    cur = conn.execute(
        "INSERT INTO baffles (label, x, z_bottom, z_top) VALUES (?, ?, ?, ?)",
        (label, x, z_bottom, z_top),
    )
    changes = refresh_statuses(conn)
    newly_pending = [c for c in changes if c["to"] == STATUS_PENDING]
    msg = f"已补录挡板「{label}」"
    if newly_pending:
        names = "、".join(c["label"] for c in newly_pending)
        msg += f"；受挡字幕席已标为待处理（仍算已确认）：{names}"
    return {
        "ok": True,
        "baffle_id": cur.lastrowid,
        "newly_pending": newly_pending,
        "message": msg,
    }


def op_delete_baffle(conn, baffle_id):
    row = conn.execute(
        "SELECT * FROM baffles WHERE id = ?", (baffle_id,)
    ).fetchone()
    if row is None:
        raise OpError(f"挡板不存在: id={baffle_id}")
    conn.execute("DELETE FROM baffles WHERE id = ?", (baffle_id,))
    changes = refresh_statuses(conn)
    recovered = [c for c in changes if c["to"] == STATUS_CONFIRMED]
    msg = f"已删除挡板「{row['label']}」"
    if recovered:
        names = "、".join(c["label"] for c in recovered)
        msg += f"；恢复为已确认：{names}"
    return {"ok": True, "recovered": recovered, "message": msg}


def op_set_screen(conn, screen_id, x, zone_bottom, zone_top):
    """直接录入/修改屏位（建档用）。受挡字幕席转为待处理。"""
    validate_zone(zone_bottom, zone_top)
    screen = get_screen(conn, screen_id)
    conn.execute(
        "UPDATE screens SET x = ?, zone_bottom = ?, zone_top = ? WHERE id = ?",
        (x, zone_bottom, zone_top, screen_id),
    )
    changes = refresh_statuses(conn)
    became_pending = [c for c in changes if c["to"] == STATUS_PENDING]
    msg = (
        f"已设置「{screen['name']}」屏位：x={x:g}，"
        f"字幕区 {zone_bottom:g}~{zone_top:g}"
    )
    if became_pending:
        names = "、".join(c["label"] for c in became_pending)
        msg += f"；受挡字幕席已标为待处理：{names}"
    return {"ok": True, "became_pending": became_pending, "message": msg}


def _blocked_subtitle_seats(conn, screen_id, x, zone_bottom, zone_top):
    """若屏移到指定位置，哪些字幕席（含待处理）将看不全字幕区。"""
    baffles = all_baffles(conn)
    blocked = []
    for seat in subtitle_seats(conn, screen_id=screen_id):
        if not sees_full_zone(
            baffles, seat["x"], seat["z"], x, zone_bottom, zone_top
        ):
            blocked.append(seat)
    return blocked


def op_trial_screen(conn, screen_id, x, zone_bottom, zone_top, commit):
    """舞监试摆屏位。

    commit=False：预览，返回若搬到该位置会受挡的字幕席；
    commit=True：提交，仅当所有字幕席（含待处理）都能看全时生效，
                 否则保留正式屏位并列出受挡席位。
    """
    validate_zone(zone_bottom, zone_top)
    screen = get_screen(conn, screen_id)
    blocked = _blocked_subtitle_seats(conn, screen_id, x, zone_bottom, zone_top)
    if blocked:
        names = "、".join(s["label"] for s in blocked)
        return {
            "ok": False,
            "committed": False,
            "blocked": [
                {"seat_id": s["id"], "label": s["label"], "status": s["status"]}
                for s in blocked
            ],
            "message": (
                f"试摆未生效：{len(blocked)} 个字幕席将看不全字幕区"
                f"（{names}），已保留「{screen['name']}」正式屏位"
            ),
        }
    if not commit:
        return {
            "ok": True,
            "committed": False,
            "blocked": [],
            "message": (
                f"预览：所有字幕席都能看全「{screen['name']}」"
                f"在 x={x:g}、字幕区 {zone_bottom:g}~{zone_top:g} 的字幕区，可提交"
            ),
        }
    conn.execute(
        "UPDATE screens SET x = ?, zone_bottom = ?, zone_top = ? WHERE id = ?",
        (x, zone_bottom, zone_top, screen_id),
    )
    refresh_statuses(conn)
    return {
        "ok": True,
        "committed": True,
        "blocked": [],
        "message": (
            f"试摆已生效：「{screen['name']}」新屏位 x={x:g}，"
            f"字幕区 {zone_bottom:g}~{zone_top:g}，全部字幕席可看全"
        ),
    }


# ---------- 批量同时提交 ----------

def apply_op(conn, op):
    """按操作类型分发；调用方保证按提交顺序逐个执行，
    因此后生效的操作看到的就是最新状态。"""
    kind = op.get("op")
    if kind == "move_screen":  # 换屏位（试摆提交，带全量校验）
        return op_trial_screen(
            conn, int(op["screen_id"]), float(op["x"]),
            float(op["zone_bottom"]), float(op["zone_top"]), commit=True,
        )
    if kind == "set_screen":  # 直接录入屏位
        return op_set_screen(
            conn, int(op["screen_id"]), float(op["x"]),
            float(op["zone_bottom"]), float(op["zone_top"]),
        )
    if kind == "confirm_seat":
        return op_confirm_seat(conn, int(op["seat_id"]), int(op["screen_id"]))
    if kind == "unconfirm_seat":
        return op_unconfirm_seat(conn, int(op["seat_id"]))
    if kind == "add_baffle":
        return op_add_baffle(
            conn, op.get("label", ""), float(op["x"]),
            float(op["z_bottom"]), float(op["z_top"]),
        )
    if kind == "delete_baffle":
        return op_delete_baffle(conn, int(op["baffle_id"]))
    if kind == "add_seat":
        return op_add_seat(
            conn, op.get("label", ""), float(op["x"]), float(op["z"])
        )
    raise OpError(f"未知操作类型: {kind!r}")


def op_batch(conn, ops):
    """同时提交的一组操作：按列表顺序依次生效，
    后生效的操作按最新状态判断。单个失败不影响其余操作，
    每个操作的结果都会返回。"""
    if not isinstance(ops, list) or not ops:
        raise OpError("批量提交需要非空的操作列表")
    results = []
    for i, op in enumerate(ops):
        try:
            r = apply_op(conn, op)
        except OpError as exc:
            r = {"ok": False, "message": str(exc)}
        except (KeyError, TypeError, ValueError) as exc:
            r = {"ok": False, "message": f"操作参数错误: {exc}"}
        results.append({"index": i, "op": op.get("op"), **r})
    return {"ok": all(r["ok"] for r in results), "results": results}
