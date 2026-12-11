#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为行程中每个点位反查高德 POI ID（poiId），供「收藏到高德」功能使用。

原理：官方不支持第三方直接写入个人收藏夹；官方可行路径是 URI API 打开
「地点详情页」(https://uri.amap.com/poidetail?poiid=xx)，用户在详情页点
星形「收藏」按钮手动收藏（需登录高德账号，多端同步）。

本脚本给 pois/hotels/restaurants 里带坐标的点补 poiId：
  1. 已有 poiId 的保留；
  2. 否则用 /v3/place/around 按坐标就近取一个 POI（radius 500m）；
  3. 带名称的点可额外尝试 /v3/place/text 精确匹配。

2026-12 修复：
  - 没有 AMAP_WEB_KEY 直接退出（此前不检查，会把「一个都没改」的文件照样重写一遍）。
  - **只有真的补上了 poiId 才写盘**。旧版本对 glob 到的每个 trip 文件无条件
    json.dump，一次误运行就会重排 7 个 JSON 的格式/键序，制造无意义 diff。
  - 不再静默吞异常（`except Exception: pass`）。失败会打印 [warn] 并计入失败数，
    最后以非 0 退出。
  - HTTP 走共用 client（缓存 + 退避 + 限速）。
  - 写盘用临时文件 + os.replace，并留 .bak。
"""
import argparse
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
from client import AmapError  # noqa: E402
from common import atomic_write_json, backup, has_coords, load_trip  # noqa: E402

BASE_DIR = client.BASE_DIR


def find_poi_id(name, lng, lat):
    """返回 (poiId, 错误说明)。两个来源都失败时 poiId 为 None。"""
    errors = []
    # 1) 周边搜索（按坐标取最近 POI）
    try:
        body = client.get("/place/around",
                          {"location": f"{lng},{lat}", "radius": 500, "offset": 3,
                           "extensions": "base"},
                          ttl=client.TTL_GEOCODE)
        pois = body.get("pois") or []
        if pois:
            for p in pois[:3]:
                candidate = p.get("name", "")
                if name and (name in candidate or candidate in name):
                    return p.get("id"), None
            return pois[0].get("id"), None
        errors.append("周边搜索无结果")
    except AmapError as exc:
        errors.append(f"周边搜索失败：{exc}")

    # 2) 关键词精确搜索兜底
    if name:
        try:
            body = client.get("/place/text",
                              {"keywords": name, "offset": 3, "extensions": "base"},
                              ttl=client.TTL_GEOCODE)
            pois = body.get("pois") or []
            for p in pois[:3]:
                candidate = p.get("name", "")
                if name in candidate or candidate in name:
                    return p.get("id"), None
            if pois:
                return pois[0].get("id"), None
            errors.append("关键词搜索无结果")
        except AmapError as exc:
            errors.append(f"关键词搜索失败：{exc}")

    return None, "；".join(errors) or "未找到候选 POI"


def process(path, dry_run=False):
    """返回 (补上的数量, 失败列表)。"""
    trip = load_trip(path)
    done, failures, pending = [], [], []
    for group in ("pois", "hotels", "restaurants"):
        for p in trip.get(group) or []:
            if p.get("poiId"):
                continue
            if not has_coords(p):
                failures.append(f"{group}/{p.get('id')} {p.get('name')}: 缺坐标，无法反查")
                continue
            if dry_run:
                pending.append(f"{group}/{p.get('id')} {p.get('name')}")
                continue
            pid, error = find_poi_id(p.get("name", ""), float(p["lng"]), float(p["lat"]))
            if pid:
                p["poiId"] = pid
                done.append((group, p.get("name"), pid))
            else:
                failures.append(f"{group}/{p.get('id')} {p.get('name')}: {error}")

    if dry_run:
        print(f"{os.path.basename(path)}: 待反查 {len(pending)} 个，缺坐标 {len(failures)} 个")
        for item in pending:
            print(f"   [待反查] {item}")
        return 0, failures

    print(f"{os.path.basename(path)}: 回填 poiId {len(done)} 个")
    for group, name, pid in done[:8]:
        print(f"   [{group}] {name} -> {pid}")
    for failure in failures:
        print(f"   [warn] {failure}", file=sys.stderr)

    if done:
        bak = backup(path)
        atomic_write_json(path, trip)
        print(f"   已写回（备份 {os.path.basename(bak)}）")
    else:
        print("   无改动，未写盘")
    return len(done), failures


def main():
    ap = argparse.ArgumentParser(description="反查并回填高德 poiId")
    ap.add_argument("paths", nargs="*", help="trip JSON 路径或 glob；省略则处理 data/trips/trip-*.json")
    ap.add_argument("--dry-run", action="store_true", help="不发 HTTP、不落盘，只列出待反查项")
    args = ap.parse_args()

    targets = args.paths or [os.path.join(BASE_DIR, "data", "trips", "trip-*.json")]
    files = []
    for target in targets:
        if "*" in target or "?" in target:
            files.extend(sorted(glob.glob(target)))
        else:
            files.append(target)
    if not files:
        print("没有找到任何 trip JSON", file=sys.stderr)
        raise SystemExit(1)

    if not args.dry_run:
        client.cli_require_key()

    total_done, all_failures = 0, []
    for path in files:
        done, failures = process(path, dry_run=args.dry_run)
        total_done += done
        all_failures.extend(f"{os.path.basename(path)}: {f}" for f in failures)

    if args.dry_run:
        print("\n（dry-run：未发起任何 HTTP 请求，未修改任何文件）")
        return
    print(f"\n共回填 {total_done} 个 poiId")
    if all_failures:
        print(f"共 {len(all_failures)} 个实体未能回填：", file=sys.stderr)
        for failure in all_failures:
            print(f"   - {failure}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
