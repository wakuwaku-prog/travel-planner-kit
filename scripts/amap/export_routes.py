#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把行程导出为可导入高德地图/旅行软件的路线文件。

产出（写入 data/export/ 与 site/export/）：
  1. trip-<slug>.kml  —— 高德地图 App「收藏→导入」/ Google 地球 / 两步路等可导入
  2. trip-<slug>.gpx  —— 通用轨迹格式（两步路/六只脚/运动 App）
  3. trip-<slug>.routes.json —— 每日路线分段缓存（当前仓库里没有任何代码读它，
     纯粹是给外部工具/人工查看用的下载物）

2026-12 修复：

  - 没有 AMAP_WEB_KEY 直接退出。旧版本不检查 Key，API 全挂时会产出「只有航点、
    没有路线」的 KML/GPX，退出码 0，然后被 deploy-site.sh 推上线。
  - 任一段拿不到 polyline → 该行程**不写任何文件**，退出码非 0
    （`--allow-partial` 显式放行）。
  - 每天的路线按**腿**分段输出（KML 多个 LineString、GPX 多个 trkseg）。
    旧版本把各腿首尾拼成一条线，中间某腿失败时会静默画出一条直线跳变。
  - 单日行程不再额外生成内容完全相同的 `-day1` 副本（旧版 6 个文件约 176 KB 纯冗余）。
  - 交通方式优先读 dailyRoute.api，不再靠 mode 里的中文「步行」猜；
    缺字段时默认拒绝导出（`--allow-guess` 放行）。
  - 导出前校验 polyline 实测长度与 dailyRoute.distanceKm 的偏差，超过 10% 报警
    （`--strict` 升级为错误）。这条正是为了锁住「存数字是驾车、导出是步行」那类矛盾。
  - 写盘全部走临时文件 + os.replace，不再一次写 6 个文件留「一半新一半旧」。
  - 坐标统一写成数字（旧版把原始值直接写进去，6/7 行程是字符串，下游 toFixed 会抛）。
  - KML/GPX 里写明坐标系是 GCJ-02（KML 规范默认 WGS84，不声明会有系统偏移）。

说明：
  - 坐标来自高德（GCJ-02）：导入高德系 App 无偏移；导入 Google 地球等 WGS84 系会偏移。
  - KML/GPX 只表达"路线图/标记"，高德官方不支持把行程直接写入对手方收藏。
