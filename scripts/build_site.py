#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""将 data/trips/trip-*.json 渲染成静态站：
  site/index.html              —— meta.primary 的行程（无 primary 时取排序最后者）
  site/<slug>-<出发日期>.html   —— 其余行程各一张独立页
带高德 JS API 每日路线 + 一键高德导航。部署静态站即可用。
"""
import json, os, glob, re, sys, urllib.parse

SITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "site")
TRIP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "trips")
# 高德 JS API Key 只从环境变量读取；源码里不保留任何明文默认值。
AMAP_JKEY = os.environ.get("AMAP_JS_KEY", "").strip()

# 必填字段：缺失时 build_site.py 报错退出（指出文件与字段），避免渲染出半残页面
REQUIRED_META = ("destination", "days", "dates")
REQUIRED_TOP = ("itinerary", "pois")


def route_url(mode="car"):
    return f"https://uri.amap.com/navigation?to={{to}}&mode={mode}&callnative=1"


def esc(s):
    """HTML 转义：& < > " ' 全部转义（模板大量使用单引号属性，必须转义引号）。"""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def _json_for_script(obj):
    """json.dumps + 转义 < >，防止数据里的 </script> 闭合脚本块。"""
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


_SAFE_SCHEMES = ("http://", "https://")


def _safe_url(u):
    """href scheme 白名单：只允许 http/https；
    其它（javascript: / data: / 相对路径 / 空）一律返回 None。"""
    s = str(u or "").strip()
    return s if s.lower().startswith(_SAFE_SCHEMES) else None


def _src_link(s, maxlen=28, prefix=""):
    """渲染一条来源链接；scheme 不在白名单内时降级为不可点击的纯文本并说明原因。"""
    title = str(s.get("title") or s.get("id") or "")[:maxlen]
    label = esc(prefix + title)
    url = _safe_url(s.get("url"))
    if url is None:
        raw = str(s.get("url") or "").strip()
        why = f"链接不是 http(s) 地址：{raw}" if raw else "该来源没有链接"
        return f"<span class='srcdisabled' title='{esc(why)}'>{label}</span>"
    return f"<a href='{esc(url)}' target='_blank' rel='noopener noreferrer'>{label}</a>"


_NDAYS = 3  # 由 fill_demo 按行程天数覆盖；poi_card 用它生成「+D1/+D2/…」按钮


def _nav_html(p, nav_base, cls="nav", label="🧭 高德导航", missing_label="🧭 待回填坐标"):
    """容错：缺坐标时不生成导航链接（fill_geo.py 未命中的点位不应导致建站崩溃）。"""
    if p.get("lng") and p.get("lat"):
        to = f"{p['lng']},{p['lat']},{urllib.parse.quote(str(p.get('name', '')))}"
        return (f"<a class='{esc(cls)}' href='{esc(nav_base.format(to=to))}' target='_blank' "
                f"rel='noopener noreferrer'>{esc(label)}</a>")
    return (f"<span class='{esc(cls)}' style='background:#b9c2cc;cursor:not-allowed'>"
            f"{esc(missing_label)}</span>")


def poi_card(p, nav_base):
    nd = globals().get("_NDAYS", 3)
    pid = esc(p.get("id", ""))
    chips = "".join(
        f"<button class='addbtn' data-pid='{pid}' data-day='{d}' type='button'>+D{d}</button>"
        for d in range(1, nd + 1))
    srcs = "<br>".join(_src_link(s, 28) for s in (p.get("sources") or []) if isinstance(s, dict))
    raw_tags = p.get("tags")
    tags_list = raw_tags if isinstance(raw_tags, list) else []
    tags = " ".join(f"<span class='tag'>{esc(t)}</span>" for t in tags_list)
    tag_text = " / ".join(tags_list) if isinstance(raw_tags, list) else raw_tags
    meta = " · ".join(esc(x) for x in [p.get("openHours"), p.get("ticketPrice", "免费"), tag_text] if x)
    return f"""
    <article class='poi' id='poi-{pid}' data-pid='{pid}' data-name='{esc(p.get('name',''))}' data-lng='{esc(p.get('lng',''))}' data-lat='{esc(p.get('lat',''))}'>
      <div class='addrow'><span class='addtip'>加入行程</span>{chips}</div>
      <h3>{esc(p.get('name',''))} <span class='src'>{esc(p.get('address',''))}</span></h3>
      <div class='meta'>{meta}</div>
      <p>{esc(p.get('notes',''))}</p>
      {tags}
      <div class='actions'>
        {_nav_html(p, nav_base)}
      </div>
      <div class='sources'>{srcs}</div>
    </article>"""


def _read_meta(fpath):
    """读一个 trip 文件的 meta；文件损坏或无 meta 时返回 {}。"""
    try:
        with open(fpath, encoding="utf-8") as fh:
            return json.load(fh).get("meta") or {}
    except Exception:
        return {}


def _render_order(fpath):
    """多行程并存时的渲染顺序（决定 index.html 最终显示哪个行程）：
      meta.primary=true 的最后渲染；否则按出发日期升序（日期最新者最后渲染胜出）。"""
    meta = _read_meta(fpath)
    return (1 if meta.get("primary") else 0, (meta.get("dates") or [""])[-1])


def _wants_primary(fpath):
    return bool(_read_meta(fpath).get("primary"))


def _load_trip(fpath):
    """读一个 trip JSON；JSON 损坏或缺必填字段时报错退出（指出文件与字段）。"""
    try:
        with open(fpath, encoding="utf-8") as fh:
            trip = json.load(fh)
    except Exception as e:
        print(f"错误：行程文件无法解析：{fpath}（{type(e).__name__}: {e}）", file=sys.stderr)
        sys.exit(1)
    if not isinstance(trip, dict):
        print(f"错误：行程文件顶层不是 JSON 对象：{fpath}", file=sys.stderr)
        sys.exit(1)
    meta = trip.get("meta")
    if not isinstance(meta, dict):
        print(f"错误：{fpath} 缺少必填字段 meta", file=sys.stderr)
        sys.exit(1)
    for field in REQUIRED_META:
        if meta.get(field) in (None, "", [], {}):
            print(f"错误：{fpath} 缺少必填字段 meta.{field}", file=sys.stderr)
            sys.exit(1)
    if not isinstance(meta.get("dates"), list) or not meta["dates"]:
        print(f"错误：{fpath} 的必填字段 meta.dates 必须是非空数组", file=sys.stderr)
        sys.exit(1)
    for field in REQUIRED_TOP:
        if not isinstance(trip.get(field), list) or not trip[field]:
            print(f"错误：{fpath} 缺少必填字段 {field}（必须是非空数组）", file=sys.stderr)
            sys.exit(1)
    return trip


