"""侧视图可视性几何计算。

坐标系：x 为水平距离（舞台/屏方向），z 为高度。
- 座位眼点：(x, z)
- 屏：位于 x 处的竖直线，字幕区为 [zone_bottom, zone_top] 一段
- 竖直挡板：位于 x 处的竖直线段 [z_bottom, z_top]

"看全字幕区" = 眼点到字幕区**每一点**的视线都不被任何挡板挡住。
眼点到字幕区各点的视线在挡板 x 处的高度随字幕区高度线性变化，
因此所有视线在挡板处的高度构成一个区间 [z1, z2]（由上下端点决定），
该区间与挡板区间相交即表示字幕区有一部分被挡。
"""

EPS = 1e-9


def _intervals_intersect(a_lo, a_hi, b_lo, b_hi):
    # 擦边（恰好等于挡板边缘）按受挡处理，偏保守
    return not (a_hi < b_lo - EPS or a_lo > b_hi + EPS)


def baffle_blocks(baffle, seat_x, seat_z, screen_x, zone_bottom, zone_top):
    """判断单个竖直挡板是否挡住眼点到字幕区（至少一部分）的视线。"""
    dx = screen_x - seat_x
    if abs(dx) < EPS:
        return False  # 眼点与屏同一竖线，中间不存在挡板
    t = (baffle["x"] - seat_x) / dx
    if t <= EPS or t >= 1.0 - EPS:
        return False  # 挡板不在眼点与屏之间
    z1 = seat_z + t * (zone_bottom - seat_z)
    z2 = seat_z + t * (zone_top - seat_z)
    lo, hi = (z1, z2) if z1 <= z2 else (z2, z1)
    b_lo = min(baffle["z_bottom"], baffle["z_top"])
    b_hi = max(baffle["z_bottom"], baffle["z_top"])
    return _intervals_intersect(lo, hi, b_lo, b_hi)


def blocking_baffles(baffles, seat_x, seat_z, screen_x, zone_bottom, zone_top):
    """返回所有挡住该眼点看全字幕区的挡板。"""
    return [
        b for b in baffles
        if baffle_blocks(b, seat_x, seat_z, screen_x, zone_bottom, zone_top)
    ]


def sees_full_zone(baffles, seat_x, seat_z, screen_x, zone_bottom, zone_top):
    """眼点是否能看全该屏的整个字幕区。"""
    return not blocking_baffles(
        baffles, seat_x, seat_z, screen_x, zone_bottom, zone_top
    )
