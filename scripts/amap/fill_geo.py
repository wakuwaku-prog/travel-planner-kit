#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为 trip JSON 中的 pois/hotels/restaurants 回填高德坐标/POI ID/地址，并拉取天气预报。

坐标一律来自高德（GCJ-02），不信任 LLM 生成的坐标。
- 有 geoQuery 的走 /v3/place/text（citylimit），命中即写入 lng/lat/poiId/address
- 失败则用 geoFallback 再试一次，仍失败再用 /v3/geocode/geo 兜底（此时无 poiId）
- 天气 /v3/weather/weatherInfo extensions=all 写回 tips.weather.advice

2026-12 修复：
  - 「已有坐标」的判据从 `str(obj.get("lng", "")).strip()` 改成 common.has_coords()。
    旧判据对 JSON null 求值成 "None"、对数值 0 求值成 "0.0"，两者都非空，
    会被当成「已填」而**永久跳过**，这类实体再也无法自动回填。
  - poiId 只在原值为空时写入，不再无条件覆盖人工修正过的 poiId（--force-poiid 可覆盖）。
  - tips.weather 缺失时不再 KeyError。
  - HTTP 走共用 client（缓存 + 退避 + 限速），同一 geoQuery 不会重复发请求。
  - 只有真的有改动才写盘（避免一次误运行重排 7 个 JSON 的格式制造无意义 diff）。
  - 仍有实体缺坐标时以非 0 退出，并**不**写 `_geoFilled`（避免「看起来填过了」）。

用法：AMAP_WEB_KEY=xxx python scripts/amap/fill_geo.py data/trips/trip-nanjing-2026-10-02.json
     python scripts/amap/fill_geo.py --dry-run data/trips/trip-xxx.json
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import client  # noqa: E402
from client import AmapError  # noqa: E402
from common import atomic_write_json, backup, has_coords, load_trip  # noqa: E402

# 目的地 citycode / adcode 用环境变量注入（默认南京 025 / 320100，保持历史行为）
CITY = os.environ.get("AMAP_CITY_CODE", "025")
ADCODE = os.environ.get("AMAP_ADCODE", "320100")


def place_text(keyword, city=None, citylimit=True):
    params = {"keywords": keyword, "city": city or CITY, "offset": 3}
    if citylimit:
        params["citylimit"] = "true"
    body = client.get("/place/text", params, ttl=client.TTL_GEOCODE)
    if body.get("status") == "1" and body.get("pois"):
        p = body["pois"][0]
        return {"lng": p["location"].split(",")[0], "lat": p["location"].split(",")[1],
                "poiId": p.get("id", ""),
                "address": p.get("address", "") or (p.get("pname", "") + p.get("cityname", ""))}
    return None


def geocode(address, city=None):
    body = client.get("/geocode/geo", {"address": address, "city": city or CITY},
                      ttl=client.TTL_GEOCODE)
    if body.get("status") == "1" and body.get("geocodes"):
        loc = body["geocodes"][0]["location"]
        return {"lng": loc.split(",")[0], "lat": loc.split(",")[1], "poiId": "", "address": ""}
    return None


def fill_one(obj, force_poiid=False):
    """回填一个实体。返回 (说明, 是否改动)。"""
    if has_coords(obj):
        return "已有坐标，跳过", False

    changed = False
    city = obj.get("geoCity") or CITY  # 个别点跨市，用 geoCity 覆盖
    for keyword in (obj.get("geoQuery"), obj.get("geoFallback")):
        if not keyword:
            continue
        try:
            hit = place_text(keyword, city=city)
            if not hit:  # citylimit 过滤太脏时，去掉 citylimit 全国重试一次
                hit = place_text(keyword, city=city, citylimit=False)
        except AmapError as exc:
            return f"!! 查询失败：{exc}", False
        if hit:
            obj["lng"], obj["lat"] = hit["lng"], hit["lat"]
            changed = True
            if hit["poiId"] and (force_poiid or not obj.get("poiId")):
                obj["poiId"] = hit["poiId"]
            if hit["address"] and not obj.get("address"):
                obj["address"] = hit["address"]
            return f"命中: {keyword} -> ({hit['lng']},{hit['lat']})", changed

    if obj.get("address"):
        try:
            hit = geocode(obj["address"], city=city)
        except AmapError as exc:
            return f"!! 地理编码失败：{exc}", False
        if hit:
            obj["lng"], obj["lat"] = hit["lng"], hit["lat"]
            return f"地理编码兜底: {obj['address']} -> ({hit['lng']},{hit['lat']})", True

    return "!! 未命中，需人工处理", False


