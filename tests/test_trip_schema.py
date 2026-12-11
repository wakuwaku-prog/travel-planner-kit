#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""trip-*.json 本地数据校验器（零依赖 / 零网络 / 只读）。

用法：
    python -m unittest discover -s tests -v     # CI 入口：ERROR 必须为 0
    python tests/test_trip_schema.py            # 打印完整 ERROR/WARN 清单
    python tests/test_trip_schema.py --all      # 同上，但每类打印全部条目

设计要点
--------
* 只用 Python 标准库（unittest / json / glob / math / os / re / sys / collections）。
  项目没有 requirements.txt / pyproject.toml，不能假设装了 pytest / jsonschema / pydantic。
* 零网络、零写盘：只读 data/trips/trip-*.json 与 data/export/trip-*.routes.json。
* 路径一律由 ``__file__`` 推导，不硬编码绝对路径（CI 是 Linux）。
* 两级严重程度：
    - ERROR：结构性破坏，CI 必须失败。当前实测必须为 0 条。
    - WARN ：数据质量 / 语义问题，打印清单但不失败。
    - INFO ：与 WARN 同在 ``warnings`` 列表里，用 ``level`` 字段区分，仅供人看。
  ``validate_trip(path)`` 始终返回 ``(errors, warnings)`` 两个列表。

规则与文档行号对应关系见各规则注释与 RULE_DOC。
"""
import glob
import json
import math
import os
import re
import sys
import unittest
from collections import namedtuple

# --------------------------------------------------------------------------- #
# 路径（全部由 __file__ 推导）
# --------------------------------------------------------------------------- #
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRIP_DIR = os.path.join(ROOT, "data", "trips")
EXPORT_DIR = os.path.join(ROOT, "data", "export")
SCRIPTS_DIR = os.path.join(ROOT, "scripts")

# --------------------------------------------------------------------------- #
# 契约常量（对照 docs/schema.md / SKILL.md）
# --------------------------------------------------------------------------- #
# docs/schema.md:5-53 —— 顶层 8 个字段
TOP_LEVEL_FIELDS = (
    "meta", "sources", "pois", "hotels", "restaurants",
    "experiences", "itinerary", "tips",
)
# docs/schema.md:7-20 —— meta 的 12 个必填字段
META_REQUIRED_FIELDS = (
    "destination", "slug", "dates", "days", "departureCity", "travelers",
    "budget", "preferences", "pace", "sources", "generatedAt", "status",
)
# docs/schema.md:27-36 —— 带坐标的三个实体段
ENTITY_SECTIONS = ("pois", "hotels", "restaurants")
# docs/schema.md:17 —— meta.sources 只定义了这两个键
SCHEMA_META_SOURCES_KEYS = ("videos", "posts")
# docs/schema.md:42 —— dailyRoute 只记录了这四个键
SCHEMA_DAILYROUTE_KEYS = ("mode", "distanceKm", "durationMin", "note")

# 阈值
# polyline 长度 vs dailyRoute.distanceKm 的告警阈值。
# 选 10% 的理由：正常天（路线口径一致）实测偏差 ≤ ±2%（GCJ-02 坐标取整 + 高德 polyline
# 抽稀带来的抖动），而口径错配（trip legs 由驾车 API 算、导出 polyline 由步行 API 算）
# 实测落在 −11% ~ −50%。10% 正好把两组分开；南京 D1 的 −9.05% 恰好在阈值下，
# 属于边界观察，不告警但会在报告附录「polyline 偏差全表」里列出。
POLYLINE_DEV_WARN = 0.10
# legs 之和 vs distanceKm/durationMin 的容差（1%）
LEGS_SUM_TOLERANCE = 0.01
# 步行 API 的合理速度上限（km/h）。步行 API 正常返回 3~6 km/h，超过 8 说明该腿
# 根本不是步行 API 算出来的（scripts/amap/route_fill.py:43 按 mode 字符串选 API）。
WALK_SPEED_MAX_KMH = 8.0
# 纯步行天里，单条腿直线距离超过该值即视为「可疑跨海 / 超长步行腿」
CROSS_SEA_LEG_KM = 5.0
# SKILL.md:20-21 —— 调研阶段平台下限（实测 sources[] 口径）
QUOTA_SKILL = {"xiaohongshu": 20, "bilibili": 10}
# docs/schema.md:63 —— 另一套口径（meta.sources 声称值）
QUOTA_SCHEMA = {"videos": 10, "posts": 20}

# 结构化结论：不要只用字符串，方便以后接 CI 注释 / PR 行内评论
Finding = namedtuple("Finding", "rule level file path message")

RULE_DOC = {
    "E1_top_level_fields": "顶层 8 个字段齐全（docs/schema.md:5-53）",
    "E2_meta_required": "meta 12 个必填字段齐全（docs/schema.md:7-20）",
    "E3_item_ref": "itinerary.items[].poiId 可在 pois/hotels/restaurants 解析（docs/schema.md:41,58）",
    "E4_day_consistency": "len(dates)==days==len(itinerary)、day 连续、date 对齐（docs/schema.md:10-11,40）",
    "E5_coords": "实体 lng/lat 存在且 float() 可解析（docs/schema.md:29,33,36）",
    "E6_source_id": "sources[] 每条都有 id 且不重复（docs/schema.md:21-26）",
    "E7_json_parse": "JSON 可解析（坏文件要报出来，而不是让整个测试崩）",
    "W01_dangling_source_id": "sourceIds 引用了不存在的 sources.id（docs/schema.md:58）",
    "W02_unchecked_in_itinerary": "checked:false 的备选点出现在 itinerary.items（docs/schema.md:60-61）",
    "W03_meta_sources_count": "meta.sources 声称数量与 sources[] 按 platform 实测不一致（docs/schema.md:17,63）",
    "W04_missing_poi_id": "实体缺高德 poiId（docs/schema.md:62：/geocode/geo 兜底时无 poiId）",
    "W05_coord_type": "坐标是字符串而非数字（docs/schema.md:29,33,36 示例用数字）",
    "W06_polyline_deviation": "导出 polyline 长度与 dailyRoute.distanceKm 偏差 >10%（docs/schema.md:42）",
    "W06_export_missing": "data/export/trip-<slug>.routes.json 缺失或缺天，无法校验 polyline",
    "W07_cross_sea_walk_leg": "非 manual 的纯步行天里某条腿直线距离 >5km（跨海/需轮渡）",
    "W08_legs_sum": "dailyRoute.legs 之和与 distanceKm/durationMin 不符（容差 1%）",
    "W09_meta_sources_undefined_key": "meta.sources 出现 docs/schema.md:17 未定义的键",
    "W10_dailyroute_undefined_key": "dailyRoute 出现 docs/schema.md:42 未记录的键",
    "W11_dead_polylines": "dailyRoute.polylines 是死字段（空数组 + 生产脚本 0 引用）",
    "W12_research_quota": "调研达标率：SKILL.md:20-21 口径未达标",
    "W13_walk_leg_speed": "mode 声称步行但腿速度超过步行上限（legs 并非步行 API 产出）",
    "R01_doc_quota_conflict": "SKILL.md:20-21 与 docs/schema.md:63 两份文档的达标口径不一致",
    "R02_cross_trip_duplicate": "跨行程重复实体（信息性，ROI 低）",
}


# --------------------------------------------------------------------------- #
# 几何工具
# --------------------------------------------------------------------------- #
def haversine_km(lng1, lat1, lng2, lat2):
    """球面大圆距离（km）。与 scripts/amap/export_routes.py:36-41 同口径。"""
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(math.sqrt(a))


def polyline_length_km(points):
    """[[lng, lat], ...] 逐段 haversine 累加（km）。"""
    total = 0.0
    for i in range(1, len(points)):
        a, b = points[i - 1], points[i]
        try:
            total += haversine_km(float(a[0]), float(a[1]), float(b[0]), float(b[1]))
        except (TypeError, ValueError, IndexError):
            continue
    return total


def _to_float(value):
    """能转 float 就返回，否则 None（不抛异常）。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- #