"""
import argparse
import glob
import json
import os
import sys
import xml.sax.saxutils as sax

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
from client import AmapError  # noqa: E402
from common import (atomic_write_text, fmt_coord, has_coords, haversine_km,  # noqa: E402
                    load_trip, pick_api, polyline_length_km)

BASE_DIR = client.BASE_DIR
TRIP_DIR = os.path.join(BASE_DIR, "data", "trips")
EXPORT_DIR = os.path.join(BASE_DIR, "data", "export")
SITE_EXPORT_DIR = os.path.join(BASE_DIR, "site", "export")

CRS_NOTE = "坐标：GCJ-02（高德系）。导入 WGS84 系设备/软件前请先做坐标转换，否则会有偏移。"
LENGTH_WARN_RATIO = 0.10


def esc(s):
    return sax.escape(str(s or ""))


def get_polyline(api, a, b):
    """返回 (points, origin, dest, error)。失败时 points 为 None。"""
    origin, dest = fmt_coord(a), fmt_coord(b)
    try:
        body = client.get(f"/direction/{api}",
                          {"origin": origin, "destination": dest,
                           "strategy": 0, "extensions": "all"},
                          ttl=client.TTL_DIRECTION, timeout=25)
    except AmapError as exc:
        return None, origin, dest, str(exc)
    paths = (body.get("route") or {}).get("paths") or []
    if not paths:
        return None, origin, dest, "高德返回成功但没有路径"
    points = []
    for step in paths[0].get("steps", []) or []:
        for chunk in (step.get("polyline") or "").split(";"):
            if not chunk:
                continue
            parts = chunk.split(",")
            if len(parts) < 2:
                continue
            points.append([float(parts[0]), float(parts[1])])
    if len(points) < 2:
        return None, origin, dest, "路径点数不足 2 个"
    return points, origin, dest, None


def build(trip, allow_guess=False):
    """把一个行程转成 routes 结构。返回 (routes, errors, warnings)。"""
    by_id = {}
    for group in ("pois", "restaurants", "hotels"):
        for obj in trip.get(group) or []:
            if obj.get("id"):
                by_id[obj["id"]] = obj
    meta = trip.get("meta") or {}
    destination = meta.get("destination")
    if not destination:
        raise ValueError("meta.destination 缺失")
    slug = f"trip-{meta.get('slug') or destination}"

    days, errors, warnings = [], [], []
    for day in trip.get("itinerary") or []:
        label = f"Day{day.get('day')}"
        route_cfg = day.get("dailyRoute") or {}
        seq = []
        for item in day.get("items") or []:
            obj = by_id.get(item.get("poiId"))
            if obj is not None and has_coords(obj):
                seq.append(obj)
        if len(seq) < 2:
            errors.append(f"{label}: 只有 {len(seq)} 个可用站点，无法生成路线")
            continue

        manual = bool(route_cfg.get("manual"))
        api = None
        if not manual:
            try:
                api, warning = pick_api(route_cfg, allow_guess=allow_guess)
            except ValueError as exc:
                errors.append(f"{label}: {exc}")
                continue
            if warning:
                (warnings if allow_guess else errors).append(f"{label}: {warning}")
            if api is None:
                continue

        legs = []
        for i in range(len(seq) - 1):
            a, b = seq[i], seq[i + 1]
            origin, dest = fmt_coord(a), fmt_coord(b)
            degraded = False
            if manual:
                points = None
                # 同岛短腿：尝试真实步行路径；跨海长腿退化成两点直线
                if haversine_km(a["lng"], a["lat"], b["lng"], b["lat"]) <= 4.0:
                    points, origin, dest, err = get_polyline("walking", a, b)
                    if err:
                        warnings.append(f"{label} {a['id']}->{b['id']}: manual 短腿步行失败（{err}），退化为直线")
                if not points:
                    points = [[float(a["lng"]), float(a["lat"])], [float(b["lng"]), float(b["lat"])]]
                    degraded = True
            else:
                points, origin, dest, err = get_polyline(api, a, b)
                if err:
                    errors.append(f"{label} {a['id']}->{b['id']}: {err}")
                    continue
            legs.append({"from": a["name"], "to": b["name"], "api": api or "manual",
                         "polyline": points, "origin": origin, "dest": dest,
                         "degraded": degraded})

        measured = sum(polyline_length_km(leg["polyline"]) for leg in legs)
        declared = route_cfg.get("distanceKm")
        if declared and not manual and measured > 0:
            try:
                declared = float(declared)
            except (TypeError, ValueError):
                declared = None
            if declared:
                ratio = abs(measured - declared) / declared
                if ratio > LENGTH_WARN_RATIO:
                    warnings.append(
                        f"{label}: 导出 polyline 实测 {measured:.2f} km 与 "
                        f"dailyRoute.distanceKm {declared:.2f} km 偏差 {ratio * 100:.1f}%"
                        f"（口径 api={api}）")

        days.append({
            "day": day.get("day"), "date": day.get("date"), "theme": day.get("theme"),
            "mode": route_cfg.get("mode"), "api": api or "manual", "manual": manual,
            "points": [{"name": p.get("name"), "lng": float(p["lng"]), "lat": float(p["lat"]),
                        "desc": p.get("notes", "")} for p in seq],
            "legs": legs,
            "measuredKm": round(measured, 2),
        })

    routes = {"slug": slug, "destination": destination, "crs": "GCJ-02", "days": days}
    return routes, errors, warnings


def to_kml(routes):
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<kml xmlns="http://www.opengis.net/kml/2.2">',
             f"<Document><name>{esc(routes['destination'])} 行程路线图</name>",
             f"<description>{esc(CRS_NOTE)}</description>"]
    for d in routes["days"]:
        day_name = f"Day{d['day']} {esc(d.get('theme', ''))} ({esc(d.get('date', ''))})"
        parts.append(f"<Folder><name>{day_name}</name>")
        for p in d["points"]:
            parts.append(
                f"<Placemark><name>{esc(p['name'])}</name><description>{esc(p.get('desc', ''))}</description>"
                f"<Point><coordinates>{p['lng']},{p['lat']},0</coordinates></Point></Placemark>")
        for idx, leg in enumerate(d["legs"], 1):
            if len(leg["polyline"]) < 2:
                continue
            coords = " ".join(f"{pt[0]},{pt[1]},0" for pt in leg["polyline"])
            note = "（直线退化）" if leg.get("degraded") else ""
            parts.append(
                f"<Placemark><name>{day_name} 路段{idx}：{esc(leg['from'])} → {esc(leg['to'])}{note}</name>"
                f"<LineString><tessellate>1</tessellate>"
                f"<coordinates>{coords}</coordinates></LineString></Placemark>")
        parts.append("</Folder>")
    parts.append("</Document></kml>")
    return "\n".join(parts)


def to_gpx(routes):
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<gpx version="1.1" creator="travel-planner" xmlns="http://www.topografix.com/GPX/1/1">',
             f"<metadata><name>{esc(routes['destination'])} 行程路线图</name>"
             f"<desc>{esc(CRS_NOTE)}</desc></metadata>"]
    for d in routes["days"]:
        for p in d["points"]:
            parts.append(f"<wpt lat=\"{p['lat']}\" lon=\"{p['lng']}\">"
                         f"<name>{esc(p['name'])}</name><desc>{esc(p.get('desc', ''))}</desc></wpt>")
        for idx, leg in enumerate(d["legs"], 1):
            if len(leg["polyline"]) < 2:
                continue
            note = "（直线退化）" if leg.get("degraded") else ""
            parts.append(f"<trk><name>Day{d['day']} 路段{idx}：{esc(leg['from'])} → {esc(leg['to'])}{note}</name><trkseg>")
            for pt in leg["polyline"]:
                parts.append(f"<trkpt lat=\"{pt[1]}\" lon=\"{pt[0]}\"></trkpt>")
            parts.append("</trkseg></trk>")
    parts.append("</gpx>")
    return "\n".join(parts)


def write_all(slug, kml, gpx, routes):
    payload = json.dumps(routes, ensure_ascii=False, indent=1)
    for directory in (EXPORT_DIR, SITE_EXPORT_DIR):
        os.makedirs(directory, exist_ok=True)
        atomic_write_text(os.path.join(directory, f"{slug}.kml"), kml)
        atomic_write_text(os.path.join(directory, f"{slug}.gpx"), gpx)
        atomic_write_text(os.path.join(directory, f"{slug}.routes.json"), payload)


def main():
    ap = argparse.ArgumentParser(description="导出 KML/GPX/routes.json")
    ap.add_argument("paths", nargs="*", help="trip JSON 路径；省略则处理 data/trips/trip-*.json")
    ap.add_argument("--allow-partial", action="store_true",
                    help="允许在部分腿失败时仍然写出文件（默认整份不写并以非 0 退出）")
    ap.add_argument("--allow-guess", action="store_true",
                    help="缺少 dailyRoute.api 时接受按 mode 猜的口径")
    ap.add_argument("--strict", action="store_true",
                    help="把 polyline 长度与 distanceKm 偏差 >10% 从警告升级为错误")
    args = ap.parse_args()

    paths = args.paths or sorted(glob.glob(os.path.join(TRIP_DIR, "trip-*.json")))
    if not paths:
        print("没有找到任何 trip JSON", file=sys.stderr)
        raise SystemExit(1)

    client.cli_require_key()

    failed = []
    for path in paths:
        name = os.path.basename(path)
        trip = load_trip(path)
        try:
            routes, errors, warnings = build(trip, allow_guess=args.allow_guess)
        except ValueError as exc:
            print(f"❌ {name}: {exc}", file=sys.stderr)
            failed.append(name)
            continue
        if args.strict:
            errors.extend(warnings)
            warnings = []
        for warning in warnings:
            print(f"  [warn] {warning}", file=sys.stderr)
        if errors and not args.allow_partial:
            print(f"❌ {name}: {len(errors)} 个错误，**未写出任何文件**：", file=sys.stderr)
            for error in errors:
                print(f"     - {error}", file=sys.stderr)
            failed.append(name)
            continue
        if errors:
            print(f"⚠️  {name}: {len(errors)} 个错误（--allow-partial 已放行）", file=sys.stderr)
            for error in errors:
                print(f"     - {error}", file=sys.stderr)

        write_all(routes["slug"], to_kml(routes), to_gpx(routes), routes)
        # 分日文件：单日行程的整程文件与 -day1 完全相同，不再生成冗余副本
        if len(routes["days"]) > 1:
            for d in routes["days"]:
                sub = {"slug": f"{routes['slug']}-day{d['day']}",
                       "destination": routes["destination"], "crs": "GCJ-02", "days": [d]}
                write_all(sub["slug"], to_kml(sub), to_gpx(sub), sub)
        points = sum(len(d["points"]) for d in routes["days"])
        print(f"✅ {routes['slug']}: {len(routes['days'])} 天 / {points} 点 → KML+GPX+routes.json"
              f"{'（含分日）' if len(routes['days']) > 1 else '（单日，不生成 -day1 副本）'}")

    if failed:
        print(f"\n共 {len(failed)} 个文件未导出：{', '.join(failed)}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
