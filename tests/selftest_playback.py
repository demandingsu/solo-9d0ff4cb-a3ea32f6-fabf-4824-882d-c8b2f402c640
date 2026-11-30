"""字幕播放 / 通知插播自测。

两层覆盖：
1. playback.compute_state 纯函数：构造事件序列 + 给定时刻，确定性验证计时；
2. Flask API 端到端：注入假时钟，模拟开播、插播、换通知、手动撤下、
   到期自动撤下、页面关闭期间照常计时、播完清屏等完整流程。

运行（仓库根目录）：
    python3 tests/selftest_playback.py
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="subtitle-play-test-")
os.environ["DATABASE_PATH"] = os.path.join(_tmp, "test.db")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import playback  # noqa: E402
from app import app  # noqa: E402

PASSED = []
FAILED = []


def check(name, cond, detail=""):
    if cond:
        PASSED.append(name)
        print(f"  PASS  {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL  {name}  {detail}")


CLIENT = app.test_client()


def post(path, payload):
    resp = CLIENT.post(path, json=payload)
    return resp.status_code, resp.get_json()


def get_state(sid):
    return CLIENT.get(f"/api/play/state?screen_id={sid}").get_json()


# ---------- 假时钟：驱动 playback.now ----------

class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, dt):
        self.t += dt


CLOCK = FakeClock()
playback.now = CLOCK  # 注入；app.py 调用的是 playback.now()，自动生效


def ev(kind, t, payload=None):
    return {"id": 0, "kind": kind, "t": t, "payload": payload or {}}


LINES = [
    {"idx": 0, "text": "第一句", "duration": 3.0},
    {"idx": 1, "text": "第二句", "duration": 4.0},
    {"idx": 2, "text": "第三句", "duration": 5.0},
]
T0 = 100.0


print("== 1. 纯函数 compute_state：无通知的正常轮播 ==")
events = [ev(playback.KIND_SCRIPT, T0, {"lines": LINES})]
s = playback.compute_state(events, LINES, T0)
check("开播即第1句", s["mode"] == "main" and s["current_idx"] == 0 and s["current_text"] == "第一句")
check("第1句剩余=3", abs(s["line_remaining"] - 3.0) < 1e-9, str(s["line_remaining"]))
s = playback.compute_state(events, LINES, T0 + 2.0)
check("2秒后仍第1句、剩1秒", s["current_idx"] == 0 and abs(s["line_remaining"] - 1.0) < 1e-9)
s = playback.compute_state(events, LINES, T0 + 3.0)
check("第3秒切到第2句", s["current_idx"] == 1 and abs(s["line_remaining"] - 4.0) < 1e-9)
s = playback.compute_state(events, LINES, T0 + 11.9)
check("临近播完仍在第3句", s["current_idx"] == 2 and s["mode"] == "main")
s = playback.compute_state(events, LINES, T0 + 12.0)
check("12秒正稿播完→finished 清屏态", s["mode"] == "finished" and s["current_text"] is None)
s = playback.compute_state(events, LINES, T0 + 999.0)
check("播完后一直保持 finished", s["mode"] == "finished")
check("无事件时 idle", playback.compute_state([], LINES, T0)["mode"] == "idle")

print("== 2. 纯函数：插播暂停，撤下后当前句只播剩余时间 ==")
# T0+2 插播通知 10s（T0+12 到期），此时第1句已播2s、剩1s
events2 = events + [
    ev(playback.KIND_NOTICE, T0 + 2, {"text": "通知A", "duration": 10.0}),
    ev(playback.KIND_REMOVE, T0 + 12, {"reason": "expired"}),
]
s = playback.compute_state(events2, LINES, T0 + 5.0)
check("通知期间 mode=notice", s["mode"] == "notice" and s["notice"]["text"] == "通知A")
check("通知剩余=7s", abs(s["notice"]["remaining"] - 7.0) < 1e-9)
check("正稿冻结在第1句、剩余仍1s",
      s["current_idx"] == 0 and abs(s["line_remaining"] - 1.0) < 1e-9, str(s))
s = playback.compute_state(events2, LINES, T0 + 11.9)
check("通知到期前一刻仍暂停", s["mode"] == "notice" and s["current_idx"] == 0)
s = playback.compute_state(events2, LINES, T0 + 12.1)
check("到期后恢复正稿、第1句剩1s",
      s["mode"] == "main" and s["current_idx"] == 0 and abs(s["line_remaining"] - 0.9) < 1e-9, str(s))
s = playback.compute_state(events2, LINES, T0 + 13.0)
check("恢复1秒后切到第2句", s["current_idx"] == 1 and abs(s["line_remaining"] - 4.0) < 1e-9)
# 总时长被通知拉长 10s：原 T0+12 播完 → T0+22
s = playback.compute_state(events2, LINES, T0 + 21.9)
check("暂停后播完时刻顺延（仍在第3句）", s["mode"] == "main" and s["current_idx"] == 2)
s = playback.compute_state(events2, LINES, T0 + 22.0)
check("顺延后按时播完", s["mode"] == "finished")

print("== 3. 纯函数：手动提前撤下 ==")
events3 = events + [
    ev(playback.KIND_NOTICE, T0 + 2, {"text": "通知A", "duration": 10.0}),
    ev(playback.KIND_REMOVE, T0 + 5, {"reason": "manual"}),  # 只播了3s就手动撤
]
s = playback.compute_state(events3, LINES, T0 + 4.0)
check("手动撤前是 notice", s["mode"] == "notice")
s = playback.compute_state(events3, LINES, T0 + 5.1)
check("手动撤下后恢复、第1句剩约0.9s",
      s["mode"] == "main" and s["current_idx"] == 0 and abs(s["line_remaining"] - 0.9) < 1e-9, str(s))
# 暂停只持续 3s，播完时刻 = T0+15
s = playback.compute_state(events3, LINES, T0 + 15.0)
check("按实际暂停时长顺延播完", s["mode"] == "finished", str(s))

print("== 4. 纯函数：中途换通知，新通知重新计时、正稿仍停原处 ==")
# T0+2 通知A(10s)，T0+6 换成通知B(8s → T0+14 到期)
events4 = events + [
    ev(playback.KIND_NOTICE, T0 + 2, {"text": "通知A", "duration": 10.0}),
    ev(playback.KIND_REMOVE, T0 + 6, {"reason": "replaced"}),
    ev(playback.KIND_NOTICE, T0 + 6, {"text": "通知B", "duration": 8.0}),
]
s = playback.compute_state(events4, LINES, T0 + 5.0)
check("换之前显示通知A", s["mode"] == "notice" and s["notice"]["text"] == "通知A")
s = playback.compute_state(events4, LINES, T0 + 7.0)
check("换之后显示通知B、剩余7s",
      s["mode"] == "notice" and s["notice"]["text"] == "通知B"
      and abs(s["notice"]["remaining"] - 7.0) < 1e-9, str(s))
check("正稿仍停在第1句剩1s",
      s["current_idx"] == 0 and abs(s["line_remaining"] - 1.0) < 1e-9)
s = playback.compute_state(events4, LINES, T0 + 13.9)
check("通知B未到期继续显示", s["mode"] == "notice" and s["notice"]["text"] == "通知B")
s = playback.compute_state(events4, LINES, T0 + 14.1)
check("通知B到期后恢复正稿", s["mode"] == "main" and s["current_idx"] == 0)
# 暂停区间：2→6（4s）+ 6→14（8s）= 12s；播完 = T0+24
s = playback.compute_state(events4, LINES, T0 + 24.0)
check("两段通知累计暂停后播完", s["mode"] == "finished", str(s))

print("== 5. 纯函数：通知到期但 remove 事件缺失（页面全关场景）惰性结算 ==")
events5 = events + [
    ev(playback.KIND_NOTICE, T0 + 2, {"text": "通知A", "duration": 10.0}),
    # 没有任何 remove 事件
]
s = playback.compute_state(events5, LINES, T0 + 50.0)
check("到期后无 remove 也能恢复并继续播", s["mode"] == "finished", str(s))
s = playback.compute_state(events5, LINES, T0 + 12.1)
check("到期点后正确恢复到第1句、剩0.9s",
      s["mode"] == "main" and s["current_idx"] == 0 and abs(s["line_remaining"] - 0.9) < 1e-9, str(s))
s = playback.compute_state(events5, LINES, T0 + 13.0)
check("到期恢复1秒后切到第2句", s["mode"] == "main" and s["current_idx"] == 1, str(s))

print("== 6. 纯函数：新一轮开播清空旧轮次 ==")
events6 = events4 + [
    ev(playback.KIND_SCRIPT, T0 + 30, {"lines": LINES}),
]
new_lines = [{"idx": 0, "text": "新稿首句", "duration": 2.0}]
s = playback.compute_state(events6, new_lines, T0 + 30.5)
check("重新开播后旧通知全部作废", s["mode"] == "main" and s["notice"] is None)
check("新稿从第1句开始", s["current_text"] == "新稿首句")

print("== 7. 输入解析 parse_lines / parse_notice ==")
parsed = playback.parse_lines(" 你好 | 3 \n世界｜4\nTab\t2\n")
check("三种分隔符都能解析",
      [l["text"] for l in parsed] == ["你好", "世界", "Tab"]
      and [l["duration"] for l in parsed] == [3.0, 4.0, 2.0], str(parsed))
parsed = playback.parse_lines("字幕里含 | 竖线 | 5")
check("按最后一个分隔符切分、字幕可含|", parsed[0]["text"] == "字幕里含 | 竖线" and parsed[0]["duration"] == 5.0)
for bad, why in [
    ("没有秒数", "缺分隔符"),
    ("字幕 | abc", "秒数非数字"),
    ("字幕 | 0", "秒数非正"),
    ("字幕 | -2", "秒数负数"),
    ("  \n  ", "全空行"),
]:
    try:
        playback.parse_lines(bad)
        check(f"非法字幕被拒（{why}）", False, bad)
    except playback.PlaybackError:
        check(f"非法字幕被拒（{why}）", True)
try:
    playback.parse_notice("  ", 5)
    check("空通知被拒", False)
except playback.PlaybackError:
    check("空通知被拒", True)
try:
    playback.parse_notice("通知", 0)
    check("通知时长0被拒", False)
except playback.PlaybackError:
    check("通知时长0被拒", True)

print("== 8. API 端到端：假时钟下完整走一遍（绝对时刻锚点） ==")
# 重置环境，确保两块屏存在
post("/api/reset", {})
SID = 1
st = get_state(SID)
check("初始为 idle", st["mode"] == "idle", str(st))

# 把时钟对齐到整百，后续都用绝对时刻，避免累计误差
CLOCK.t = 1000.0
t_start = CLOCK()  # 1000：开播
code, r = post("/api/play/start", {"screen_id": SID, "lines_text": "第一句 | 3\n第二句 | 4\n第三句 | 5"})
check("开播成功", code == 200 and r["ok"] and r["line_count"] == 3, str(r))
st = get_state(SID)
check("开播后第1句、带分句列表", st["mode"] == "main" and st["current_idx"] == 0 and len(st["lines"]) == 3)

CLOCK.t = 1002.0  # 第1句已播2s，剩1s
st = get_state(SID)
check("2秒后第1句剩1s", abs(st["line_remaining"] - 1.0) < 1e-9, str(st["line_remaining"]))

CLOCK.t = 1002.0  # 插播通知A（10s，窗口 1002~1012）
code, r = post("/api/play/notice", {"screen_id": SID, "text": "中场通知", "duration": 10})
check("插播通知成功", code == 200 and r["ok"] and not r["replacing"], str(r))
st = get_state(SID)
check("插播后 mode=notice、正稿冻结第1句",
      st["mode"] == "notice" and st["notice"]["text"] == "中场通知"
      and st["current_idx"] == 0 and abs(st["line_remaining"] - 1.0) < 1e-9, str(st))

print("== 9. API：换通知重新计时 ==")
CLOCK.t = 1006.0  # 通知A已播4s，剩6s
st = get_state(SID)
check("换之前通知剩6s", abs(st["notice"]["remaining"] - 6.0) < 1e-9)
code, r = post("/api/play/notice", {"screen_id": SID, "text": "紧急通知", "duration": 8})
check("换通知成功并标记 replacing", r["ok"] and r["replacing"] is True, str(r))
st = get_state(SID)
check("新通知从替换时重新计时（剩8s，窗口1006~1014）",
      st["notice"]["text"] == "紧急通知" and abs(st["notice"]["remaining"] - 8.0) < 1e-9, str(st))
check("正稿仍停第1句剩1s", st["current_idx"] == 0 and abs(st["line_remaining"] - 1.0) < 1e-9)

print("== 10. API：手动撤下，只播剩余时间 ==")
CLOCK.t = 1009.0  # 紧急通知播了3s，手动撤下
code, r = post("/api/play/notice/remove", {"screen_id": SID})
check("手动撤下成功", r["ok"], str(r))
st = get_state(SID)
check("撤下后恢复正稿第1句、剩余回到1s",
      st["mode"] == "main" and st["current_idx"] == 0 and abs(st["line_remaining"] - 1.0) < 1e-9, str(st))
CLOCK.t = 1010.0  # 正稿恢复后再播1s，第1句（3s：1000~1002 + 1009~1010）播完
st = get_state(SID)
check("第1句剩余时间播完后切第2句", st["current_idx"] == 1, str(st))

print("== 11. API：通知到期自动撤下（页面全关也计时） ==")
CLOCK.t = 1011.0  # 第2句已播1s（4s 总时长，剩3s）时插播通知B（5s，1011~1016）
st = get_state(SID)
check("插播前第2句剩3s", st["current_idx"] == 1 and abs(st["line_remaining"] - 3.0) < 1e-9, str(st))
code, r = post("/api/play/notice", {"screen_id": SID, "text": "到期通知", "duration": 5})
check("再次插播成功", r["ok"], str(r))
CLOCK.t = 1016.1  # 不调任何撤下接口，模拟两个页面都关着；通知刚到期 0.1s
st = get_state(SID)
check("到期后重开查询自动恢复正稿", st["mode"] == "main" and st["notice"] is None, str(st))
check("恢复点仍是第2句、剩约2.9s（暂停期间冻结，恢复后才继续走）",
      st["current_idx"] == 1 and abs(st["line_remaining"] - 2.9) < 1e-9, str(st))
CLOCK.t = 1020.0  # 恢复后又播了约3.9s，第2句早已播完
st = get_state(SID)
check("恢复后正稿继续向后推进（已到第3句）", st["current_idx"] == 2, str(st))

print("== 12. API：跨通知的整稿播完与清屏 ==")
CLOCK.t = 1023.0  # 第2句再播3s播完，进入第3句
st = get_state(SID)
check("进入第3句", st["current_idx"] == 2, str(st))
CLOCK.t = 1028.0  # 第3句5s播完
st = get_state(SID)
check("正稿播完 mode=finished", st["mode"] == "finished", str(st))
check("播完无字幕无通知（清屏）", st["current_text"] is None and st["notice"] is None)
code, r = post("/api/play/notice", {"screen_id": SID, "text": "播完后的通知", "duration": 5})
check("播完后插播被拒", code == 400 and not r["ok"], str(r))

print("== 13. API：校验与边界 ==")
code, r = post("/api/play/start", {"screen_id": 999, "lines_text": "x | 1"})
check("未知屏开播被拒", code == 400 and not r["ok"], str(r))
code, r = post("/api/play/start", {"screen_id": SID, "lines_text": "坏行没有秒数"})
check("坏字幕格式被拒且带行号", code == 400 and "第 1 行" in r["message"], str(r))
code, r = post("/api/play/notice", {"screen_id": SID, "text": "x", "duration": "abc"})
check("通知时长非数字被拒", code == 400 and not r["ok"], str(r))
code, r = post("/api/play/notice/remove", {"screen_id": SID})
check("已播完屏撤通知被拒（无在播通知）", code == 400 and not r["ok"], str(r))
# 另一块屏从未开播
code, r = post("/api/play/notice", {"screen_id": 2, "text": "x", "duration": 5})
check("未开播屏插播被拒", code == 400 and not r["ok"], str(r))

print("== 14. API：停止清屏与重新开播 ==")
post("/api/play/start", {"screen_id": 2, "lines_text": "备用屏字幕 | 2"})
code, r = post("/api/play/stop", {"screen_id": 2})
check("停止成功", r["ok"], str(r))
st = get_state(2)
check("停止后回到 idle 且无分句", st["mode"] == "idle" and len(st["lines"]) == 0, str(st))
# 全部屏状态接口
allst = CLIENT.get("/api/play/state").get_json()
check("全量状态接口返回两块屏", allst["ok"] and len(allst["screens"]) == 2, str(allst)[:120])

print()
print(f"通过 {len(PASSED)} 项，失败 {len(FAILED)} 项")
if FAILED:
    print("失败项：")
    for name in FAILED:
        print("  -", name)
    sys.exit(1)
print("全部播放自测通过 ✔")