# 加载（一次 IO，供 setUpModule / main 共用）
# --------------------------------------------------------------------------- #
def _read_json(path):
    """返回 (data, error_message_or_None)。"""
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), None
    except (OSError, ValueError) as exc:  # 坏文件不能炸掉整个测试
        return None, "%s: %s" % (type(exc).__name__, exc)


def load_trips():
    """{path: (data, err)}；data/trips/trip-*.json（不递归 archive/）。"""
    out = {}
    for path in sorted(glob.glob(os.path.join(TRIP_DIR, "trip-*.json"))):
        out[path] = _read_json(path)
    return out


def load_exports():
    """{文件名: routes}；只收整行程导出，跳过 export_routes.py:148-151 产出的分日文件。"""
    out = {}
    for path in sorted(glob.glob(os.path.join(EXPORT_DIR, "trip-*.routes.json"))):
        base = os.path.basename(path)
        if re.search(r"-day\d+\.routes\.json$", base):
            continue
        data, err = _read_json(path)
        if err is None and isinstance(data, dict):
            out[base] = data
    return out


_FIXTURE = {}


def _fixture():
    """7 个 trip JSON + 导出物只读一次，避免重复 IO。"""
    if not _FIXTURE:
        _FIXTURE["trips"] = load_trips()
        _FIXTURE["exports"] = load_exports()
    return _FIXTURE["trips"], _FIXTURE["exports"]


def setUpModule():
    _fixture()


_REF_CACHE = {}


def script_refs(token):
    """统计 scripts/ 下对某字段名的引用次数，返回 (生产脚本, legacy 脚本)。

    用于「死字段」判定：production = scripts/build_site.py + scripts/amap/*.py，
    legacy = scripts/legacy/*.py（一次性脚本，仅作模板写入）。
    """
    if token in _REF_CACHE:
        return _REF_CACHE[token]
    prod = legacy = 0
    prod_files = [os.path.join(SCRIPTS_DIR, "build_site.py")]
    prod_files += glob.glob(os.path.join(SCRIPTS_DIR, "amap", "*.py"))
    legacy_files = glob.glob(os.path.join(SCRIPTS_DIR, "legacy", "*.py"))
    for group, files in (("prod", prod_files), ("legacy", legacy_files)):
        for path in files:
            try:
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
            except OSError:
                continue
            hits = text.count(token)
            if group == "prod":
                prod += hits
            else:
                legacy += hits
    _REF_CACHE[token] = (prod, legacy)
    return prod, legacy