def fill_weather(trip):
    """写回 tips.weather。返回 (说明, 是否改动)。"""
    try:
        body = client.get("/weather/weatherInfo", {"city": ADCODE, "extensions": "all"},
                          ttl=client.TTL_WEATHER)
    except AmapError as exc:
        return f"天气查询失败: {exc}", False
    if body.get("status") != "1" or not body.get("forecasts"):
        return "天气查询失败: " + str(body.get("info", "")), False

    casts = body["forecasts"][0].get("casts", []) or []
    lines = [f"{c['date']} {c['dayweather']}转{c['nightweather']} {c['daytemp']}~{c['nighttemp']}°C"
             for c in casts]
    advice = ("高德实时预报：" + "；".join(lines) + "。" +
              os.environ.get("AMAP_WEATHER_TIP",
                             "早晚温差大注意添衣；出发前1天再刷新一次预报，返程日天气以临近预报为准。"))
    tips = trip.setdefault("tips", {})
    weather = tips.setdefault("weather", {})
    before = json.dumps(weather, ensure_ascii=False, sort_keys=True)
    weather["advice"] = advice
    if lines:
        weather["season"] = "10月初初秋（高德实况预报）"
        try:
            weather["high"] = max(int(c["daytemp"]) for c in casts)
            weather["low"] = min(int(c["nighttemp"]) for c in casts)
        except (KeyError, TypeError, ValueError):
            pass
    after = json.dumps(weather, ensure_ascii=False, sort_keys=True)
    return "天气已回填: " + "；".join(lines), before != after


def main():
    ap = argparse.ArgumentParser(description="回填坐标/POI ID/地址与天气")
    ap.add_argument("path", help="trip JSON 路径")
    ap.add_argument("--dry-run", action="store_true", help="不发 HTTP、不落盘，只列出待回填项")
    ap.add_argument("--force-poiid", action="store_true", help="允许覆盖已有 poiId（默认只在为空时写）")
    args = ap.parse_args()

    path = args.path
    trip = load_trip(path)

    if args.dry_run:
        pending = 0
        for group in ("pois", "hotels", "restaurants"):
            for obj in trip.get(group) or []:
                if not has_coords(obj):
                    pending += 1
                    print(f"[待回填] {group}/{obj.get('id')} {obj.get('name')}: "
                          f"geoQuery={obj.get('geoQuery')!r} geoFallback={obj.get('geoFallback')!r}")
        print(f"\n共 {pending} 个实体缺坐标（dry-run：未发起任何 HTTP 请求，未修改文件）")
        return

    client.cli_require_key()

    changed = False
    missing = []
    for group in ("pois", "hotels", "restaurants"):
        for obj in trip.get(group) or []:
            message, did_change = fill_one(obj, force_poiid=args.force_poiid)
            changed = changed or did_change
            print(f"[{group}] {obj.get('id')} {obj.get('name')}: {message}")
            if not has_coords(obj):
                missing.append(f"{group}/{obj.get('id')} {obj.get('name')}")

    weather_message, weather_changed = fill_weather(trip)
    changed = changed or weather_changed
    print("weather:", weather_message)

    if not missing:
        trip["_geoFilled"] = True
    else:
        print(f"\n⚠️  仍有 {len(missing)} 个实体缺坐标，不写 _geoFilled：", file=sys.stderr)
        for item in missing:
            print(f"     - {item}", file=sys.stderr)

    if not changed:
        print("无改动，未写盘")
    else:
        bak = backup(path)
        atomic_write_json(path, trip)
        print(f"已写回 {path}（备份 {os.path.basename(bak)}）")

    if missing:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
