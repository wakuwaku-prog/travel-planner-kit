#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用高德 direction API 为每日行程填充真实路线（距离/耗时/分段）。

2026-12 修复的安全约定（改之前的行为都写在注释里，避免以后又改回去）：

  - 没有 AMAP_WEB_KEY 直接退出。旧版本不检查 Key，会发出必然失败的请求，
    然后把 `{"error": ...}` 腿和被清零的 totals 一起写回 trip JSON ——
    一次 Key 失效就能把已有路线数据抹掉。
  - **任一段失败 / 口径不明 / 站点无法定位 → 整个文件不落盘，退出码非 0。**
    旧版本无条件覆盖 legs/distanceKm/durationMin，且 total_d/total_t 只在成功时累加，
    全失败时 totals 会被写成 0.0/0。
  - 覆盖前先备份成 <file>.bak，写盘用临时文件 + os.replace，不留半写文件。
  - 交通方式优先读 dailyRoute.api（显式字段），不再靠 mode 里的中文「步行」猜。
    猜测口径会让「存数字是驾车、导出是步行」的自相矛盾继续存在，
    所以默认拒绝在猜测口径下改写数据，要改必须显式 --allow-guess。
  - 站点少于 2 个的日子不覆盖（旧版本会把它算成 0 km 0 min 写进去）。

用法：
  AMAP_WEB_KEY=xxx python scripts/amap/route_fill.py data/trips/trip-xxx.json
  python scripts/amap/route_fill.py --dry-run data/trips/trip-xxx.json     # 不发 HTTP、不落盘
  python scripts/amap/route_fill.py --suggest-api data/trips/trip-*.json   # 只读，打印建议的 api 字段
  python scripts/amap/route_fill.py --allow-guess data/trips/trip-xxx.json # 接受旧的猜测口径