# --------------------------------------------------------------------------- #
# 行程内部索引
# --------------------------------------------------------------------------- #
def _entity_index(trip):
    """{实体 id: (段名, 实体)}，覆盖 pois/hotels/restaurants。"""
    idx = {}
    for sec in ENTITY_SECTIONS:
        for ent in trip.get(sec) or []:
            if isinstance(ent, dict) and ent.get("id"):
                idx[ent["id"]] = (sec, ent)
    return idx


def _platform_counts(trip, used_only=False):
    counts = {}
    for src in trip.get("sources") or []:
        if not isinstance(src, dict):
            continue
        if used_only and not src.get("used"):
            continue
        plat = src.get("platform")
        counts[plat] = counts.get(plat, 0) + 1
    return counts


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


# --------------------------------------------------------------------------- #
# 主校验函数
# --------------------------------------------------------------------------- #
def validate_trip(path, data=None, exports=None):
    """校验单个行程 JSON，返回 (errors, warnings)。

    errors   : [Finding(rule, level="ERROR", file, path, message)]
    warnings : [Finding(rule, level="WARN"|"INFO", file, path, message)]
    data / exports 可选，传入已加载结果以避免重复 IO。
    """
    errors = []
    warnings = []
    fname = os.path.basename(path)

    def err(rule, field, msg):
        errors.append(Finding(rule, "ERROR", fname, field, msg))

    def warn(rule, field, msg, level="WARN"):
        warnings.append(Finding(rule, level, fname, field, msg))

    # --- E7：JSON 必须能解析（坏文件只报这一条，不让整个测试崩） -----------
    if data is None:
        data, perr = _read_json(path)
        if perr is not None:
            err("E7_json_parse", "<file>", "JSON 无法解析：%s" % perr)
            return errors, warnings
    if not isinstance(data, dict):
        err("E7_json_parse", "<file>", "顶层不是 JSON 对象（实际 %s）" % type(data).__name__)
        return errors, warnings

    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    itin = data.get("itinerary") if isinstance(data.get("itinerary"), list) else []

    # --- E1：顶层 8 个字段（docs/schema.md:5-53） ---------------------------
    for field in TOP_LEVEL_FIELDS:
        if field not in data:
            err("E1_top_level_fields", field, "缺少顶层字段 %r" % field)

    # --- E2：meta 12 个必填字段（docs/schema.md:7-20） ----------------------
    for field in META_REQUIRED_FIELDS:
        if field not in meta:
            err("E2_meta_required", "meta.%s" % field, "缺少 meta 必填字段 %r" % field)

    by_id = _entity_index(data)

    # --- E3：itinerary.items[].poiId 可解析（docs/schema.md:41,58） ---------
    for day in itin:
        if not isinstance(day, dict):
            err("E3_item_ref", "itinerary[]", "itinerary 元素不是对象：%r" % (day,))
            continue
        dno = day.get("day")
        for i, item in enumerate(day.get("items") or []):
            pid = item.get("poiId") if isinstance(item, dict) else None
            if not pid or pid not in by_id:
                err("E3_item_ref", "itinerary[day=%s].items[%d].poiId" % (dno, i),
                    "poiId=%r 无法在 pois/hotels/restaurants 中解析" % (pid,))

    # --- E4：dates / days / itinerary 三者一致（docs/schema.md:10-11,40） ---
    dates = meta.get("dates") if isinstance(meta.get("dates"), list) else []
    days = meta.get("days")
    if not (len(dates) == days == len(itin)):
        err("E4_day_consistency", "meta.dates/meta.days/itinerary",
            "len(dates)=%d、meta.days=%r、len(itinerary)=%d 三者不一致"
            % (len(dates), days, len(itin)))
    for i, day in enumerate(itin):
        if not isinstance(day, dict):
            continue
        if day.get("day") != i + 1:
            err("E4_day_consistency", "itinerary[%d].day" % i,
                "day=%r 不连续（期望 %d）" % (day.get("day"), i + 1))
        if i < len(dates) and day.get("date") != dates[i]:
            err("E4_day_consistency", "itinerary[%d].date" % i,
                "date=%r 与 meta.dates[%d]=%r 不一致" % (day.get("date"), i, dates[i]))

    # --- E5：实体坐标存在且 float() 可解析（docs/schema.md:29,33,36） -------
    for sec in ENTITY_SECTIONS:
        for ent in data.get(sec) or []:
            if not isinstance(ent, dict):
                err("E5_coords", sec, "实体不是对象：%r" % (ent,))
                continue
            for key in ("lng", "lat"):
                if _to_float(ent.get(key)) is None:
                    err("E5_coords", "%s/%s.%s" % (sec, ent.get("id"), key),
                        "坐标缺失或 float() 不可解析：%r" % (ent.get(key),))

    # --- E6：sources[] 都有 id 且不重复（docs/schema.md:21-26） --------------
    src_index = {}
    for i, src in enumerate(data.get("sources") or []):
        sid = src.get("id") if isinstance(src, dict) else None
        if not sid:
            err("E6_source_id", "sources[%d].id" % i, "sources 条目缺少 id：%r" % (src,))
        elif sid in src_index:
            err("E6_source_id", "sources[%d].id" % i,
                "id=%r 重复（与 sources[%d] 冲突）" % (sid, src_index[sid]))
        else:
            src_index[sid] = i

    # --- W01：sourceIds 悬空（docs/schema.md:58） ---------------------------
    for sec in ENTITY_SECTIONS + ("experiences",):
        for ent in data.get(sec) or []:
            if not isinstance(ent, dict):
                continue
            for j, ref in enumerate(ent.get("sourceIds") or []):
                if ref not in src_index:
                    warn("W01_dangling_source_id", "%s/%s.sourceIds[%d]" % (sec, ent.get("id"), j),
                         "引用了不存在的 sources.id：%r" % (ref,))

    # --- W02：checked:false 的备选点进了 itinerary（docs/schema.md:60-61） --
    for day in itin:
        if not isinstance(day, dict):
            continue
        for item in day.get("items") or []:
            pid = item.get("poiId") if isinstance(item, dict) else None
            sec, ent = by_id.get(pid, (None, None))
            if ent is not None and ent.get("checked") is False:
                warn("W02_unchecked_in_itinerary",
                     "itinerary[day=%s].items[poiId=%s]" % (day.get("day"), pid),
                     "%s/%s「%s」checked=false 却出现在 itinerary.items，违反备选点约定"
                     % (sec, pid, ent.get("name")))

    # --- W03：meta.sources 声称 vs 实测（docs/schema.md:17,63） -------------
    claimed = meta.get("sources") if isinstance(meta.get("sources"), dict) else {}
    actual = _platform_counts(data)
    used_counts = _platform_counts(data, used_only=True)
    key_platform = {"videos": "bilibili", "posts": "xiaohongshu"}
    for key, value in claimed.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        plat = key_platform.get(key)
        if plat is None:
            # 未定义键里只有「正好等于某个 platform 名」的才顺手比一下（如 web）
            plat = key if key in actual else None
        if plat is None:
            continue
        got = actual.get(plat, 0)
        if value != got:
            note = ""
            if value > got * 2 and got > 0:
                note = "（声称值远大于实测，疑似「种子数」而非实际条数，语义已被混用）"
            warn("W03_meta_sources_count", "meta.sources.%s" % key,
                 "声称 %s=%s，但 sources[] 中 platform=%s 实测 %d 条%s"
                 % (key, value, plat, got, note))

    # --- W09：meta.sources 出现未定义键（docs/schema.md:17 只定义了 videos/posts）
    undefined_keys = sorted(k for k in claimed if k not in SCHEMA_META_SOURCES_KEYS)
    if undefined_keys:
        warn("W09_meta_sources_undefined_key", "meta.sources",
             "出现 docs/schema.md:17 未定义的键：%s（schema 只定义了 videos / posts）"
             % ", ".join("%s=%r" % (k, claimed[k]) for k in undefined_keys))

    # --- W04：实体缺高德 poiId（docs/schema.md:62） -------------------------
    for sec in ENTITY_SECTIONS:
        for ent in data.get(sec) or []:
            if isinstance(ent, dict) and not ent.get("poiId"):
                warn("W04_missing_poi_id", "%s/%s.poiId" % (sec, ent.get("id")),
                     "实体「%s」缺高德 poiId（%r）" % (ent.get("name"), ent.get("poiId")))

    # --- W05：坐标是字符串（docs/schema.md:29,33,36 示例为数字） ------------
    total_coords = str_coords = 0
    for sec in ENTITY_SECTIONS:
        for ent in data.get(sec) or []:
            if not isinstance(ent, dict):
                continue
            for key in ("lng", "lat"):
                total_coords += 1
                if isinstance(ent.get(key), str):
                    str_coords += 1
    if str_coords:
        kind = "全部" if str_coords == total_coords else "部分"
        warn("W05_coord_type", "pois/hotels/restaurants.lng|lat",
             "%s坐标是字符串（%d/%d），docs/schema.md:29/33/36 示例用数字"
             % (kind, str_coords, total_coords))

    # --- 导出物（polyline 校验用） -----------------------------------------
    if exports is None:
        exports = load_exports()
    slug = meta.get("slug")
    routes = exports.get("trip-%s.routes.json" % slug) if slug else None
    exp_days = {}
    if routes:
        for xday in routes.get("days") or []:
            if isinstance(xday, dict):
                exp_days[xday.get("day")] = xday
    if routes is None:
        warn("W06_export_missing", "meta.slug",
             "data/export/trip-%s.routes.json 不存在，无法校验 polyline 偏差" % slug)

    # --- 逐日规则 ----------------------------------------------------------
    for day in itin:
        if not isinstance(day, dict):
            continue
        dno = day.get("day")
        dr = day.get("dailyRoute") if isinstance(day.get("dailyRoute"), dict) else {}
        manual = bool(dr.get("manual"))
        legs = dr.get("legs") if isinstance(dr.get("legs"), list) else []

        # W10：dailyRoute 出现 docs/schema.md:42 未记录的键
        extra_keys = sorted(k for k in dr if k not in SCHEMA_DAILYROUTE_KEYS)
        if extra_keys:
            warn("W10_dailyroute_undefined_key", "itinerary[day=%s].dailyRoute" % dno,
                 "出现 docs/schema.md:42 未记录的键：%s" % ", ".join(extra_keys))

        # W11：polylines 死字段（空数组 + 生产脚本 0 引用）
        if "polylines" in dr:
            prod_refs, legacy_refs = script_refs("polylines")
            field = "itinerary[day=%s].dailyRoute.polylines" % dno
            if prod_refs == 0:
                warn("W11_dead_polylines", field,
                     "死字段：值=%r，scripts/build_site.py + scripts/amap/*.py 共 %d 次引用"
                     "（scripts/legacy/*.py %d 次仅为模板写入）"
                     % (dr.get("polylines"), prod_refs, legacy_refs))
            else:
                warn("W11_dead_polylines", field,
                     "值=%r，生产脚本已引用 %d 次，不再视为死字段"
                     % (dr.get("polylines"), prod_refs), level="INFO")

        # W08：legs 之和 vs distanceKm / durationMin（容差 1%）
        if legs:
            sum_d = sum(_to_float(l.get("distanceKm")) or 0.0 for l in legs if isinstance(l, dict))
            sum_t = sum(_to_float(l.get("durationMin")) or 0.0 for l in legs if isinstance(l, dict))
            for label, got, want in (("distanceKm", sum_d, dr.get("distanceKm")),
                                     ("durationMin", sum_t, dr.get("durationMin"))):
                want_f = _to_float(want)
                if want_f is None or want_f == 0:
                    continue
                dev = (got - want_f) / want_f
                if abs(dev) > LEGS_SUM_TOLERANCE:
                    warn("W08_legs_sum", "itinerary[day=%s].dailyRoute.%s" % (dno, label),
                         "legs 之和 %.2f 与 %s=%s 偏差 %+.2f%%%s"
                         % (got, label, want, dev * 100.0,
                            "（manual 天，人工 legs）" if manual else ""))

        # W06：导出 polyline 长度 vs dailyRoute.distanceKm
        xday = exp_days.get(dno)
        if routes is not None and xday is None:
            warn("W06_export_missing", "itinerary[day=%s]" % dno, "导出物缺少该天")
        elif xday is not None:
            poly_km = polyline_length_km(xday.get("polyline") or [])
            dist_km = _to_float(dr.get("distanceKm"))
            if dist_km:
                dev = (poly_km - dist_km) / dist_km
                msg = ("导出 polyline 实测 %.2f km vs dailyRoute.distanceKm=%.2f km，偏差 %+.2f%%"
                       % (poly_km, dist_km, dev * 100.0))
                field = "itinerary[day=%s].dailyRoute.distanceKm" % dno
                if manual:
                    warn("W06_polyline_deviation", field, msg + "（manual 天，不计）", level="INFO")
                elif abs(dev) > POLYLINE_DEV_WARN:
                    warn("W06_polyline_deviation", field,
                         msg + "（阈值 ±%.0f%%）" % (POLYLINE_DEV_WARN * 100.0))

        # W07 / W13：步行天的腿
        mode = dr.get("mode") or ""
        if not manual and "步行" in mode and legs:
            details = []
            for leg in legs:
                if not isinstance(leg, dict):
                    continue
                a = by_id.get(leg.get("from"))
                b = by_id.get(leg.get("to"))
                km = _to_float(leg.get("distanceKm"))
                mn = _to_float(leg.get("durationMin"))
                speed = km / (mn / 60.0) if km and mn else None
                hav = None
                if a and b:
                    a_lng, a_lat = _to_float(a[1].get("lng")), _to_float(a[1].get("lat"))
                    b_lng, b_lat = _to_float(b[1].get("lng")), _to_float(b[1].get("lat"))
                    if None not in (a_lng, a_lat, b_lng, b_lat):
                        hav = haversine_km(a_lng, a_lat, b_lng, b_lat)
                details.append({
                    "from": leg.get("from"), "to": leg.get("to"),
                    "from_name": (a[1].get("name") if a else None),
                    "to_name": (b[1].get("name") if b else None),
                    "km": km, "min": mn, "speed": speed, "hav": hav,
                })
            median_speed = _median([d["speed"] for d in details if d["speed"] is not None])
            # 当天整段腿都符合步行速度，才认定「这天真的走了步行 API」
            day_really_walking = median_speed is not None and median_speed <= WALK_SPEED_MAX_KMH
            for d in details:
                field = "itinerary[day=%s].dailyRoute.legs[%s->%s]" % (dno, d["from"], d["to"])
                if d["speed"] is not None and d["speed"] > WALK_SPEED_MAX_KMH:
                    warn("W13_walk_leg_speed", field,
                         "mode=%r 声称步行，但该腿 %.2f km / %.1f min = %.1f km/h 超过步行上限 "
                         "%.0f km/h —— legs 并非步行 API 产出（scripts/amap/route_fill.py:43 按 "
                         "mode 字符串选 API）"
                         % (mode, d["km"], d["min"], d["speed"], WALK_SPEED_MAX_KMH))
                if d["hav"] is not None and d["hav"] > CROSS_SEA_LEG_KM:
                    msg = ("「%s」→「%s」直线距离 %.2f km（legs.distanceKm=%s，天 note=%r），"
                           "当天 mode=%r"
                           % (d["from_name"], d["to_name"], d["hav"], d["km"], dr.get("note"), mode))
                    if day_really_walking:
                        warn("W07_cross_sea_walk_leg", field,
                             msg + "：整段腿均为步行速度，属可疑跨海 / 超长步行腿（实际需轮渡）")
                    else:
                        warn("W07_cross_sea_walk_leg", field,
                             msg + "：当天为混合交通（legs 中位速度 %.1f km/h），长腿属预期"
                             % (median_speed or 0.0), level="INFO")

    # --- W12：调研达标率（SKILL.md:20-21 vs docs/schema.md:63） -------------
    bili = actual.get("bilibili", 0)
    xhs = actual.get("xiaohongshu", 0)
    skill_ok = bili >= QUOTA_SKILL["bilibili"] and xhs >= QUOTA_SKILL["xiaohongshu"]
    claimed_v = claimed.get("videos")
    claimed_p = claimed.get("posts")
    schema_ok = (isinstance(claimed_v, int) and claimed_v >= QUOTA_SCHEMA["videos"]
                 and isinstance(claimed_p, int) and claimed_p >= QUOTA_SCHEMA["posts"])
    if not skill_ok:
        warn("W12_research_quota", "meta.sources",
             "SKILL.md:20-21 要求 小红书≥%d 且 B站≥%d，实测 xiaohongshu=%d / bilibili=%d"
             "（used=true 口径 %d / %d）；docs/schema.md:63 口径（声称 videos=%r≥%d 且 "
             "posts=%r≥%d）%s"
             % (QUOTA_SKILL["xiaohongshu"], QUOTA_SKILL["bilibili"], xhs, bili,
                used_counts.get("xiaohongshu", 0), used_counts.get("bilibili", 0),
                claimed_v, QUOTA_SCHEMA["videos"], claimed_p, QUOTA_SCHEMA["posts"],
                "达标" if schema_ok else "同样不达标"))

    return errors, warnings