HTML_TEMPLATE = """
<!doctype html>
<html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>__TITLE__ 旅行攻略</title>
<style>
/* ===== 设计系统：潮汐 × 闽南砖瓦 ===== */
:root{
  --paper:#f7f9fb;            /* 海雾纸底（偏冷，非奶油） */
  --ink:#12303d;              /* 深海墨蓝 */
  --ink-soft:#4c6472;
  --sea:#0e7490;              /* 主色：潮汐青 */
  --sea-deep:#155e75;
  --dusk:#e5725c;             /* 点缀：落日珊瑚（唯一强调色） */
  --line:#dce7ec;
  --card:#ffffff;
  --glass:rgba(255,255,255,.86);
  --shadow:0 1px 2px rgba(18,48,61,.05),0 8px 24px -12px rgba(18,48,61,.18);
  --radius:16px;
  --font-serif:"Noto Serif SC","Songti SC","STSong","SimSun",serif;
  --font-sans:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Segoe UI",sans-serif;
}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;font-family:var(--font-sans);background:var(--paper);color:var(--ink);font-size:15px;line-height:1.6;-webkit-font-smoothing:antialiased}
h1,h2,h3{font-family:var(--font-serif);line-height:1.25;font-weight:700}
a{color:var(--sea)}
:focus-visible{outline:2px solid var(--dusk);outline-offset:2px;border-radius:4px}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{transition:none!important;animation:none!important}}

/* ===== 页头：航线卡片式 hero ===== */
header{position:relative;color:#fff;background:linear-gradient(135deg,#0f4c5c 0%,var(--sea) 55%,#0aa5a0 100%);padding:26px 22px 34px;overflow:hidden}
header::after{content:"";position:absolute;left:0;right:0;bottom:-2px;height:26px;background:var(--paper);border-radius:100% 100% 0 0/100% 100% 0 0}
header .hwrap{max-width:1180px;margin:0 auto;position:relative;z-index:1}
header h1{margin:0;font-size:clamp(24px,4.6vw,34px);letter-spacing:.02em}
header .sub{margin-top:8px;font-size:13.5px;opacity:.9;max-width:70ch}
.metachips{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
.metachip{background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.28);backdrop-filter:blur(4px);border-radius:999px;padding:4px 12px;font-size:12.5px}
.metachip b{font-weight:600}

/* ===== 栏目导航：吸顶玻璃条 ===== */
.topbar{position:sticky;top:0;z-index:60;display:flex;gap:8px;align-items:center;background:var(--glass);backdrop-filter:blur(10px);border-bottom:1px solid var(--line);padding:10px 14px;margin:0 -14px 18px;box-shadow:0 4px 16px -12px rgba(18,48,61,.2)}
.topbar::-webkit-scrollbar{display:none}
.pill{flex:0 0 auto;border:1px solid var(--line);background:#fff;color:var(--ink-soft);border-radius:999px;padding:8px 15px;font-size:13.5px;cursor:pointer;transition:all .18s ease;font-family:var(--font-sans)}
.pill:hover{border-color:var(--sea);color:var(--sea);transform:translateY(-1px)}
.pill.on{background:var(--sea);border-color:var(--sea);color:#fff;box-shadow:0 6px 16px -8px rgba(14,116,144,.55)}

/* ===== 布局 ===== */
.container{max-width:1180px;margin:0 auto;padding:0 14px 40px}
.grid{display:grid;grid-template-areas:"content map";grid-template-columns:minmax(0,1.7fr) minmax(300px,1fr);gap:20px;align-items:start}
.col-content{grid-area:content;min-width:0}
.col-map{grid-area:map;min-width:0}
.grid.no-map{grid-template-areas:"content";grid-template-columns:minmax(0,1fr)}
.grid.no-map .col-map{display:none}

/* ===== 面板 ===== */
.panel{display:none}
.panel.active{display:block;animation:panelIn .22s ease}
@keyframes panelIn{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
.panel>h2{font-size:21px;margin:2px 0 14px;color:var(--ink)}
.panel>h3{font-size:16px;margin:18px 0 8px;color:var(--ink)}
.note{font-size:13px;color:var(--ink-soft);line-height:1.7}

/* ===== 卡片通用 ===== */
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:16px;margin-bottom:16px;box-shadow:var(--shadow)}

/* ===== 每日行程：时间线 ===== */
.daycard{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:18px 18px 10px;margin-bottom:16px;box-shadow:var(--shadow);cursor:pointer;transition:border-color .2s, box-shadow .2s}
.daycard:hover{border-color:var(--sea)}
.daycard.on{border-color:var(--sea);box-shadow:0 12px 28px -14px rgba(14,116,144,.35)}
.dayhead{display:flex;align-items:flex-start;gap:12px}
.daynum{flex:0 0 auto;width:44px;height:44px;border-radius:14px;background:linear-gradient(145deg,var(--sea),var(--sea-deep));color:#fff;font-family:var(--font-serif);font-weight:700;font-size:17px;display:flex;align-items:center;justify-content:center;box-shadow:0 6px 14px -6px rgba(21,94,117,.5)}
.dh-txt{min-width:0}
.dh-txt h2{margin:2px 0 2px;font-size:17px}
.daymeta{font-size:12.5px;color:var(--ink-soft)}
ol.poilist{list-style:none;margin:12px 0 4px;padding:0;position:relative}
ol.poilist li{position:relative;padding:8px 0 8px 26px;border-bottom:1px dashed var(--line)}
ol.poilist li:last-child{border-bottom:none}
ol.poilist li::before{content:"";position:absolute;left:7px;top:16px;width:8px;height:8px;border-radius:50%;background:var(--sea);opacity:.85}
ol.poilist li::after{content:"";position:absolute;left:10px;top:28px;bottom:-6px;width:2px;background:linear-gradient(var(--sea),rgba(14,116,144,.15))}
ol.poilist li:last-child::after{display:none}
ol.poilist b{color:var(--sea);white-space:nowrap;font-size:12.5px;margin-right:8px;font-weight:600}
.nav-mini{flex:0 0 auto;font-size:12px;color:var(--sea);text-decoration:none;border:1px solid #bfdce6;padding:2px 10px;border-radius:999px;margin-left:8px;transition:all .15s}
.nav-mini:hover{background:var(--sea);color:#fff}
.routeinfo{font-size:12.5px;color:var(--ink-soft);background:#eef6f9;border-radius:8px;padding:6px 10px;display:inline-block;margin:6px 0 2px}
.notes{font-size:13px;color:var(--ink-soft);margin:6px 0 10px}

/* ===== 行程编辑器：排序 / 跨天移动 ===== */
.dayhead .resetbtn{flex:0 0 auto;align-self:center;margin-left:auto;border:1px solid var(--line);background:#fff;color:var(--ink-soft);border-radius:8px;font-size:12px;padding:3px 10px;cursor:pointer;transition:all .15s}
.dayhead .resetbtn:hover{border-color:var(--dusk);color:var(--dusk)}
.poilist li .drag{cursor:grab;color:#5b7280;margin-right:2px;font-size:13px;user-select:none;touch-action:none}
.poilist li.pdragging{opacity:.4;background:#eef6f9;border-radius:8px}
.poilist li.dropbefore{box-shadow:inset 0 3px 0 var(--dusk)}
.poilist li.empty{color:var(--ink-soft);font-size:13px;padding:12px 0 12px 26px}
.poilist li .nm{color:var(--ink);text-decoration:none}
.poilist li .nm:hover{color:var(--sea)}
.poilist li .ops{position:absolute;right:0;top:7px;display:flex;gap:4px;opacity:.8}
.poilist li .ops button{border:1px solid var(--line);background:#fff;border-radius:6px;width:22px;height:22px;line-height:1;font-size:12px;cursor:pointer;color:var(--ink-soft);padding:0}
.poilist li .ops button:hover{border-color:var(--sea);color:var(--sea)}
.addrow{margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;align-items:center;padding-left:6px}
.addrow .addtip{font-size:12px;color:var(--ink-soft)}
.addbtn{border:1px solid var(--line);background:#fff;color:var(--sea);border-radius:999px;font-size:12px;padding:3px 10px;cursor:pointer;transition:all .15s}
.addbtn:hover{border-color:var(--sea);transform:translateY(-1px)}
.addbtn.in{background:var(--sea);border-color:var(--sea);color:#fff;cursor:default}
.addbtn.in:hover{transform:none}
.editable-hint{font-size:12.5px;color:var(--ink-soft);background:#fff8f2;border:1px dashed #f0c9a8;border-radius:10px;padding:8px 12px;margin-bottom:12px}

/* ===== POI / 酒店 / 餐厅卡片 ===== */
.poi{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:14px 16px;margin-bottom:12px;box-shadow:var(--shadow);position:relative;transition:transform .15s,box-shadow .15s}
.poi:hover{transform:translateY(-2px);box-shadow:0 14px 30px -16px rgba(18,48,61,.28)}
.poi::before{content:"";position:absolute;left:0;top:14px;bottom:14px;width:3px;border-radius:3px;background:linear-gradient(var(--sea),var(--dusk));opacity:.85}
.poi h3{margin:0 0 4px;font-size:16px;padding-left:6px}
.poi .src{font-size:12px;color:var(--ink-soft);font-weight:400;font-family:var(--font-sans)}
.poi .meta{color:var(--ink-soft);font-size:13px;padding-left:6px}
.poi p{padding-left:6px;margin:6px 0}
.tag{display:inline-block;background:#eef4f9;color:var(--sea-deep);font-size:12px;padding:2px 10px;border-radius:999px;margin:2px 4px 2px 0}
.actions{margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;padding-left:6px}
.actions .nav{display:inline-block;text-decoration:none;background:var(--sea);color:#fff;padding:6px 14px;border-radius:999px;font-size:13px;transition:all .15s}
.actions .nav:hover{background:var(--sea-deep);transform:translateY(-1px)}
.actions .nav[style*="b06ae0"],.actions .nav[style*="background:#b06ae0"]{background:#8b5cf6}
.actions .nav[style*="b06ae0"]:hover{background:#7c3aed}
.sources{font-size:12px;color:var(--ink-soft);padding-left:6px;margin-top:6px}
.sources a{color:var(--sea);text-decoration:none;margin-right:8px}
.srcdisabled{color:var(--ink-soft);margin-right:8px;border-bottom:1px dotted var(--ink-soft);cursor:not-allowed}

/* ===== 地图 ===== */
#mapwrap{position:sticky;top:70px;height:calc(100vh - 90px);min-height:420px;border-radius:var(--radius);overflow:hidden;border:1px solid var(--line);box-shadow:var(--shadow)}
#map{width:100%;height:100%}
.mlegend{position:absolute;top:10px;left:10px;z-index:20;background:var(--glass);backdrop-filter:blur(6px);border:1px solid var(--line);border-radius:10px;padding:6px 10px;font-size:11.5px;color:var(--ink-soft);box-shadow:0 4px 12px -6px rgba(18,48,61,.25);pointer-events:none}
.mlegend i{display:inline-block;width:14px;height:4px;border-radius:2px;margin-right:4px;vertical-align:middle}
.mlegend i.p{background:var(--sea)}
.mlegend i.l{background:var(--sea);opacity:.5}

/* ===== 地图标注 ===== */
.seqmarker{width:28px;height:28px;border-radius:50%;background:var(--sea);color:#fff;font-size:13px;font-weight:700;text-align:center;line-height:28px;box-shadow:0 0 0 2px #fff,0 2px 8px rgba(18,48,61,.3)}
.poilabel{font-size:12px;background:rgba(255,255,255,.94);border:1px solid var(--line);border-radius:8px;padding:2px 8px;color:var(--ink);white-space:nowrap;box-shadow:0 2px 6px -2px rgba(18,48,61,.2)}
.hotelmark{width:28px;height:28px;border-radius:50%;background:#8b5cf6;color:#fff;font-size:15px;text-align:center;line-height:28px;box-shadow:0 0 0 2px #fff,0 2px 8px rgba(18,48,61,.3)}

/* ===== 顺序导航底部栏（玻璃） ===== */
#navbar{position:sticky;bottom:10px;left:0;right:0;z-index:50;background:var(--glass);backdrop-filter:blur(12px);border:1px solid var(--line);border-radius:14px;padding:10px 14px;display:flex;flex-direction:column;gap:8px;box-shadow:0 8px 30px -12px rgba(18,48,61,.35);margin:0 4px}
#navbar .navhead{font-weight:700;font-size:14px;color:var(--ink);display:flex;align-items:center;gap:8px}
#navbar .navhead::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--dusk)}
#navbar .navtip{font-weight:400;color:var(--ink-soft);font-size:11.5px}
#navbar .chips{display:flex;gap:6px;flex-wrap:wrap}
#navbar .chip{font-size:12.5px;padding:5px 11px;border-radius:999px;border:1px solid var(--line);background:#fff;cursor:pointer;transition:all .15s}
#navbar .chip:hover{border-color:var(--sea)}
#navbar .chip.cur{background:var(--sea);color:#fff;border-color:var(--sea)}
#navbar .navctl{display:flex;gap:8px;align-items:center}
#navbar .navctl button{font-size:13px;padding:7px 14px;border-radius:10px;border:1px solid #bfdce6;background:#fff;color:var(--sea);cursor:pointer;transition:all .15s;font-family:var(--font-sans)}
#navbar .navctl button:hover{background:var(--sea);color:#fff}

/* ===== 手机端 ===== */
@media(max-width:960px){
  .topbar{flex-wrap:nowrap;overflow-x:auto;padding:10px 12px;margin:0 -14px 12px;scrollbar-width:none}
  .grid{grid-template-areas:"map" "content";grid-template-columns:1fr}
  .col-map{grid-area:map}
  #mapwrap{height:36vh;min-height:260px}
  #navbar{position:fixed;left:8px;right:8px;bottom:8px}
  #navbar .chips{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;-webkit-overflow-scrolling:touch}
  body{padding-bottom:96px}
  .poilist li{padding:8px 0 8px 24px}
}
@media(max-width:560px){
  .dayhead{gap:10px}
  .daynum{width:38px;height:38px;font-size:15px;border-radius:12px}
}
</style></head><body>
<header><div class='hwrap'>
  <h1>__TITLE__ 之旅</h1>
  <div class='sub'>__SUBTITLE__</div>
  <div class='metachips'>__META_CHIPS__</div>
</div></header>
<div class='container'>
  <div class='topbar' role='tablist' aria-label='栏目导航'>
    <button class='pill on' id='tab-trip' role='tab' aria-selected='true' aria-controls='panel-trip' data-panel='trip'>📅 行程</button>
    <button class='pill' id='tab-stays' role='tab' aria-selected='false' aria-controls='panel-stays' data-panel='stays'>🏨 住宿推荐</button>
    <button class='pill' id='tab-spots' role='tab' aria-selected='false' aria-controls='panel-spots' data-panel='spots'>📍 景点指南</button>
    <button class='pill' id='tab-food' role='tab' aria-selected='false' aria-controls='panel-food' data-panel='food'>🍜 餐饮指南</button>
    <button class='pill' id='tab-exp' role='tab' aria-selected='false' aria-controls='panel-exp' data-panel='exp'>🎨 特色体验</button>
    <button class='pill' id='tab-prep' role='tab' aria-selected='false' aria-controls='panel-prep' data-panel='prep'>🎒 出发前准备</button>
    <button class='pill' id='tab-tips' role='tab' aria-selected='false' aria-controls='panel-tips' data-panel='tips'>⚠️ 旅行提醒</button>
    <button class='pill' id='tab-srcs' role='tab' aria-selected='false' aria-controls='panel-srcs' data-panel='srcs'>📚 资料来源</button>
    <button class='pill' id='tab-import' role='tab' aria-selected='false' aria-controls='panel-import' data-panel='import'>📦 导入路线</button>
  </div>
  <div class='grid'>
    <div class='col-content'>
      <div id='panel-trip' class='panel active' role='tabpanel' aria-labelledby='tab-trip'>__DAYCARDS__
        <div id='restorehint' class='editable-hint' role='status' aria-live='polite' style='display:none'></div>
        <div class='editable-hint'>✏️ 行程可编辑：☰ 拖拽（或 ↑↓）调整当日顺序、支持跨天拖拽；「✕」把站点移出当日；在「景点指南 / 餐饮指南」里点 <b>+D1/+D2/+D3</b> 把任意点（含备选景点）加入某天；改动自动保存在本机浏览器，「↺ 恢复默认」一键还原。点选任意一天查看当日线路；住宿区域用紫色圈标出，不在逐日路线内。</div>
      </div>
      <div id='panel-spots' class='panel' role='tabpanel' aria-labelledby='tab-spots'><h2>📍 景点指南</h2>__POIHTML__</div>
      <div id='panel-food' class='panel' role='tabpanel' aria-labelledby='tab-food'><h2>🍜 餐饮指南</h2><div class='note'>__FOOD_PLACEHOLDER__</div></div>
      <div id='panel-stays' class='panel' role='tabpanel' aria-labelledby='tab-stays'><h2>🏨 住宿推荐（按区域）</h2>__HOTEL_PLACEHOLDER__</div>
      <div id='panel-exp' class='panel' role='tabpanel' aria-labelledby='tab-exp'><h2>🎨 当地特色体验</h2>__EXP_PLACEHOLDER__</div>
      <div id='panel-prep' class='panel' role='tabpanel' aria-labelledby='tab-prep'><h2>🎒 出发前准备</h2><div class='note'>__PREP_PLACEHOLDER__</div></div>
      <div id='panel-tips' class='panel' role='tabpanel' aria-labelledby='tab-tips'><h2>⚠️ 旅行提醒</h2><div class='note'>__TIPS_PLACEHOLDER__</div></div>
      <div id='panel-srcs' class='panel' role='tabpanel' aria-labelledby='tab-srcs'><h2>📚 资料来源（__SRC_COUNT__ 条）</h2>__SRC_PLACEHOLDER__</div>
      <div id='panel-import' class='panel' role='tabpanel' aria-labelledby='tab-import'><h2>📦 把行程导入高德地图 / 旅行软件</h2>__IMPORT_PLACEHOLDER__</div>
    </div>
    <div class='col-map'><div id='mapwrap'><div class='mlegend'><i class='p'></i>当日路线 · <i class='l'></i>途经点 · <span style='color:#8b5cf6'>🏨 住宿区域</span></div><div id='mapnotice' class='mlegend' role='status' aria-live='polite' style='display:none;left:10px;top:38px;color:#a33'></div><div id='map' role='img' aria-label='行程地图：显示当日路线与站点编号'></div></div></div>
  </div>
</div>
<script src='https://webapi.amap.com/maps?v=2.0&key=__AMAPKEY__'></script>
<script>
window.__DAYS__ = __MAPDAYS__;
window.__HOTELS__ = __HOTELS_JSON__;
window.__TRIP_ID__ = __TRIP_ID_JSON__;
// ===== 行程状态：__DAYS__ 为唯一数据源（顺序/成员可编辑） =====
var ENT = {};                                    // id -> {id,name,lng,lat,time}
var ORIG = {};                                   // 初始快照，供「恢复默认」
function escH(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function escA(s){ return escH(s).replace(/"/g,'&quot;').replace(/'/g,'&#39;'); }
function reSeq(){ for(var d in window.__DAYS__){ (window.__DAYS__[d]||[]).forEach(function(p,i){ p.seq=i+1; }); } }
var droppedPids = 0;                             // 恢复时本页已不存在的 pid 数量
(function initState(){
  for(var d in window.__DAYS__){ (window.__DAYS__[d]||[]).forEach(function(p){ ENT[p.id]=p; }); }
  document.querySelectorAll('.poi[data-pid]').forEach(function(el){
    var pid=el.getAttribute('data-pid'); if(ENT[pid]) return;
    ENT[pid]={id:pid,name:el.getAttribute('data-name')||pid,lng:el.getAttribute('data-lng'),lat:el.getAttribute('data-lat'),time:''};
  });
  ORIG=JSON.parse(JSON.stringify(window.__DAYS__));
  try{
    var raw=localStorage.getItem('dayplan::'+window.__TRIP_ID__);
    if(raw){ var s=JSON.parse(raw);
      if(s && s.v===1 && s.days){ for(var d2 in s.days){
        if(!window.__DAYS__[d2]) continue;
        window.__DAYS__[d2]=(s.days[d2]||[]).map(function(x){
          if(ENT[x.pid]) return Object.assign({},ENT[x.pid],{time:x.time||''});
          droppedPids++; return null;
        }).filter(Boolean);
      } }
    }
  }catch(e){}
  if(droppedPids>0){
    var rh=document.getElementById('restorehint');
    if(rh){ rh.style.display='block';
      rh.textContent='已从本机恢复上次的行程编辑，但有 '+droppedPids+' 个站点在本页已不存在（数据已更新），已自动丢弃。'; }
  }
  reSeq();
})();
var mp = null;
try{ if(window.AMap) mp = new AMap.Map('map',{zoom:11,center:(__MAP_CENTER__||undefined)}); }catch(e){ mp=null; }
if(!mp){ mapNotice('高德地图未加载（网络或 Key 域名原因）。行程编辑与各站点「导航」按钮不受影响。'); }
// 手机端地图兜底：高德脚本加载失败 / 初始化异常时给出提示，并延迟重绘保证容器尺寸稳定
function mapNotice(msg){ var n=document.getElementById('mapnotice'); if(n){ n.style.display='block'; n.textContent=msg; } }
window.addEventListener('error',function(e){
  if(e.target && e.target.tagName==='SCRIPT' && /webapi[.]amap/.test(e.target.src||'')){ mapNotice('高德地图脚本加载失败（网络或 Key 域名未授权）。仍可点各站点「导航」按钮直达高德。'); }
},true);
setTimeout(function(){
  if(!window.AMap){ mapNotice('高德地图未加载（通常为 Key 安全域名未包含本站，或网络原因）。仍可点各站点「导航」按钮直达高德。'); return; }
  try{ if(window.AMap.Map && typeof drawDay==='function'){ drawDay(activeDay); } }catch(err){}
},2500);
setTimeout(function(){
  if(window.AMap && mp && mp.getContainer && mp.getContainer().clientHeight===0){ try{ mp.resize && mp.resize(); }catch(err){} }
},600);
var routeLayers=[], markerLayers=[], activeDay=1;
function navUrl(p){ return 'https://uri.amap.com/navigation?to='+p.lng+','+p.lat+','+encodeURIComponent(p.name)+'&mode=car&callnative=1'; }
function clearLayers(){ routeLayers.concat(markerLayers).forEach(function(l){l.setMap&&l.setMap(null)}); routeLayers=[]; markerLayers=[]; }
function drawDay(d){
  clearLayers();
  var pts=(window.__DAYS__[d]||[]).filter(function(p){return p&&p.lat});
  document.querySelectorAll('.daycard').forEach(function(c){ c.classList.toggle('on', +c.dataset.day===d); });
  renderNavbar(d, pts);
  if(!mp || pts.length===0) return;
  if(pts.length===1){
    var m1=new AMap.Marker({position:[pts[0].lng,pts[0].lat],zIndex:120,content:'<div class="seqmarker">'+pts[0].seq+'</div>',offset:new AMap.Pixel(-14,-14)});
    m1.setMap(mp); markerLayers.push(m1);
    var l1=new AMap.Text({position:[pts[0].lng,pts[0].lat],content:'<div class="poilabel">'+(pts[0].seq+'. '+escH(pts[0].name))+'</div>',offset:new AMap.Pixel(0,12),zIndex:130});
    l1.setMap(mp); markerLayers.push(l1);
    mp.setFitView(markerLayers); return;
  }
  var path=pts.map(function(p){return [p.lng,p.lat]});
  var poly=new AMap.Polyline({path:path,strokeColor:'#0e7490',strokeWeight:6,strokeOpacity:.9,lineJoin:'round',borderWeight:2,strokeStyle:'solid'});
  poly.setMap(mp); routeLayers.push(poly);
  pts.forEach(function(p){
    var m=new AMap.Marker({position:[p.lng,p.lat],zIndex:120,content:'<div class="seqmarker" data-name="'+escA(p.name)+'">'+p.seq+'</div>',offset:new AMap.Pixel(-14,-14)});
    m.setMap(mp); markerLayers.push(m);
    var lb=new AMap.Text({position:[p.lng,p.lat],content:'<div class="poilabel">'+(p.seq+'. '+escH(p.name))+'</div>',offset:new AMap.Pixel(0,12),zIndex:130});
    lb.setMap(mp); markerLayers.push(lb);
  });
  mp.setFitView([poly]);
}
function renderNavbar(d, pts){
  var bar=document.getElementById('navbar'); if(!bar) return;
  var html='<div class="navhead">Day '+d+' 顺序导航 <span class="navtip">点站点直达高德 · 下一站自动前进</span></div>';
  html+='<div class="chips">';
  pts.forEach(function(p,i){ html+='<button class="chip" data-i="'+i+'">'+p.seq+'. '+escH(p.name)+'</button>'; });
  html+='</div><div class="navctl"><button id="prevStop">上一站</button><button id="nextStop">下一站</button></div>';
  bar.innerHTML=html;
  var chips=bar.querySelectorAll('.chip');
  chips.forEach(function(c){ c.addEventListener('click',function(){ window.open(navUrl(pts[+c.dataset.i]),'_blank','noopener,noreferrer'); }); });
  var cur=0;
  function hi(i){ cur=i; chips.forEach(function(c,j){ c.classList.toggle('cur', j===i); }); }
  hi(0);
  bar.querySelector('#prevStop').addEventListener('click',function(){ if(cur>0) hi(cur-1); });
  bar.querySelector('#nextStop').addEventListener('click',function(){ if(cur<pts.length-1){ hi(cur+1); } window.open(navUrl(pts[cur]),'_blank','noopener,noreferrer'); });
}
var dayCards=document.querySelectorAll('.daycard');
dayCards.forEach(function(c){
  c.addEventListener('click',function(){activeDay=+c.dataset.day;drawDay(activeDay);});
  c.addEventListener('keydown',function(ev){
    if(ev.key!=='Enter'&&ev.key!==' '&&ev.key!=='Spacebar') return;
    if(ev.target!==c) return;                     // 不抢卡片内按钮/链接的键盘操作
    ev.preventDefault(); activeDay=+c.dataset.day; drawDay(activeDay);
  });
});
drawDay(1);
var hotelLayer=[];
(window.__HOTELS__||[]).forEach(function(h){
  if(!h.lat || !h.lng || !mp) return;
  var c=new AMap.Circle({center:[h.lng,h.lat],radius:h.radius||800,strokeColor:'#8b5cf6',strokeWeight:2,strokeOpacity:.6,fillColor:'#8b5cf6',fillOpacity:.16,zIndex:100});
  c.setMap(mp); hotelLayer.push(c);
  var m=new AMap.Marker({position:[h.lng,h.lat],zIndex:110,content:'<div class="hotelmark">🏨</div>',offset:new AMap.Pixel(-14,-14)});
  m.setMap(mp); hotelLayer.push(m);
  var lb=new AMap.Text({position:[h.lng,h.lat],content:'<div class="poilabel" style="border-color:#e0ccff;background:#faf5ff">🏨 '+escH(h.name)+'</div>',offset:new AMap.Pixel(0,16),zIndex:115});
  lb.setMap(mp); hotelLayer.push(lb);
  var _h=(function(hn){ return function(){ window.open('https://uri.amap.com/navigation?to='+h.lng+','+h.lat+','+encodeURIComponent(hn)+'&mode=car&callnative=1','_blank','noopener,noreferrer'); }; })(h.name);
  m.on('click',_h); lb.on('click',_h); c.on('click',_h);
});
// ===== 行程编辑器：顺序调整 / 跨天移动 / 任意点加入某天 =====
function saveState(){ try{
  var s={v:1,days:{}};
  for(var d in window.__DAYS__){ s.days[d]=(window.__DAYS__[d]||[]).map(function(p){ return {pid:p.id,time:p.time||''}; }); }
  localStorage.setItem('dayplan::'+window.__TRIP_ID__, JSON.stringify(s));
}catch(e){} }
function refreshChips(){
  document.querySelectorAll('.addbtn').forEach(function(b){
    var inDay=(window.__DAYS__[b.dataset.day]||[]).some(function(p){ return p.id===b.dataset.pid; });
    b.classList.toggle('in',inDay);
    b.textContent=inDay?'✓D'+b.dataset.day:'+'+'D'+b.dataset.day;
  });
}
function renderDayList(d){
  var card=document.querySelector(".daycard[data-day='"+d+"']"); if(!card) return;
  var ol=card.querySelector('.poilist'); if(!ol) return;
  var arr=window.__DAYS__[d]||[];
  if(!arr.length){
    ol.innerHTML="<li class='empty'>当日暂无站点：去「景点指南 / 餐饮指南」点 +D"+escH(d)+" 加入，或从其他日期拖拽过来</li>";
  }else{
    ol.innerHTML=arr.map(function(p,i){
      var time=p.time?"<b>"+escH(p.time)+"</b>":"<b style='color:#b9c6cd'>时间自定</b>";
      return "<li data-idx='"+i+"' data-pid='"+escA(p.id)+"'>"
        +"<span class='drag' title='拖拽排序（可跨天）'>☰</span>"+time
        +" <a class='nm' href='"+escA(navUrl(p))+"' target='_blank' rel='noopener noreferrer'>"+(i+1)+". "+escH(p.name)+"</a>"
        +"<span class='ops'>"
        +"<button data-op='up' title='上移'>↑</button>"
        +"<button data-op='down' title='下移'>↓</button>"
        +"<button data-op='del' title='移出当日'>✕</button>"
        +"</span></li>";
    }).join('');
  }
  refreshChips();
}
function afterChange(d){ reSeq(); renderDayList(d); saveState(); if(+d===activeDay) drawDay(activeDay); }
function opMove(d,i,dir){ var a=window.__DAYS__[d]; if(!a) return; var j=i+dir; if(j<0||j>=a.length) return; var t=a[i]; a[i]=a[j]; a[j]=t; afterChange(d); }
function opDel(d,i){ var a=window.__DAYS__[d]; if(!a) return; a.splice(i,1); afterChange(d); }
function opAdd(pid,d){ if((window.__DAYS__[d]||[]).some(function(p){ return p.id===pid; })) return;
  var e=ENT[pid]; if(!e) return;
  if(!window.__DAYS__[d]) window.__DAYS__[d]=[];
  window.__DAYS__[d].push(Object.assign({},e,{time:''})); afterChange(d); }
function opReset(d){ if(!ORIG[d]) return;
  window.__DAYS__[d]=ORIG[d].map(function(p){ return Object.assign({},p); }); afterChange(d); }
function moveItem(sd,si,td,tj){
  var sa=window.__DAYS__[sd]; if(!sa||si<0||si>=sa.length) return;
  var it=sa.splice(si,1)[0];
  var ta=(window.__DAYS__[td]=window.__DAYS__[td]||[]);
  if(sd===td&&si<tj) tj-=1;
  ta.splice(Math.max(0,Math.min(tj,ta.length)),0,it);
  afterChange(td);
  if(sd!==td){ reSeq(); renderDayList(sd); saveState(); }
}
// 全站事件委托：加行程 / 上下移 / 移出 / 恢复默认
document.addEventListener('click',function(ev){
  var t=ev.target;
  if(t.classList&&t.classList.contains('addbtn')){ ev.stopPropagation();
    var pid=t.dataset.pid, d=t.dataset.day, arr=window.__DAYS__[d]||[];
    for(var k=0;k<arr.length;k++){ if(arr[k].id===pid){ opDel(d,k); return; } }
    opAdd(pid,d);
    return; }
  var btn=t.closest?t.closest('.ops button'):null;
  if(btn){ ev.stopPropagation();
    var li=btn.closest('li'), card=btn.closest('.daycard');
    var i=+li.dataset.idx, d=card.dataset.day;
    if(btn.dataset.op==='up') opMove(d,i,-1);
    else if(btn.dataset.op==='down') opMove(d,i,1);
    else opDel(d,i);
    return; }
  var rb=t.closest?t.closest('.resetbtn'):null;
  if(rb){ ev.stopPropagation(); opReset(rb.dataset.day); }
});
// 指针拖拽（鼠标/触屏通用）：按住 ☰ 移到目标站松手即落位，同日排序或跨日移动
var pdrag=null; // {d,i,srcLi,curLi}
function pdragCleanup(){
  document.querySelectorAll('.pdragging').forEach(function(x){ x.classList.remove('pdragging'); });
  document.querySelectorAll('.dropbefore').forEach(function(x){ x.classList.remove('dropbefore'); });
}
document.addEventListener('pointerdown',function(ev){
  if(!ev.isPrimary || (ev.pointerType==='mouse' && ev.button!==0)) return;
  var h=ev.target.closest?ev.target.closest('.daycard .poilist li .drag'):null; if(!h) return;
  var li=h.closest('li[data-idx]');
  pdrag={d:li.closest('.daycard').dataset.day, i:+li.dataset.idx, srcLi:li, curLi:null};
  li.classList.add('pdragging');
  try{ h.setPointerCapture(ev.pointerId); }catch(e){}
  ev.preventDefault();
});
document.addEventListener('pointermove',function(ev){
  if(!pdrag) return;
  var el=document.elementFromPoint(ev.clientX,ev.clientY);
  var li=el&&el.closest?el.closest('.daycard .poilist li[data-idx]'):null;
  document.querySelectorAll('.dropbefore').forEach(function(x){ if(x!==li) x.classList.remove('dropbefore'); });
  if(li && li!==pdrag.srcLi) li.classList.add('dropbefore');
  pdrag.curLi=li;
});
function pdragFinish(apply){
  if(!pdrag) return;
  var st=pdrag; pdrag=null;
  pdragCleanup();
  if(apply && st.curLi && st.curLi!==st.srcLi){
    moveItem(st.d, st.i, st.curLi.closest('.daycard').dataset.day, +st.curLi.dataset.idx);
  }
}
document.addEventListener('pointerup',function(){ pdragFinish(true); });
document.addEventListener('pointercancel',function(){ pdragFinish(false); });
(function initEditor(){
  for(var d in window.__DAYS__){ renderDayList(d); }
  if(window.__DAYS__[activeDay] && window.__DAYS__[activeDay].length!==document.querySelectorAll('#daylist-'+activeDay+' li[data-idx]').length) drawDay(activeDay);
})();
var btns=document.querySelectorAll('.topbar .pill');
btns.forEach(function(b){b.addEventListener('click',function(){
  btns.forEach(function(x){x.classList.remove('on');x.setAttribute('aria-selected','false');});
  b.classList.add('on');b.setAttribute('aria-selected','true');
  document.querySelectorAll('.panel').forEach(function(p){p.classList.remove('active')});
  document.getElementById('panel-'+b.dataset.panel).classList.add('active');
  // 地图与顺序导航仅在「行程」栏显示；其他栏目隐藏地图列让内容占满
  var showMap=(b.dataset.panel==='trip');
  var grid=document.querySelector('.grid'); if(grid){ grid.classList.toggle('no-map', !showMap); }
  var bar=document.getElementById('navbar'); if(bar){ bar.style.display=showMap?'flex':'none'; }
  if(showMap){ setTimeout(function(){ try{ if(window.AMap){ mp.resize&&mp.resize(); drawDay(activeDay);} }catch(e){} },60); }
});});
</script>
<div id='navbar'></div>
</body></html>"""

