"""交付前自测：用 Flask test client 走一遍关键操作。

运行（仓库根目录）：
    python3 tests/selftest.py
"""
import os
import sys
import tempfile

# 用独立临时数据库，避免污染演示数据
_tmp = tempfile.mkdtemp(prefix="subtitle-test-")
os.environ["DATABASE_PATH"] = os.path.join(_tmp, "test.db")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from app import app  # noqa: E402

CLIENT = app.test_client()
PASSED = []
FAILED = []


def check(name, cond, detail=""):
    if cond:
        PASSED.append(name)
        print(f"  PASS  {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL  {name}  {detail}")


def post(path, payload):
    resp = CLIENT.post(path, json=payload)
    return resp.status_code, resp.get_json()


def state():
    return CLIENT.get("/api/state").get_json()


def seat_by_label(st, label):
    return next(s for s in st["seats"] if s["label"] == label)


def screen(st, sid):
    return next(s for s in st["screens"] if s["id"] == sid)


print("== 1. 初始状态与示例数据 ==")
code, r = post("/api/reset", {})
check("重置成功", code == 200 and r["ok"])
st = state()
check("初始有两块屏", len(st["screens"]) == 2, str(st["screens"]))
check("初始无座位", len(st["seats"]) == 0)

code, r = post("/api/seed", {})
st = state()
check("示例载入：6 座位 1 挡板", len(st["seats"]) == 6 and len(st["baffles"]) == 1)

print("== 2. 确认字幕席：看全才可确认 ==")
s1 = seat_by_label(st, "池座A1")   # 无遮挡
s3 = seat_by_label(st, "池座B1")   # 被楼座挑台沿挡
code, r = post("/api/confirm", {"seat_id": s1["id"], "screen_id": 1})
check("看全的座位确认成功", code == 200 and r["ok"], str(r))
code, r = post("/api/confirm", {"seat_id": s3["id"], "screen_id": 1})
check("受挡座位确认被拒", code == 400 and not r["ok"], str(r))
check("拒绝原因含挡板名", "楼座挑台沿" in r.get("message", ""), r.get("message"))
st = state()
check("确认后字幕席计数=1", st["summary"]["subtitle_total"] == 1)

print("== 3. 补录挡板：受挡字幕席→待处理，仍算已确认 ==")
# 在 x=4 加挡板，正好挡住 池座A1(8,1.6) 看主屏(0, 4~6)
code, r = post("/api/baffles", {"label": "新装灯杆", "x": 4, "z_bottom": 2.5, "z_top": 4.0})
check("补录挡板成功", code == 200 and r["ok"], str(r))
check("返回受挡席位为池座A1",
      [c["label"] for c in r.get("newly_pending", [])] == ["池座A1"], str(r))
st = state()
s1 = seat_by_label(st, "池座A1")
check("池座A1 状态=待处理", s1["status"] == "pending", s1["status"])
check("待处理仍算已确认（计数仍=1）", st["summary"]["subtitle_total"] == 1
      and st["summary"]["pending"] == 1, str(st["summary"]))

print("== 4. 试摆提交：有字幕席受挡则保留正式屏位 ==")
# 把主屏字幕区抬到 5.5~7，池座A1(待处理) 会被新装灯杆挡住 → 必须拒绝
code, r = post("/api/screens/trial",
               {"screen_id": 1, "x": 0, "zone_bottom": 5.5, "zone_top": 7.0, "commit": True})
check("受挡试摆被拒绝", not r["ok"] and not r["committed"], str(r))
check("受挡名单含待处理席位（待处理仍参与校验）",
      any(b["label"] == "池座A1" for b in r.get("blocked", [])), str(r))
st = state()
check("正式屏位保留不变",
      screen(st, 1)["zone_bottom"] == 4.0 and screen(st, 1)["zone_top"] == 6.0,
      str(screen(st, 1)))

print("== 5. 删除挡板后待处理自动恢复；合法试摆生效 ==")
st = state()
gan = next(b for b in st["baffles"] if b["label"] == "新装灯杆")
code, r = post("/api/baffles/delete", {"id": gan["id"]})
check("删除挡板成功", r["ok"], str(r))
st = state()
check("池座A1 恢复已确认", seat_by_label(st, "池座A1")["status"] == "confirmed")
# 预览一个合法位置
code, r = post("/api/screens/trial",
               {"screen_id": 1, "x": 0, "zone_bottom": 3.8, "zone_top": 5.8, "commit": False})
check("预览合法位置返回可提交", r["ok"] and not r["committed"], str(r))
code, r = post("/api/screens/trial",
               {"screen_id": 1, "x": 0, "zone_bottom": 3.8, "zone_top": 5.8, "commit": True})