# --------------------------------------------------------------------------- #
# 仓库级（跨行程）检查
# --------------------------------------------------------------------------- #
def repo_level_findings(trips):
    """跨行程 / 跨文档的发现，返回 [Finding]（level=INFO，不参与 CI 失败判定）。"""
    findings = []
    loaded = [(os.path.basename(p), d) for p, (d, _err) in trips.items() if isinstance(d, dict)]

    # R01：两份文档的达标口径不一致
    skill_pass, schema_pass = [], []
    for name, data in loaded:
        actual = _platform_counts(data)
        claimed = (data.get("meta") or {}).get("sources") or {}
        if (actual.get("bilibili", 0) >= QUOTA_SKILL["bilibili"]
                and actual.get("xiaohongshu", 0) >= QUOTA_SKILL["xiaohongshu"]):
            skill_pass.append(name)
        v, p = claimed.get("videos"), claimed.get("posts")
        if (isinstance(v, int) and v >= QUOTA_SCHEMA["videos"]
                and isinstance(p, int) and p >= QUOTA_SCHEMA["posts"]):
            schema_pass.append(name)
    findings.append(Finding(
        "R01_doc_quota_conflict", "INFO", "<repo>", "SKILL.md:20-21 / docs/schema.md:63",
        "两套口径不一致：SKILL.md 按 sources[] 实测（小红书≥%d 且 B站≥%d）→ %d/%d 达标 %s；"
        "docs/schema.md:63 按 meta.sources 声称值（videos≥%d 且 posts≥%d）→ %d/%d 达标 %s"
        % (QUOTA_SKILL["xiaohongshu"], QUOTA_SKILL["bilibili"], len(skill_pass), len(loaded),
           skill_pass or "无", QUOTA_SCHEMA["videos"], QUOTA_SCHEMA["posts"],
           len(schema_pass), len(loaded), schema_pass or "无")))

    # R02：跨行程重复实体
    by_name, by_coord, by_poi = {}, {}, {}
    for name, data in loaded:
        for sec in ENTITY_SECTIONS:
            for ent in data.get(sec) or []:
                if not isinstance(ent, dict):
                    continue
                rec = (name, sec, ent.get("id"), ent.get("name"),
                       ent.get("lng"), ent.get("lat"), ent.get("poiId"))
                by_name.setdefault(ent.get("name"), []).append(rec)
                if ent.get("lng") is not None and ent.get("lat") is not None:
                    by_coord.setdefault((str(ent.get("lng")), str(ent.get("lat"))), []).append(rec)
                if ent.get("poiId"):
                    by_poi.setdefault(ent["poiId"], []).append(rec)

    def cross(groups):
        return {k: v for k, v in groups.items() if len({r[0] for r in v}) > 1}

    same_name = cross(by_name)
    same_coord = cross(by_coord)
    same_poi = cross(by_poi)
    name_diff_coord = {k: v for k, v in same_name.items()
                        if len({(r[4], r[5]) for r in v}) > 1}
    coord_diff_name = {k: v for k, v in same_coord.items()
                       if len({r[3] for r in v}) > 1}
    for name, recs in sorted(same_name.items()):
        findings.append(Finding(
            "R02_cross_trip_duplicate", "INFO", "<repo>", "跨行程同名实体 %r" % name,
            "同名跨行程 %d 条，坐标/poiId %s：%s"
            % (len(recs), "完全一致" if len({(r[4], r[5], r[6]) for r in recs}) == 1 else "不一致",
               " | ".join("%s:%s/%s" % (r[0], r[1], r[2]) for r in recs))))
    for coord, recs in sorted(same_coord.items()):
        if len({r[3] for r in recs}) > 1:
            findings.append(Finding(
                "R02_cross_trip_duplicate", "INFO", "<repo>", "跨行程同坐标实体 %s" % (coord,),
                "同坐标不同名：%s"
                % " | ".join("%s:%s/%s「%s」" % (r[0], r[1], r[2], r[3]) for r in recs)))
    findings.append(Finding(
        "R02_cross_trip_duplicate", "INFO", "<repo>", "跨行程重复汇总",
        "同名跨行程 %d 组；同坐标不同名 %d 组；同名但坐标不同 %d 组；同高德 poiId 跨行程 %d 组"
        % (len(same_name), len(coord_diff_name), len(name_diff_coord), len(same_poi))))
    return findings