_KEY_WARNED = False


def _amap_key_guard(strict=False):
    """Key 为空时向 stderr 告警（页面仍可构建，地图区走 #mapnotice 降级提示）；
    strict=True（命令行入口）且处于 CI 时直接失败，避免静默发布无地图站点。
    注意：CI 判定只在 __main__ 里生效，模块导入与 fill_demo() 调用保持无副作用（测试可用）。"""
    global _KEY_WARNED
    if AMAP_JKEY:
        return
    if not _KEY_WARNED:
        _KEY_WARNED = True
        print("警告：未设置环境变量 AMAP_JS_KEY，页面将不加载高德地图（地图区域显示降级提示）。",
              file=sys.stderr)
    if strict and os.environ.get("CI"):
        print("CI 环境缺少 AMAP_JS_KEY secret，请到仓库 Settings → Secrets 添加", file=sys.stderr)
        sys.exit(1)


def _inject_runtime(html, trip_id, map_center):
    """注入运行期占位符：行程 ID（localStorage 键）、地图初始中心、高德脚本。"""
    html = html.replace("__TRIP_ID_JSON__", _json_for_script(trip_id))
    html = html.replace("__MAP_CENTER__", _json_for_script(map_center))
    html = html.replace("__AMAPKEY__", urllib.parse.quote(AMAP_JKEY, safe=""))
    if not AMAP_JKEY:
        # 无 Key 时不加载高德脚本；地图区由 JS 走 #mapnotice 降级提示
        html = re.sub(r"<script src='https://webapi\.amap\.com/maps[^>]*></script>", "", html)
    return html


