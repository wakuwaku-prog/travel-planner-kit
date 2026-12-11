#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scripts/build_site.py 的回归测试。

约束：只用标准库 unittest（项目没有任何依赖声明，不能假设装了 pytest），零网络。
构建一律在 tempfile.TemporaryDirectory() 里进行，绝不写真实 site/ 目录。
"""
import glob
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(REPO, "scripts")
REAL_TRIPS = os.path.join(REPO, "data", "trips")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import build_site as bs  # noqa: E402  导入无副作用：__main__ 守卫在，只读环境变量

# 模板里的运行期 JS 全局变量名：它们不是占位符，永远不该出现在 .replace() 链里。
JS_GLOBALS = {"__DAYS__", "__HOTELS__", "__TRIP_ID__"}


def source_placeholders():
    """从源码的 .replace("__X__", …) 调用里提取占位符集合。

    不能直接用 __[A-Z_]+__ 扫产物：模板里的 window.__DAYS__ / __HOTELS__ /
    __TRIP_ID__ 是运行期 JS 全局变量名，扫全文件会误报。
    """
    with open(os.path.join(SCRIPTS, "build_site.py"), encoding="utf-8") as fh:
        src = fh.read()
    return set(re.findall(r'\.replace\(\s*"(__[A-Z0-9_]+__)"', src))


def dir_snapshot(root):
    """{相对路径: sha256}，用于比对构建前后 site/export 是否被改动。"""
    out = {}
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            full = os.path.join(dirpath, fn)
            with open(full, "rb") as fh:
                out[os.path.relpath(full, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


class EscTest(unittest.TestCase):
    def test_esc_escapes_quotes(self):
        self.assertEqual(bs.esc('"'), "&quot;")
        self.assertEqual(bs.esc("'"), "&#39;")
        self.assertIn("&quot;", bs.esc('a"b'))
        self.assertIn("&#39;", bs.esc("a'b"))
        self.assertNotIn("<", bs.esc("<script>alert(1)</script>"))
        self.assertNotIn(">", bs.esc("<script>"))
        # 单引号属性不能被数据里的引号闭合（原来的注入面）
        self.assertNotIn("'", bs.esc("x' onload='alert(1)"))


class NavHtmlTest(unittest.TestCase):
    def test_nav_html_missing_coords(self):
        out = bs._nav_html({"name": "某点"}, bs.route_url())
        self.assertIn("待回填坐标", out)
        self.assertNotIn("uri.amap.com", out)
        self.assertNotIn("<a ", out)
        # 只给一半坐标同样算缺坐标（曾经的 KeyError 崩溃点）
        self.assertIn("待回填坐标", bs._nav_html({"name": "x", "lat": 31.2}, bs.route_url()))
        self.assertIn("待回填坐标", bs._nav_html({"name": "x", "lng": 121.4}, bs.route_url()))
        # 坐标齐全时才给可点击链接，且必须带 rel
        ok = bs._nav_html({"name": "外滩", "lng": 121.49, "lat": 31.24}, bs.route_url())
        self.assertIn("uri.amap.com/navigation", ok)
        self.assertIn("rel='noopener noreferrer'", ok)


class RenderOrderTest(unittest.TestCase):
    def _write(self, d, name, meta):
        p = os.path.join(d, name)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump({"meta": meta}, fh, ensure_ascii=False)
        return p

    def test_render_order_primary_wins(self):
        with tempfile.TemporaryDirectory() as td:
            a = self._write(td, "trip-a.json", {"primary": False, "dates": ["2026-10-03", "2026-10-04"]})
            b = self._write(td, "trip-b.json", {"primary": True, "dates": ["2026-09-18"]})
            c = self._write(td, "trip-c.json", {"dates": ["2026-12-31"]})
            self.assertEqual(bs._render_order(b)[0], 1)
            self.assertEqual(bs._render_order(a)[0], 0)
            self.assertEqual(bs._render_order(c)[0], 0)
            self.assertTrue(bs._wants_primary(b))
            self.assertFalse(bs._wants_primary(a))
            # primary 的排最后 → 最后渲染胜出 index.html
            self.assertEqual(sorted([a, b, c], key=bs._render_order)[-1], b)
            # 都没有 primary 时按出发日期升序（日期最新者最后）
            self.assertEqual(sorted([c, a], key=bs._render_order), [a, c])
            # 坏文件不抛异常，退回 (0, "")
            bad = os.path.join(td, "trip-bad.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertEqual(bs._render_order(bad), (0, ""))
            self.assertFalse(bs._wants_primary(bad))


class BuildTest(unittest.TestCase):
    """在临时 SITE_DIR 里跑一次真实构建（真实 TRIP_DIR 只读），锁住导出物只读 + 无残留占位符。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.site = os.path.join(cls._tmp.name, "site")
        cls.export = os.path.join(cls.site, "export")
        os.makedirs(cls.export, exist_ok=True)
        cls._old_site, cls._old_trip = bs.SITE_DIR, bs.TRIP_DIR
        bs.SITE_DIR = cls.site
        bs.TRIP_DIR = REAL_TRIPS
        # 哨兵文件：构建后必须原样还在
        cls.sentinel = os.path.join(cls.export, "trip-sentinel-day1.kml")
        with open(cls.sentinel, "w", encoding="utf-8") as fh:
            fh.write("<kml>sentinel</kml>")
        cls.before = dir_snapshot(cls.export)
        bs.fill_demo()
        cls.after = dir_snapshot(cls.export)
        cls.pages = sorted(glob.glob(os.path.join(cls.site, "*.html")))

    @classmethod
    def tearDownClass(cls):
        bs.SITE_DIR, bs.TRIP_DIR = cls._old_site, cls._old_trip
        cls._tmp.cleanup()

    def test_build_leaves_export_untouched(self):
        self.assertTrue(self.before, "哨兵文件应当存在")
        self.assertEqual(self.before, self.after, "site/export 在构建后被改动")
        self.assertIn("trip-sentinel-day1.kml", self.after)
        self.assertTrue(os.path.isfile(self.sentinel))

    def test_no_placeholder_left(self):
        self.assertTrue(self.pages, "应当至少生成一个页面")
        required = source_placeholders()
        self.assertTrue(required, "应当能从源码 .replace() 调用里提取到占位符")
        for page in self.pages:
            with open(page, encoding="utf-8") as fh:
                html = fh.read()
            for ph in sorted(required):
                self.assertNotIn(ph, html, f"{os.path.basename(page)} 残留占位符 {ph}")
        # 反向锁：模板里除了已知 JS 全局变量，不允许再有没人 replace 的 __X__
        tpl = set(re.findall(r'__[A-Z0-9_]+__', bs.HTML_TEMPLATE))
        self.assertEqual(tpl - required, JS_GLOBALS)