# --------------------------------------------------------------------------- #
# 统计 / 报告
# --------------------------------------------------------------------------- #
def trip_stats(data):
    """报告用的规模统计。"""
    if not isinstance(data, dict):
        return {}
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    items = sum(len(d.get("items") or []) for d in data.get("itinerary") or [] if isinstance(d, dict))
    entities = sum(len(data.get(sec) or []) for sec in ENTITY_SECTIONS)
    refs = 0
    for sec in ENTITY_SECTIONS + ("experiences",):
        for ent in data.get(sec) or []:
            if isinstance(ent, dict):
                refs += len(ent.get("sourceIds") or [])
    return {
        "days": meta.get("days"),
        "items": items,
        "entities": entities,
        "sources": len(data.get("sources") or []),
        "source_refs": refs,
    }


def polyline_deviations(trips, exports):
    """每日 polyline 长度 vs distanceKm 全表（报告附录用，含 manual 天）。"""
    rows = []
    for path, (data, _err) in trips.items():
        if not isinstance(data, dict):
            continue
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        slug = meta.get("slug")
        routes = exports.get("trip-%s.routes.json" % slug) if slug else None
        exp_days = {}
        if routes:
            for xday in routes.get("days") or []:
                if isinstance(xday, dict):
                    exp_days[xday.get("day")] = xday
        for day in data.get("itinerary") or []:
            if not isinstance(day, dict):
                continue
            dr = day.get("dailyRoute") if isinstance(day.get("dailyRoute"), dict) else {}
            xday = exp_days.get(day.get("day"))
            poly_km = polyline_length_km((xday or {}).get("polyline") or []) if xday else None
            dist_km = _to_float(dr.get("distanceKm"))
            dev = (poly_km - dist_km) / dist_km * 100.0 if (poly_km is not None and dist_km) else None
            rows.append({
                "file": os.path.basename(path), "day": day.get("day"),
                "manual": bool(dr.get("manual")), "poly_km": poly_km,
                "dist_km": dist_km, "dev": dev,
                "export_mode": (xday or {}).get("mode"),
            })
    return rows