check("合法试摆提交生效", r["ok"] and r["committed"], str(r))
st = state()
check("屏位已更新", screen(st, 1)["zone_bottom"] == 3.8, str(screen(st, 1)))

print("== 6. 批量同时提交：后生效的操作按最新状态判断 ==")
code, _ = post("/api/seed", {})
st = state()
s2 = seat_by_label(st, "池座A2")  # (12, 2.0)，初始能看全主屏
# 顺序一：先补录挡板（挡住池座A2），再确认池座A2 → 确认必须失败
code, r = post("/api/batch", {"ops": [
    {"op": "add_baffle", "label": "临时灯杆", "x": 6, "z_bottom": 2.8, "z_top": 4.2},
    {"op": "confirm_seat", "seat_id": s2["id"], "screen_id": 1},
]})
res = r["results"]
check("顺序一：挡板先生效", res[0]["ok"], str(res))
check("顺序一：确认按最新状态被拒", not res[1]["ok"], str(res))
st = state()
check("顺序一：池座A2 仍是普通座位",
      seat_by_label(st, "池座A2")["status"] == "normal")

code, _ = post("/api/seed", {})
st = state()
s2 = seat_by_label(st, "池座A2")
# 顺序二：先确认池座A2，再补录同一挡板 → 确认成功，随后被标为待处理
code, r = post("/api/batch", {"ops": [
    {"op": "confirm_seat", "seat_id": s2["id"], "screen_id": 1},
    {"op": "add_baffle", "label": "临时灯杆", "x": 6, "z_bottom": 2.8, "z_top": 4.2},
]})
res = r["results"]
check("顺序二：确认先生效", res[0]["ok"], str(res))
check("顺序二：挡板后生效", res[1]["ok"], str(res))
st = state()
check("顺序二：池座A2 确认后被挡→待处理",
      seat_by_label(st, "池座A2")["status"] == "pending")

print("== 7. 批量：换屏位与确认同时提交，确认按新屏位判断 ==")
code, _ = post("/api/seed", {})
st = state()
s4 = seat_by_label(st, "池座B2")  # (20, 2.8)，看旧屏位(0,4~6)被挑台沿挡
code, r = post("/api/confirm", {"seat_id": s4["id"], "screen_id": 2})
check("对照：旧屏位下确认池座B2被拒", code == 400 and not r["ok"], str(r))
# 批量：备用屏挪到 x=12（挑台沿不再在视线中间），再确认池座B2 → 成功
code, r = post("/api/batch", {"ops": [
    {"op": "move_screen", "screen_id": 2, "x": 12, "zone_bottom": 4.0, "zone_top": 6.0},
    {"op": "confirm_seat", "seat_id": s4["id"], "screen_id": 2},
]})
res = r["results"]
check("批量：备用屏挪动生效", res[0]["ok"] and res[0].get("committed"), str(res))
check("批量：确认按新屏位判断成功", res[1]["ok"], str(res))
st = state()
check("备用屏已在新位置", screen(st, 2)["x"] == 12.0, str(screen(st, 2)))

print("== 8. 输入校验 ==")
code, r = post("/api/baffles", {"label": "坏挡板", "x": 3, "z_bottom": 5, "z_top": 2})
check("挡板上端≤下端被拒", code == 400 and not r["ok"], str(r))
code, r = post("/api/screens/trial",
               {"screen_id": 1, "x": 0, "zone_bottom": 7, "zone_top": 5, "commit": True})
check("字幕区上端≤下端被拒", code == 400 and not r["ok"], str(r))
code, r = post("/api/seats", {"label": "坏座位", "x": "abc", "z": 1})
check("非数字坐标被拒", code == 400 and not r["ok"], str(r))
code, r = post("/api/batch", {"ops": [{"op": "fly_to_moon"}]})
check("未知批量操作类型报错", not r["results"][0]["ok"], str(r))

print("== 9. 取消字幕席 ==")
code, _ = post("/api/seed", {})
st = state()
s1 = seat_by_label(st, "池座A1")
post("/api/confirm", {"seat_id": s1["id"], "screen_id": 1})
code, r = post("/api/unconfirm", {"seat_id": s1["id"]})
check("取消字幕席成功", r["ok"], str(r))
st = state()
check("取消后字幕席计数=0", st["summary"]["subtitle_total"] == 0)

print()
print(f"通过 {len(PASSED)} 项，失败 {len(FAILED)} 项")
if FAILED:
    print("失败项：")
    for name in FAILED:
        print("  -", name)
    sys.exit(1)
print("全部自测通过 ✔")