class RealTripsTest(unittest.TestCase):
    def test_real_trips_validate(self):
        files = sorted(glob.glob(os.path.join(REAL_TRIPS, "trip-*.json")))
        self.assertTrue(files, "data/trips 下应当有行程文件")
        for f in files:
            name = os.path.basename(f)
            with open(f, encoding="utf-8") as fh:
                trip = json.load(fh)
            meta = trip.get("meta")
            self.assertIsInstance(meta, dict, f"{name} 缺 meta")
            for key in ("destination", "days", "dates"):
                self.assertIn(key, meta, f"{name} 缺 meta.{key}")
            self.assertIsInstance(meta["dates"], list, name)
            self.assertTrue(meta["dates"], f"{name} meta.dates 为空")
            for key in ("itinerary", "pois"):
                self.assertIsInstance(trip.get(key), list, f"{name} 缺 {key}")
                self.assertTrue(trip[key], f"{name} 的 {key} 为空")
            ids = set()
            for grp in ("pois", "restaurants", "hotels"):
                for x in (trip.get(grp) or []):
                    self.assertIsInstance(x, dict, f"{name} 的 {grp} 里有非对象条目")
                    if x.get("id"):
                        ids.add(x["id"])
            for day in trip["itinerary"]:
                self.assertIn("day", day, name)
                for it in (day.get("items") or []):
                    self.assertIn(it.get("poiId"), ids,
                                  f"{name} 的 poiId 无法解析：{it.get('poiId')}")


if __name__ == "__main__":
    unittest.main()