def _trip_id(meta, fpath):
    """稳定的行程 ID（localStorage 键用）：meta.slug + meta.dates[0]；
    slug 缺失时退回文件名，保证不同行程的编辑状态互不串。"""
    slug = str(meta.get("slug") or "").strip()
    if not slug:
        slug = os.path.splitext(os.path.basename(fpath))[0]
    dates = meta.get("dates") or []
    first = str(dates[0]) if dates else ""
    return f"{slug}-{first}" if first else slug


def _map_center(by_id, itinerary, hotel_pts):
    """地图初始中心：首日第一个有坐标的点；没有则取住宿点中心；都没有返回 None。"""
    for d in sorted(itinerary):
        for it in itinerary[d].get("items", []) or []:
            p = by_id.get(it.get("poiId"))
            if p and p.get("lng") and p.get("lat"):
                return [p["lng"], p["lat"]]
    if hotel_pts:
        n = len(hotel_pts)
        return [sum(h["lng"] for h in hotel_pts) / n, sum(h["lat"] for h in hotel_pts) / n]
    return None


def fill_demo():
    global _NDAYS
    _amap_key_guard()
    files = glob.glob(os.path.join(TRIP_DIR, "trip-*.json"))
    files.sort(key=_render_order)
    if not files:
        # 模板模式：无行程数据时输出说明页
        os.makedirs(SITE_DIR, exist_ok=True)
        html = HTML_TEMPLATE.replace("__TITLE__", "旅行规划模板") \
            .replace("__SUBTITLE__", "还没有行程数据：请让 Agent 按 travel-research 流程生成 data/trips/trip-*.json 后重新运行本脚本") \
            .replace("__META_CHIPS__", "") \
            .replace("__DAYCARDS__", "<div class='card note'>没有可显示的行程。⌛ 使用方法见仓库 README：配置高德 Key → Agent 调研 → scripts/amap/route_fill.py → export_routes.py → 本脚本构建。</div>") \
            .replace("__MAPDAYS__", "{}") \
            .replace("__POIHTML__", "<div class='note'>—</div>") \
            .replace("__FOOD_PLACEHOLDER__", "—").replace("__EXP_PLACEHOLDER__", "—") \
            .replace("__HOTEL_PLACEHOLDER__", "—").replace("__HOTELS_JSON__", "[]") \
            .replace("__PREP_PLACEHOLDER__", "—").replace("__TIPS_PLACEHOLDER__", "—") \
            .replace("__SRC_PLACEHOLDER__", "—").replace("__SRC_COUNT__", "0") \
            .replace("__IMPORT_PLACEHOLDER__", "—")
        html = _inject_runtime(html, "template", None)
        with open(os.path.join(SITE_DIR, "index.html"), "w", encoding="utf-8") as f:
            f.write(html)
        print("模板模式：无 trip 数据，已生成说明页")
        return

    _primaries = [f for f in files if _wants_primary(f)]
    # index.html 归属：有 primary 时取排序最后的一个；都没有 primary 则取排序最后者（沿用「最新者占主页」旧行为）
    _index_file = _primaries[-1] if _primaries else files[-1]
    for f in files:
        trip = _load_trip(f)
        os.makedirs(SITE_DIR, exist_ok=True)
        meta = trip["meta"]
        title = meta["destination"]
        slug = meta.get("slug", "")
        dates = meta["dates"]
        prefs = meta.get("preferences") or []
        subtitles = (f"{title} · {meta['days']}天 · 出发{meta.get('departureCity','')} "
                     f"· {meta.get('travelers','')} · {'/'.join(str(x) for x in prefs)}")
        metachips = "".join(
            f"<span class='metachip'><b>{esc(k)}</b> {esc(v)}</span>"
            for k, v in [
                ("游玩", f"{meta['days']} 天"),
                ("日期", str(dates[0]) + " ~ " + str(dates[-1])),
                ("出发", meta.get("departureCity", "")),
                ("人数", meta.get("travelers", "")),
                ("预算", meta.get("budget", "")),
            ])
        if prefs:
            metachips += "<span class='metachip'><b>偏好</b> " + esc(" / ".join(str(x) for x in prefs)) + "</span>"
        metachips += "<span class='metachip'><b>节奏</b> " + esc(meta.get('pace', '')) + "</span>"
        pois = trip["pois"]
        restaurants = trip.get("restaurants") or []
        experiences = trip.get("experiences") or []
        hotels = trip.get("hotels") or []
        by_id = {p.get("id"): p for p in pois if isinstance(p, dict) and p.get("id")}
        by_id.update({p.get("id"): p for p in restaurants if isinstance(p, dict) and p.get("id")})
        by_id.update({p.get("id"): p for p in hotels if isinstance(p, dict) and p.get("id")})
        itinerary = {}
        for d in trip["itinerary"]:
            if not isinstance(d, dict) or d.get("day") is None:
                continue
            try:
                itinerary[int(d["day"])] = d
            except (TypeError, ValueError):
                print(f"警告：{f} 里有 day 字段不是数字的日程条目，已跳过", file=sys.stderr)
        _NDAYS = len(itinerary)
        # 把 source 挂到 pois
        srcmap = {s.get("id"): s for s in (trip.get("sources") or []) if isinstance(s, dict) and s.get("id")}
        for p in pois:
            p["sources"] = [srcmap[sid] for sid in (p.get("sourceIds") or []) if sid in srcmap]
        # 各栏目内容的占位（可选字段缺失时用空默认值继续）
        tips = trip.get("tips") or {}
        bookings = tips.get("bookings") or []
        ts_list = tips.get("transportSchedules") or []
        weather_advice = (tips.get("weather") or {}).get("advice", "")
        packing = tips.get("packing") or []
        safety = tips.get("safety") or []
        customs = tips.get("customs") or []
        prep_html = "\n".join(f"• <b>{esc(b.get('item',''))}</b>：{esc(b.get('how',''))}（{esc(b.get('deadline',''))}）" for b in bookings)
        ts_html = "\n".join(f"• {esc(t.get('line',''))} — {esc(t.get('note',''))}" for t in ts_list)
        tips_html = ("<h3>天气与打包</h3>· " + esc(weather_advice) + "<br>"
                     + " / ".join(esc(x) for x in packing)
                     + "<h3>需预约</h3>" + prep_html + "<h3>本地交通</h3>" + ts_html
                     + "<h3>安全/风俗</h3>" + "<br>".join("· " + esc(x) for x in list(safety) + list(customs)))
        food_html = " / ".join(f"{esc(r.get('name',''))}（{esc(r.get('type',''))}，约¥{esc(r.get('avgPrice',''))}）" for r in restaurants)
        r_html = "\n".join(poi_card({**r, "category": "restaurant", "address": r.get("area", ""), "ticketPrice": f"人均约¥{r.get('avgPrice','')}", "openHours": r.get("dianpingKeyword", ""), "sources": [srcmap[sid] for sid in (r.get("sourceIds") or []) if sid in srcmap]}, route_url()) for r in restaurants)
        exp_html = "\n".join(f"<div class='card'><h3>{esc(e.get('name',''))}</h3><div class='meta'>{esc(e.get('where',''))} · {esc(e.get('durationMin',''))}分钟 · {esc(e.get('price',''))}</div><p>{esc('需预约' if e.get('bookingRequired') else '无需预约')}{' · 预约入口:'+esc(e.get('bookingLink','')) if e.get('bookingLink') else ''} · 适合：{esc(e.get('bestFor',''))}</p></div>" for e in experiences)
        # 住宿推荐：卡片 + 地图常显数据
        hotel_cards = []
        hotel_pts = []
        for h in hotels:
            if not (h.get("lng") and h.get("lat")):
                continue
            hname = str(h.get("name", ""))
            hotel_pts.append({"name": hname, "lng": h["lng"], "lat": h["lat"], "radius": h.get("radius", 800)})
            badge = " ⭐推荐" if h.get("recommend") else ""
            srcs = "".join(_src_link(srcmap[sid], 30, "📎 ") for sid in (h.get("sourceIds") or []) if sid in srcmap)
            nav = _nav_html(h, route_url())
            if h.get("poiId"):
                fav = (f"<a class='nav' style='background:#b06ae0' href='https://uri.amap.com/poidetail?poiid="
                       f"{urllib.parse.quote(str(h['poiId']))}&callnative=1&src=travelsite' target='_blank' "
                       f"rel='noopener noreferrer'>⭐ 收藏</a>")
            else:
                fav = (f"<a class='nav' style='background:#b06ae0' href='https://uri.amap.com/marker?position="
                       f"{h['lng']},{h['lat']}&name={urllib.parse.quote(hname)}&src=travelsite&coordinate=gaode' "
                       f"target='_blank' rel='noopener noreferrer'>📍 详情</a>")
            best = f"<div class='meta'>适合：{esc(h.get('bestFor',''))} · {esc(h.get('priceRange',''))}</div>"
            subs = ""
            if h.get("subHotels"):
                subs = "<div class='meta' style='color:#7b56a0'>候选示例：</div><p style='font-size:13px;color:#556'>" + " / ".join(esc(x) for x in h["subHotels"]) + "</p>"
            hotel_cards.append(f"<article class='poi'><h3>🏠 {esc(hname)}{badge} <span class='src'>{esc('区域')}</span></h3>"
                               f"<div class='meta'>{esc(h.get('area',''))}</div>{best}"
                               f"<p>{esc(h.get('notes',''))}</p>{subs}"
                               f"<div class='actions'>{nav} {fav}</div><div class='sources'>{srcs}</div></article>")
        hotels_html = "\n".join(hotel_cards) if hotel_cards else "<div class='note'>暂无住宿推荐数据。</div>"
        hotels_json = _json_for_script(hotel_pts)
        html = (HTML_TEMPLATE.replace("__TITLE__", esc(title)).replace("__SUBTITLE__", esc(subtitles))
                .replace("__META_CHIPS__", metachips)
                .replace("__POIHTML__", "\n".join(poi_card(p, route_url()) for p in pois)))
        # 逐日卡片
        daycards = []
        for d in sorted(itinerary):
            day = itinerary[d]
            blocks = []
            for it in day.get("items", []) or []:
                p = by_id.get(it.get("poiId"))
                if not p:
                    continue
                blocks.append(f"<li><b>{esc(it.get('time',''))}</b> {esc(p.get('name',''))}"
                              f"{_nav_html(p, route_url(), cls='nav-mini', label='导航', missing_label='待回填坐标')}</li>")
            dr = day.get("dailyRoute") or {}
            routeinfo = " / ".join([str(x) for x in [
                f"约{dr['distanceKm']} km" if dr.get("distanceKm") is not None else "",
                f"约{dr['durationMin']} min" if dr.get("durationMin") is not None else "",
                dr.get('mode')] if x])
            daycards.append(f"""
            <section class='daycard' id='day-{d}' data-day='{d}' tabindex='0'>
              <div class='dayhead'>
                <div class='daynum'>D{d}</div>
                <div class='dh-txt'>
                  <h2>{esc(day.get('theme',''))}</h2>
                  <div class='daymeta'>{esc(day.get('date',''))} · {esc(day.get('area',''))} · {esc(routeinfo)}</div>
                </div>
                <button class='resetbtn' data-day='{d}' type='button' title='撤销本日所有手动调整'>↺ 恢复默认</button>
              </div>
              <ol class='poilist' id='daylist-{d}'>{''.join(blocks)}</ol>
              <p class='notes'>{esc(day.get('notes',''))}</p>
            </section>""")
        html = html.replace("__DAYCARDS__", "\n".join(daycards))
        # 地图数据
        def mkmapdays():
            out = {}
            for d in sorted(itinerary):
                pts = []
                for it in itinerary[d].get("items", []) or []:
                    p = by_id.get(it.get("poiId"))
                    if p and p.get("lng") and p.get("lat"):
                        pts.append({"id": p.get("id", ""), "name": p.get("name", ""),
                                    "lng": p["lng"], "lat": p["lat"], "time": it.get("time", "")})
                out[d] = pts
            return out
        html = html.replace("__MAPDAYS__", _json_for_script(mkmapdays()))
        html = html.replace("__FOOD_PLACEHOLDER__", food_html + "<p style='margin-top:8px'>共 " + str(len(restaurants)) + " 家候选（坐标来自高德 POI，人均为估算）</p><div style='margin-top:10px'>" + r_html + "</div>")
        html = html.replace("__EXP_PLACEHOLDER__", exp_html)
        html = html.replace("__HOTEL_PLACEHOLDER__", hotels_html)
        html = html.replace("__HOTELS_JSON__", hotels_json)
        html = html.replace("__PREP_PLACEHOLDER__", prep_html + "<h3>本地交通</h3>" + ts_html)
        html = html.replace("__TIPS_PLACEHOLDER__", tips_html)
        # 资料来源面板
        all_sources = [s for s in (trip.get("sources") or []) if isinstance(s, dict)]
        vids = [s for s in all_sources if s.get("type") == "video"]
        posts = [s for s in all_sources if s.get("type") == "post"]
        def src_rows(group):
            # href 走 _safe_url 白名单：非 http(s)（含相对路径 / javascript: / data:）降级为不可点击文本
            return "\n".join(f"<li>{_src_link(s, 46)} <span style='color:#5f6f7d'>{esc(s.get('author',''))} {esc('♥'+str(s.get('likes'))) if s.get('likes') else ''}{esc(' · '+str(s.get('play'))) if s.get('play') else ''}</span></li>" for s in group)
        src_html = f"<h3>B站视频（{len(vids)}）</h3><ol class='poilist'>{src_rows(vids)}</ol><h3>小红书帖子（{len(posts)}）</h3><ol class='poilist'>{src_rows(posts)}</ol>"
        html = html.replace("__SRC_PLACEHOLDER__", src_html).replace("__SRC_COUNT__", str(len(all_sources)))
        # 导入路线面板（分日 KML/GPX + 逐段导航 + 说明）
        import_html = []
        EXP = os.path.join(SITE_DIR, "export")
        _slug_warned = False
        def files_list(kind):
            """只读列出 site/export/ 里属于本行程的导出物。
            slug 为空时无法精确匹配 —— 明确警告并给出可见提示，不退回「列出所有行程的文件」。"""
            nonlocal _slug_warned
            if not slug:
                if not _slug_warned:
                    _slug_warned = True
                    print(f"警告：{f} 的 meta.slug 为空，无法精确匹配 site/export/ 导出物，导入面板不列出文件",
                          file=sys.stderr)
                return "<span class='note'>本行程缺少 meta.slug，无法匹配导出物。</span>"
            rows = []
            if os.path.isdir(EXP):  # 只读：只 listdir + getsize，绝不删除/覆盖导出物
                for fn in sorted(os.listdir(EXP)):
                    if kind and not fn.endswith(kind): continue
                    if not fn.endswith((".kml", ".gpx")): continue
                    if not re.match(rf"^trip-{re.escape(slug)}(?:-day\d+)?\.", fn): continue  # 只列当前行程的导出物
                    size = os.path.getsize(os.path.join(EXP, fn)) // 1024
                    rows.append(f"<a class='nav' style='margin:3px 8px 3px 0' href='export/{esc(fn)}' download>⬇️ {esc(fn)}（{size}KB）</a>")
            return "".join(rows)
        # 分日 KML/GPX + 总的
        import_html.append("<h3>① 把路线图存进高德（KML 分日 / GPX 通用）</h3>")
        import_html.append("<div style='line-height:1.9'>" + files_list(".kml") + "</div>")
        import_html.append("<div style='line-height:1.9'>" + files_list(".gpx") + "</div>")
        import_html.append("<p style='color:#c00;font-size:12px'><b>重要提醒：</b>高德 App 的『轨迹导入』把文件当<u>运动轨迹</u>解析，<b>只显示一条路线、不显示各景点名称</b>（你在截图中看到的就是这个）。要带地名+编号的线路图，请直接用本站『行程』页的地图（已给每个点加编号与名称，可点站导航）。KML 导入仅适合把整条路线存进『足迹』参考。</p>")
        # 逐段导航（每一段）
        import_html.append("<h3>② 逐段导航（每段一个高德入口）</h3>")
        for d in sorted(itinerary):
            pts = []
            for it in itinerary[d].get("items", []) or []:
                p = by_id.get(it.get("poiId"))
                if p and p.get("lng") and p.get("lat"):
                    pts.append(p)
            if len(pts) < 2: continue
            import_html.append(f"<div class='card' style='padding:10px'><b>Day{d} · {esc(itinerary[d].get('date',''))}</b>")
            import_html.append("<ol class='poilist' style='font-size:13px'>")
            for i in range(len(pts) - 1):
                a, b = pts[i], pts[i + 1]
                an, bn = str(a.get('name', '')), str(b.get('name', ''))
                uri = (f"https://uri.amap.com/navigation?from={a['lng']},{a['lat']},{urllib.parse.quote(an)}"
                       f"&to={b['lng']},{b['lat']},{urllib.parse.quote(bn)}&mode=car&callnative=1")
                import_html.append(f"<li><b>{i+1}. {esc(an)}</b> → <b>{i+2}. {esc(bn)}</b> "
                                   f"<a href='{esc(uri)}' target='_blank' rel='noopener noreferrer'>🚗 高德导航</a></li>")
            import_html.append("</ol></div>")
        # ③ 收藏到高德（官方可行方式：详情页逐点收藏）
        import_html.append("<h3>③ 📌 把点位收藏进高德（官方方式，逐点确认）</h3>")
        import_html.append("<p style='color:#556;font-size:13px'>高德不允许第三方直接写入收藏夹；官方支持的做法是：点下面的按钮 → 高德打开该地点<b>详情页</b> → 点信息卡的<b>⭐ 收藏</b>按钮（需登录高德账号，收藏会同步到手机）。逐点点完即全部入你的收藏。</p>")
        fav_points = []
        for grp_key in ("pois", "hotels", "restaurants"):
            for p in (trip.get(grp_key) or []):
                if not (p.get("lng") and p.get("lat")):
                    continue
                nm = str(p.get("name", ""))
                pid = p.get("poiId") or ""
                if pid:
                    uri = f"https://uri.amap.com/poidetail?poiid={urllib.parse.quote(str(pid))}&callnative=1&src=travelsite"
                    btn = f"<a href='{esc(uri)}' target='_blank' rel='noopener noreferrer'>⭐ 收藏：{esc(nm)}</a>"
                else:
                    uri = f"https://uri.amap.com/marker?position={p['lng']},{p['lat']}&name={urllib.parse.quote(nm)}&src=travelsite&coordinate=gaode"
                    btn = f"<a href='{esc(uri)}' target='_blank' rel='noopener noreferrer'>📍 查看：{esc(nm)}（无POI_ID，打开标注页）</a>"
                fav_points.append(f"<li>{btn}</li>")
        import_html.append(f"<ol class='poilist' style='font-size:13px'>{''.join(fav_points)}</ol>")
        import_html.append("<p style='color:#5f6f7d;font-size:12px'>提示：坐标来自高德（GCJ-02）。KML/GPX 供导入轨迹参考；本站地图即最完整的带地名线路图；高德官方不支持第三方静默写入收藏，唯一个人侧官方路径是上面这种『详情页收藏』。</p>")
        html = html.replace("__IMPORT_PLACEHOLDER__", "".join(import_html))
        # 多方案并存：主页（index.html）归 _index_file；其余行程各输出 <slug>-<日期>.html 独立页，互不覆盖
        if f == _index_file:
            out_name = "index.html"
        else:
            out_name = f"{meta.get('slug', 'trip')}-{dates[0]}.html"
        # 注入运行期占位符（行程 ID / 地图中心 / 高德 Key）。
        # 缺这一行会让页面残留未替换的占位符：高德脚本 404、window.__TRIP_ID__ 抛
        # ReferenceError 导致整块前端 JS 挂掉、地图中心 undefined。
        html = _inject_runtime(html, _trip_id(meta, f), _map_center(by_id, itinerary, hotel_pts))
        out_path = os.path.join(SITE_DIR, out_name)
        if os.path.exists(out_path):
            try:
                with open(out_path, encoding="utf-8") as fh:
                    _old = fh.read()
            except Exception:
                _old = None
            if _old is not None and _old != html:
                print(f"警告：{out_path} 已存在且内容不同，将被 {os.path.basename(f)} 覆盖", file=sys.stderr)
        with open(out_path, "w", encoding="utf-8") as fh:
            fh.write(html)
        print("站点已生成:", out_path)


if __name__ == "__main__":
    # 命令行入口才做「CI 缺 Key 就失败」的强校验；模块导入保持无副作用，方便测试。
    _amap_key_guard(strict=True)
    fill_demo()