def _fmt(finding):
    return "%s :: %s :: %s :: %s" % (finding.level, finding.rule, finding.path, finding.message)


def print_report(show_all=False, samples=3, stream=None):
    """打印完整 ERROR / WARN / INFO 清单，返回 ERROR 条数。"""
    out = stream or sys.stdout
    trips, exports = _fixture()

    def w(line=""):
        out.write(line + "\n")

    all_errors, all_warnings = [], []
    for path, (data, _err) in trips.items():
        errs, warns = validate_trip(path, data=data, exports=exports)
        all_errors.extend(errs)
        all_warnings.extend(warns)
    repo = repo_level_findings(trips)

    warn_items = [f for f in all_warnings if f.level == "WARN"]
    info_items = [f for f in all_warnings if f.level == "INFO"]

    w("=" * 78)
    w("trip 数据校验报告")
    w("=" * 78)
    w("行程文件：%d 个（data/trips/trip-*.json）" % len(trips))
    w("导出物  ：%d 个（data/export/trip-*.routes.json，已跳过 -dayN 分日文件）" % len(exports))
    w("")
    w("%-32s %5s %6s %7s %8s %10s" % ("文件", "days", "items", "实体", "sources", "sourceIds"))
    tot = {"items": 0, "entities": 0, "sources": 0, "source_refs": 0}
    for path, (data, _err) in trips.items():
        st = trip_stats(data)
        for key in tot:
            tot[key] += st.get(key) or 0
        w("%-32s %5s %6d %7d %8d %10d"
          % (os.path.basename(path), st.get("days"), st.get("items", 0),
             st.get("entities", 0), st.get("sources", 0), st.get("source_refs", 0)))
    w("%-32s %5s %6d %7d %8d %10d" % ("合计", "", tot["items"], tot["entities"],
                                      tot["sources"], tot["source_refs"]))
    w("")

    def group(title, findings):
        w("-" * 78)
        w("%s：%d 条" % (title, len(findings)))
        w("-" * 78)
        if not findings:
            w("  （无）")
            w("")
            return
        buckets = {}
        for f in findings:
            buckets.setdefault(f.rule, []).append(f)
        for rule in sorted(buckets):
            items = buckets[rule]
            w("  [%s] %-30s ×%-3d %s" % (items[0].level, rule, len(items), RULE_DOC.get(rule, "")))
            shown = items if show_all else items[:samples]
            for f in shown:
                w("        - %s :: %s :: %s" % (f.file, f.path, f.message))
            if len(items) > len(shown):
                w("        … 另有 %d 条（加 --all 查看全部）" % (len(items) - len(shown)))
        w("")

    group("ERROR（结构性破坏，CI 必须为 0）", all_errors)
    group("WARN（数据质量 / 语义问题，不失败）", warn_items)
    group("INFO（与 WARN 同列表，仅供人看）", info_items)
    group("仓库级 INFO（跨行程 / 跨文档）", repo)

    w("-" * 78)
    w("附录：每日 polyline 长度 vs dailyRoute.distanceKm（全表，含 manual 天）")
    w("-" * 78)
    w("  %-32s %-4s %-7s %10s %10s %9s  %s" % ("文件", "day", "manual", "polyline", "distanceKm", "偏差", "导出口径"))
    for row in polyline_deviations(trips, exports):
        w("  %-32s %-4s %-7s %10s %10s %9s  %s" % (
            row["file"], row["day"], "是" if row["manual"] else "否",
            "%.2f" % row["poly_km"] if row["poly_km"] is not None else "-",
            "%.2f" % row["dist_km"] if row["dist_km"] is not None else "-",
            "%+.2f%%" % row["dev"] if row["dev"] is not None else "-",
            row["export_mode"]))
    w("")
    w("=" * 78)
    w("汇总：ERROR %d 条 | WARN %d 条（%d 类）| INFO %d 条 | 仓库级 INFO %d 条"
      % (len(all_errors), len(warn_items), len({f.rule for f in warn_items}),
         len(info_items), len(repo)))
    w("=" * 78)
    return len(all_errors)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    show_all = "--all" in argv
    try:  # Windows 控制台可能是 cp936，统一成 UTF-8 以免中文报错
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    return 1 if print_report(show_all=show_all) else 0