"""
import argparse
import glob
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
from client import AmapError  # noqa: E402
from common import (atomic_write_json, backup, fmt_coord,  # noqa: E402
                    has_coords, load_trip, pick_api, suggest_api)

TRIP_DIR = os.path.join(client.BASE_DIR, "data", "trips")


def collect_seq(trip, day):
    """按 items 顺序取出当天有坐标的站点；返回 (seq, 无法定位的 poiId 列表)。"""
    by_id = {}
    for group in ("pois", "restaurants", "hotels"):
        for obj in trip.get(group) or []:
            if obj.get("id"):
                by_id[obj["id"]] = obj
    seq, unusable = [], []
    for item in day.get("items") or []:
        pid = item.get("poiId")
        obj = by_id.get(pid)
        if obj is None:
            unusable.append(f"{pid}(悬空引用)")
        elif not has_coords(obj):
            unusable.append(f"{pid}(缺坐标)")
        else:
            seq.append(obj)
    return seq, unusable


def fill_trip(trip, path, dry_run=False, allow_guess=False):
    """回填一个行程。返回 (每天的摘要, 阻塞问题, 警告)。

    阻塞问题非空则**不落盘**。口径缺失在非 dry-run 且未 --allow-guess 时算阻塞问题；
    dry-run 反正不写盘，所以放宽成警告，好让预览能看到「将会请求哪个 API」。
    """
    finished, problems, warnings = [], [], []
    for day in trip.get("itinerary") or []:
        route = day.setdefault("dailyRoute", {})
        label = f"Day{day.get('day')}"
        seq, unusable = collect_seq(trip, day)
        if unusable:
            problems.append(f"{label}: {len(unusable)} 个站点无法定位：{', '.join(unusable[:8])}")

        if route.get("manual"):
            # 跨海/无道路行程：保留 JSON 里人工填的 legs/汇总，不调 API
            finished.append({"day": day.get("day"), "theme": day.get("theme"),
                             "items": len(seq), "route": route, "skipped": "manual"})
            continue

        if len(seq) < 2:
            problems.append(f"{label}: 只有 {len(seq)} 个可用站点，不足以构成路线；"
                            f"拒绝覆盖（否则会被写成 0 km / 0 min）")
            continue

        try:
            api, warning = pick_api(route, allow_guess=allow_guess or dry_run)
        except ValueError as exc:
            problems.append(f"{label}: {exc}")
            continue
        if api is None:
            problems.append(f"{label}: {warning}")
            continue
        if warning:
            warnings.append(f"{label}: {warning}")

        legs, total_d, total_t = [], 0.0, 0
        for i in range(len(seq) - 1):
            a, b = seq[i], seq[i + 1]
            origin, dest = fmt_coord(a), fmt_coord(b)
            if dry_run:
                legs.append({"from": a["id"], "to": b["id"], "origin": origin, "dest": dest})
                continue
            try:
                body = client.get(f"/direction/{api}",
                                  {"origin": origin, "destination": dest,
                                   "strategy": 0, "extensions": "base"},
                                  ttl=client.TTL_DIRECTION)
            except AmapError as exc:
                problems.append(f"{label} {a['id']}->{b['id']}: {exc}")
                continue
            paths = (body.get("route") or {}).get("paths") or []
            if not paths:
                problems.append(f"{label} {a['id']}->{b['id']}: 高德返回成功但没有路径")
                continue
            route_path = paths[0]
            dist = float(route_path.get("distance", 0) or 0)
            durt = int(route_path.get("duration", 0) or 0)
            total_d += dist
            total_t += durt
            legs.append({"from": a["id"], "to": b["id"],
                         "distanceKm": round(dist / 1000, 2),
                         "durationMin": round(durt / 60, 1)})

        if dry_run:
            print(f"  [dry-run] {label} api={api} 将请求 {len(legs)} 段："
                  f"{' → '.join(leg['from'] for leg in legs)}"
                  f"{' → ' + legs[-1]['to'] if legs else ''}")
        else:
            route["legs"] = legs
            route["distanceKm"] = round(total_d / 1000, 2)
            route["durationMin"] = round(total_t / 60, 1)
            route.setdefault("api", api)
            note = route.get("note") or ""
            if "口径" not in note:
                stamp = (f"（口径：{api}；数据源：高德 direction/{api}，strategy=0，"
                         f"抓取于 {date.today().isoformat()}）")
                route["note"] = (note + stamp).strip()

        finished.append({"day": day.get("day"), "theme": day.get("theme"),
                         "items": len(seq), "route": route, "api": api})

    if problems or dry_run:
        return finished, problems, warnings

    trip["_routeFilled"] = True
    bak = backup(path)
    atomic_write_json(path, trip)
    print(f"  已备份 {os.path.basename(bak)}")
    return finished, problems, warnings


def report_suggestions(trip, path):
    """只读：打印每天建议的 dailyRoute.api。"""
    print(f"\n=== {os.path.basename(path)} ===")
    for day in trip.get("itinerary") or []:
        route = day.get("dailyRoute") or {}
        label = f"Day{day.get('day')}"
        mode = route.get("mode") or ""
        if route.get("manual"):
            print(f"  {label:6} manual=true            → 建议 api=\"manual\"  (mode={mode!r})")
            continue
        if route.get("api"):
            print(f"  {label:6} 已有 api={route['api']!r}      (mode={mode!r})")
            continue
        api, median, err = suggest_api(route)
        if err:
            print(f"  {label:6} {err}  (mode={mode!r})")
            continue
        guess_by_mode = "walking" if "步行" in mode else "driving"
        flag = "" if guess_by_mode == api else f"  ⚠ 与 mode 猜测({guess_by_mode})矛盾"
        print(f"  {label:6} 腿速中位数 {median:5.1f} km/h → 建议 api=\"{api}\"{flag}  (mode={mode!r})")


def main():
    ap = argparse.ArgumentParser(description="回填每日真实路线（距离/耗时/分段）")
    ap.add_argument("paths", nargs="*", help="trip JSON 路径；省略则处理 data/trips/trip-*.json")
    ap.add_argument("--dry-run", action="store_true", help="只打印将请求的 API 与坐标，不发 HTTP、不落盘")
    ap.add_argument("--suggest-api", action="store_true", help="只读：按已有 legs 的腿速打印建议的 dailyRoute.api")
    ap.add_argument("--allow-guess", action="store_true",
                    help="缺少 dailyRoute.api 时接受按 mode 猜的口径（会改变现有数字，慎用）")
    args = ap.parse_args()

    paths = args.paths or sorted(glob.glob(os.path.join(TRIP_DIR, "trip-*.json")))
    if not paths:
        print("没有找到任何 trip JSON", file=sys.stderr)
        raise SystemExit(1)

    if args.suggest_api:
        for path in paths:
            report_suggestions(load_trip(path), path)
        return

    if not args.dry_run:
        client.cli_require_key()

    failed_files = []
    for path in paths:
        print(f"\n=== {os.path.basename(path)} ===")
        trip = load_trip(path)
        finished, problems, warnings = fill_trip(trip, path, dry_run=args.dry_run,
                                                 allow_guess=args.allow_guess)
        for entry in finished:
            route = entry["route"]
            tag = "（manual 跳过）" if entry.get("skipped") else ""
            if args.dry_run:
                print(f"Day{entry['day']} {entry['theme']}: {entry['items']} 个站点{tag}")
            else:
                print(f"Day{entry['day']} {entry['theme']}: legs={len(route.get('legs', []))} "
                      f"dist={route.get('distanceKm')}km dur={route.get('durationMin')}min{tag}")
        for warning in warnings:
            print(f"  [warn] {warning}", file=sys.stderr)
        if problems:
            failed_files.append(path)
            print(f"  ❌ {len(problems)} 个问题，**未写入** {os.path.basename(path)}：", file=sys.stderr)
            for problem in problems:
                print(f"     - {problem}", file=sys.stderr)

    if failed_files:
        print(f"\n共 {len(failed_files)} 个文件因问题未写入：{', '.join(os.path.basename(p) for p in failed_files)}",
              file=sys.stderr)
        raise SystemExit(1)
    if args.dry_run:
        print("\n（dry-run：未发起任何 HTTP 请求，未修改任何文件）")


if __name__ == "__main__":
    main()
