#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""amap 脚本共用的非 HTTP 工具：口径判定、坐标校验、距离计算、原子写盘。

单独放一个模块是为了让 route_fill.py 和 export_routes.py 用**同一套**口径判定 ——
它们此前各自用 `"步行" in mode` 猜交通方式，导致同一份数据存数字时是驾车、
导出时是步行（南京 D2 的 KML 画的是 18.2 km 步行轨迹，JSON 却声称 36.0 km）。
"""
import json
import math
import os
import shutil

VALID_APIS = ("driving", "walking", "transit", "manual")

# 判定「这段路是不是步行」用的腿速阈值（km/h）。
# 实测各行程腿速中位数：步行日 4.1 km/h，驾车日 17.9~37.4 km/h，中间没有重叠。
WALKING_SPEED_MAX_KMH = 8.0


def has_coords(obj):
    """坐标是否可用。

    旧 fill_geo.py 用 `str(obj.get("lng", "")).strip()` 判「已有坐标」，
    而 JSON null 求值成 "None"（非空）、数值 0 求值成 "0.0"（非空），
    两者都会被误判成「已填」而永久跳过。这里显式排除 None / 空串 / 0 / 不可解析。
    """
    for key in ("lng", "lat"):
        value = obj.get(key)
        if value is None or isinstance(value, bool):
            return False
        if isinstance(value, str) and not value.strip():
            return False
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        if number == 0.0:
            return False
    return True


def fmt_coord(obj):
    """把一个实体格式化成高德要的 "lng,lat"（6 位小数）。"""
    return f"{float(obj['lng']):.6f},{float(obj['lat']):.6f}"


def pick_api(route, allow_guess=False):
    """决定某天用哪个高德 direction 端点，返回 (api, warning)。

    优先读 dailyRoute.api（显式字段）。没有时退回按 mode 里的中文「步行」猜，
    并返回一条警告 —— 调用方默认应当**拒绝**在猜测口径下改写数据
    （这正是 4 天「重跑即改数」的成因），除非显式传 allow_guess=True。
    """
    explicit = (route.get("api") or "").strip().lower()
    if explicit:
        if explicit not in VALID_APIS:
            raise ValueError(
                f"dailyRoute.api={explicit!r} 不合法，可选 {'/'.join(VALID_APIS)}")
        return explicit, None

    mode = route.get("mode") or ""
    guessed = "walking" if "步行" in mode else "driving"
    warning = (
        f"dailyRoute 缺少显式 api 字段，按 mode={mode!r} 猜成 {guessed}。"
        f"请给 dailyRoute 补 api 字段（{'/'.join(VALID_APIS)}）以消除口径歧义，"
        f"或用 --allow-guess 明确接受猜测口径。"
    )
    if not allow_guess:
        return None, warning
    return guessed, warning


def suggest_api(route):
    """只读：根据已有 legs 的腿速中位数猜口径，用于 --suggest-api。"""
    legs = [leg for leg in (route.get("legs") or []) if "error" not in leg]
    speeds = []
    for leg in legs:
        try:
            km = float(leg.get("distanceKm", 0))
            minutes = float(leg.get("durationMin", 0))
        except (TypeError, ValueError):
            continue
        if km > 0 and minutes > 0:
            speeds.append(km / (minutes / 60.0))
    if not speeds:
        return None, None, "没有可用的 legs，无法推断"
    speeds.sort()
    median = speeds[len(speeds) // 2]
    api = "walking" if median <= WALKING_SPEED_MAX_KMH else "driving"
    return api, median, None


def haversine_km(lng1, lat1, lng2, lat2):
    """两点球面距离（km）。"""
    lon1, la1, lon2, la2 = map(math.radians, [float(lng1), float(lat1), float(lng2), float(lat2)])
    h = (math.sin((la2 - la1) / 2) ** 2
         + math.cos(la1) * math.cos(la2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * math.asin(math.sqrt(h)) * 6371.0


def polyline_length_km(points):
    """[[lng, lat], ...] 累加长度（km）。"""
    total = 0.0
    for i in range(len(points) - 1):
        total += haversine_km(points[i][0], points[i][1], points[i + 1][0], points[i + 1][1])
    return total


def load_trip(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def backup(path):
    """覆盖前留一份 <path>.bak，返回备份路径。"""
    target = f"{path}.bak"
    shutil.copy2(path, target)
    return target


def atomic_write_text(path, content):
    """先写临时文件再 os.replace，避免中途失败留下半写文件。"""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    os.replace(tmp, path)


def atomic_write_json(path, obj, indent=1):
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=indent))