# --------------------------------------------------------------------------- #
# 单元测试
# --------------------------------------------------------------------------- #
class TestTripSchema(unittest.TestCase):
    """ERROR 规则逐行程 subTest：一个行程坏掉不会掩盖其它行程。"""

    @classmethod
    def setUpClass(cls):
        cls.trips, cls.exports = _fixture()
        cls.results = {
            path: validate_trip(path, data=data, exports=cls.exports)
            for path, (data, _err) in cls.trips.items()
        }

    def _assert_no_error(self, rule):
        for path, (errors, _warnings) in self.results.items():
            with self.subTest(trip=os.path.basename(path), rule=rule):
                bad = [f for f in errors if f.rule == rule]
                self.assertEqual(bad, [], "\n".join(_fmt(f) for f in bad))

    def test_trip_files_found(self):
        """glob 不能静默匹配到 0 个文件。"""
        self.assertGreaterEqual(len(self.trips), 1, "data/trips/trip-*.json 一个都没找到")

    def test_json_parses(self):
        self._assert_no_error("E7_json_parse")

    def test_top_level_fields(self):
        self._assert_no_error("E1_top_level_fields")

    def test_meta_required_fields(self):
        self._assert_no_error("E2_meta_required")

    def test_itinerary_item_refs(self):
        self._assert_no_error("E3_item_ref")

    def test_day_date_consistency(self):
        self._assert_no_error("E4_day_consistency")

    def test_entity_coordinates(self):
        self._assert_no_error("E5_coords")

    def test_source_ids_unique(self):
        self._assert_no_error("E6_source_id")

    def test_no_errors_at_all(self):
        """ERROR 总数必须为 0（CI 红线）。"""
        for path, (errors, _warnings) in self.results.items():
            with self.subTest(trip=os.path.basename(path)):
                self.assertEqual(errors, [], "\n".join(_fmt(f) for f in errors))

    def test_findings_are_structured(self):
        """每条结论都必须是结构化 Finding，而不是裸字符串。"""
        for path, (errors, warnings) in self.results.items():
            for finding in errors + warnings:
                with self.subTest(trip=os.path.basename(path), rule=finding.rule):
                    self.assertIsInstance(finding, tuple)
                    self.assertEqual(len(finding), 5)
                    self.assertTrue(finding.rule and finding.file and finding.path and finding.message)
                    self.assertIn(finding.level, ("ERROR", "WARN", "INFO"))

    def test_repo_level_findings(self):
        findings = repo_level_findings(self.trips)
        self.assertTrue(findings)
        for finding in findings:
            with self.subTest(rule=finding.rule):
                self.assertEqual(finding.level, "INFO")

    def test_detects_injected_errors(self):
        """自检：故意改坏一份副本，确认每条 ERROR 规则都真的会报。"""
        base = next((d for d, _err in self.trips.values() if isinstance(d, dict)), None)
        self.assertIsNotNone(base, "没有可用的行程样本")

        def mutated(mutator):
            clone = json.loads(json.dumps(base))
            mutator(clone)
            return clone

        cases = [
            ("E1_top_level_fields", lambda t: t.pop("tips", None)),
            ("E2_meta_required", lambda t: t["meta"].pop("pace", None)),
            ("E3_item_ref", lambda t: t["itinerary"][0]["items"][0].update({"poiId": "不存在的id"})),
            ("E4_day_consistency", lambda t: t["itinerary"][0].update({"date": "1999-01-01"})),
            ("E5_coords", lambda t: t["pois"][0].update({"lng": "not-a-number"})),
            ("E6_source_id", lambda t: t["sources"].append(dict(t["sources"][0]))),
        ]
        for rule, mutator in cases:
            with self.subTest(rule=rule):
                errs, _warns = validate_trip("<injected>", data=mutated(mutator), exports=self.exports)
                self.assertIn(rule, {f.rule for f in errs}, "\n".join(_fmt(f) for f in errs))

    def test_detects_unparsable_file(self):
        """坏 JSON 只能报 E7，不能抛异常。"""
        errs, warns = validate_trip(os.path.join(TRIP_DIR, "__not_exist__.json"))
        self.assertEqual([f.rule for f in errs], ["E7_json_parse"])
        self.assertEqual(warns, [])


if __name__ == "__main__":
    sys.exit(main())
