# travel-planner-kit — 通用旅行规划网站模板

> 一套「调研 → 攻略 → 高德路线 → 可部署网站」的完整方法包。方法本体与目的地数据解耦，拿到即可规划任意目的地；本仓库同时收录 **7 段实战行程**（见文末「已收录的行程」）。
> 由厦门实战项目沉淀。原独立实例仓库（travel-site / travel-site-nanjing / shanghai-daytrip）已全部合并进本仓库并删除，数据、攻略、导出物与调研原始产物均以本仓库为准。

## 它能干什么

输入一次行程参数（目的地 / 天数 / 出发日期 / 出发地 / 人数 / 预算档位 / 偏好 / 节奏），Agent 按本模板内置的 `SKILL.md` 流程自动完成：

1. **调研**：`agent-reach`（小红书 ≥20 篇、B站/其他平台 ≥10 个视频，含字幕转写要点）＋ Exa 等补充
2. **整理**：攻略 Markdown + 结构化 `data/trips/trip-<目的地>.json`（行程/酒店/交通/特色/美食/项目 + 来源追溯）
3. **地图**：高德 API 一键回填坐标 / POI ID / 天气（`fill_geo.py`），再补逐日实测路线（`route_fill.py`）
4. **导出**：生成 **KML / GPX** 路线文件 + 每日「一键唤起高德导航」链接（`export_routes.py`）
5. **建站**：生成 9 栏目可交互单页站（行程 / 住宿推荐 / 景点指南 / 餐饮指南 / 特色体验 / 出发前准备 / 旅行提醒 / 资料来源 / 导入路线），带高德地图与每点导航按钮（`build_site.py`）；站点内置**行程编辑器**——拖拽/↑↓ 调整当日顺序、跨天拖拽、任意点加入某天、恢复默认，改动本地保存
6. **部署**：GitHub Actions 自动发布到 GitHub Pages（模板自带 workflow）

## 目录结构

```text
travel-planner-kit/
├── README.md                  # 本文件
├── SKILL.md                   # travel-research 技能（Agent 工作流）
├── config.example.json        # 配置模板（→ 复制为 config.json）
├── .env                       # 高德 Key（本地自建，已 gitignore；仓库不提供 .env.example）
├── docs/
│   └── schema.md              # trip-*.json 数据模型说明
├── data/
│   ├── trips/                 # ★ 行程数据（Agent 调研后生成，一个目的地一个文件）
│   ├── research/              # 调研中间产物（小红书种子、B站种子、POI 缓存）
│   ├── raw/                   # 原始素材（字幕、音频——已 gitignore）
│   └── export/                # KML/GPX/routes.json 导出物
├── scripts/
│   ├── build_site.py          # trip JSON → site/ 网站（含行程编辑器）
│   ├── legacy/                # 一次性迁移脚本留档（patch_bookings / restructure_trip）
│   └── amap/
│       ├── fill_geo.py        # 坐标/POI ID/天气一键回填（按 geoQuery 搜索）
│       ├── route_fill.py      # 逐日高德方向 API → 距离/耗时回填
│       └── export_routes.py   # KML/GPX + polyline 路线导出
├── history/                   # 历史站点快照（UI 重设计等，不参与建站）
├── site/                      # 生成后的网站（部署物）
└── .github/workflows/deploy-pages.yml
```

## 快速上手（5 步）

```bash
# 1. 配置（一次性）
cp config.example.json config.json    # 按需改
# 获取高德 Key（官方教程：创建项目与 Key）
#   https://lbs.amap.com/api/mcp-server/create-project-and-key
# 高德 Key 写入 .env：
#   AMAP_WEB_KEY=你的Web服务Key
#   AMAP_JS_KEY=你的JS API Key（需在控制台加部署域名白名单）

# 2. 调研（由 Agent 执行，按 SKILL.md）
#    告知：目的地/天数/出发日期/出发地/人数/预算/偏好/节奏
#    → 产出 data/trips/trip-<目的地>.json 与 guides/*.md

# 3. 坐标/POI ID/天气一键回填（依赖 .env 里的 AMAP_WEB_KEY）
#    trip JSON 里每个待回填实体写 geoQuery（可选 geoFallback），脚本按高德搜索命中：
python scripts/amap/fill_geo.py data/trips/trip-*.json
#    → 回写 lng/lat、poiId、address；高德天气预报写入 tips.weather

# 4. 高德路线回填
python scripts/amap/route_fill.py data/trips/trip-*.json

# 5. 导出可导入高德的路线图（KML/GPX）
python scripts/amap/export_routes.py data/trips/trip-*.json
#   → data/export/trip-*.kml / .gpx / .routes.json（含分日），site/export/ 同步

# 5.5 可选：给点位反查高德 POI ID（fill_geo 已按名称命中时通常无需再跑）
python scripts/amap/poi_favorite.py data/trips/trip-*.json
#   → 回填每个点位的 poiId；网站「导入路线」面板即可生成 uri.amap.com/poidetail 收藏按钮

# 6. 生成网站
python scripts/build_site.py
#   → site/index.html（primary 行程主页）+ site/<slug>-<日期>.html（其余行程各一张独立页）；无数据时生成说明页

# 7. 部署（可选，模板自带 GitHub Actions）
git push origin main   # 自动构建并发布到 GitHub Pages
```

> **Key 管理（重要）**：`AMAP_JS_KEY`（前端，页面用）与 `AMAP_WEB_KEY`（本地/CI 服务端用）**必须是两个不同的 Key** —— 高德控制台里 JS API Key 与 Web 服务 Key 是两类，混用会被拒绝或把服务端配额暴露到前端。`AMAP_JS_KEY` 只能通过 GitHub Secrets 注入（workflow 里 `env: AMAP_JS_KEY: ${{ secrets.AMAP_JS_KEY }}`），不要写进源码或提交进仓库；`build_site.py` 源码里已删除明文默认值，Key 缺失时页面降级为「地图未加载」提示（仍可构建），CI 环境缺 Key 则直接构建失败。

### 脚本新增参数

| 脚本 | 参数 | 作用 |
|---|---|---|
| `scripts/amap/fill_geo.py` | `--dry-run` / `--force-poiid` | 只打印将回填的坐标/POI ID、不写文件；已有 `poiId` 也强制重新反查 |
| `scripts/amap/route_fill.py` | `--dry-run` / `--suggest-api` / `--allow-guess` | 不写文件；只打印建议的 `dailyRoute.api`；`api` 缺失时允许按 `mode` 里的中文猜交通方式（默认拒绝改写并退出 1） |
| `scripts/amap/export_routes.py` | `--allow-partial` / `--allow-guess` / `--strict` | 允许只导出部分天；同上放行猜测；任何缺失/不一致都报错退出 |
| `scripts/amap/poi_favorite.py` | `--dry-run` | 只打印将回填的 `poiId`、不写文件 |

## 作为 Agent Skill 复用（免配置）

把 `SKILL.md` 复制到 `~/.dsh/skills/travel-research/SKILL.md`（或 Claude Code 的 `~/.claude/skills/`）。之后对 Agent 说「用 travel-research 规划一次 X 地 N 天行程」，Agent 会自动按流程调研并产出本仓库可消费的数据。需要的最小外部配置：

- 高德 Key（Web 服务 + JS API）→ `.env`
- 小红书：OpenCLI + Chrome 扩展（登录态）或 `agent-reach configure xhs-cookies`
- B站字幕/转写：faster-whisper 本地（模板脚本不依赖第三方付费 API）

## 数据模型

见 [docs/schema.md](docs/schema.md)。核心是 `data/trips/trip-<目的地>.json`，网站/路线/导出全部由它驱动；所有内容带 `sourceIds` 可追溯。

## 高德 API 清单（本模板实际调用）

| API | 用途 |
|---|---|
| `GET /v3/geocode/geo`、`/v3/config/district` | 地址→坐标、目的地校验 |
| `GET /v3/place/text` | POI 搜索（景点/餐厅/酒店真实候选） |
| `GET /v3/direction/driving`、`walking`、`transit/integrated` | 逐日路线（距离/耗时/polyline） |
| `GET /v3/weather/weatherInfo` | 目的地天气预报 |
| JS API `Polyline` | 网站前端画每日路线（站点用 `Polyline` 直连各点折线，**不调用** `AMap.Driving`/`Walking`/`Transfer` 插件） |
| `uri.amap.com/navigation` | 每个点位「一键唤起高德 App 导航」 |

## 行程编辑器（站点内置）

生成的网站支持在浏览器里直接改行程，无需回改 JSON 重新建站：

- **调整顺序**：每站 ☰ 拖拽（Pointer 实现，鼠标/触屏通用），或 ↑ / ↓ 微调；地图路线、站点编号、底部「顺序导航」实时重绘
- **跨天移动**：把站点从一个日期列表拖到另一个日期；也可 ✕ 移出后用 +D1/+D2/… 加入别天
- **任意点加入某天**：「景点指南 / 餐饮指南」每张卡片带 +D1/+D2/… 按钮，已加入显示 ✓Dn；同一日自动防重复
- **恢复默认**：每日「↺ 恢复默认」撤销当天全部手动调整
- **本地保存**：改动存浏览器 localStorage（键为 `dayplan::<行程ID>`，行程 ID = `meta.slug` + `meta.dates[0]`，所以同名目的地的不同行程互不串），刷新/重开不丢
- **备选景点约定**：trip JSON 中 `checked:false` 且不出现在 `itinerary` 里的 POI（如网红点、博物馆）只出现在「景点指南」作备选，不进逐日行程
- 地图未加载（Key 域名/网络原因）时编辑器照常可用，仅地图区显示提示

## 关于"行程导入高德"的说明（重要）

- **推荐用它来做线路图**：网站「行程」页地图就是**带编号+地名标注的逐日线路图**（每个景点有编号与名称，可直接点站唤起高德导航；手机端地图置顶吸顶 + 底部「顺序导航」栏逐站前进）。这是比导入高德更直观的方式。
- **高德 App「轨迹导入」的局限**：高德把 KML/GPX 当<u>运动轨迹</u>解析，**只画出一条路线、不显示各处地名**（把文件导入"足迹/记录"参考可以，但看不到名称）；且官方不支持第三方直接写入用户收藏。
- **收藏到高德（官方可行方式）**：「导入路线」面板的「📌 收藏进高德」区块，为每个点位生成 `uri.amap.com/poidetail?poiid=..&callnative=1` 按钮（脚本 `poi_favorite.py` 会先反查 poiId）——点击后高德打开该点详情页，用户点 ⭐ 收藏（需登录高德账号，收藏同步手机/多端）。高德不允许第三方静默写入收藏夹，这是官方唯一的个人侧收藏路径。
- **逐段导航**：网站「导入路线」面板提供**每一段起点→终点**的高德导航链接（带地名）；手机直接点即唤起高德 App 导航。（二维码功能**未实现**，页面不提供二维码。）
- **分日 KML/GPX**：导出物含 `trip-<目的地>.kml/gpx`（全部）和 `trip-<目的地>-day<N>.kml/gpx`（逐日），便于分批导入查看。
- 坐标来自高德（GCJ-02）：导入高德系 App 无偏移；导入 Google 地球等 WGS84 工具会有系统偏差，属正常坐标差异。
- 高德官方不支持第三方直接把行程写入用户收藏，KML 中转 / 逐段导航是目前通用做法。

## 已收录的行程

线上站（GitHub Pages，push 后自动重建）：https://wakuwaku-prog.github.io/travel-planner-kit/
主页显示 `meta.primary` 的行程；其余行程各有独立页面 `<slug>-<日期>.html`。

| 行程 | 日期 | 数据 | 攻略 | 站点页面 |
|---|---|---|---|---|
| 台州温岭·水桶岙 2 天 | 2026-10-29~30 | `data/trips/trip-shuitongao-2026-10-29.json` | [攻略](guides/水桶岙-shuitongao-攻略.md) | [主页](https://wakuwaku-prog.github.io/travel-planner-kit/) |
| 东极岛 3 天 2 晚 | 2026-10-29~31 | `data/trips/trip-dongji-2026-10-29.json` | [攻略](guides/东极岛-dongji-攻略.md) | [页面](https://wakuwaku-prog.github.io/travel-planner-kit/dongji-2026-10-29.html) |
| 绍兴一日 | 2026-10-06 | `data/trips/trip-shaoxing-2026-10-06.json` | [攻略](guides/绍兴-shaoxing-攻略.md) | [页面](https://wakuwaku-prog.github.io/travel-planner-kit/shaoxing-2026-10-06.html) |
| 上海一日·双起点汇合版 | 2026-10-03 | `data/trips/trip-shanghai-2026-10-03.json` | [攻略](guides/上海-shanghai-攻略.md) | [页面](https://wakuwaku-prog.github.io/travel-planner-kit/shanghai-2026-10-03.html) |
| 上海一日·市中心体验版 | 2026-10-04 | `data/trips/trip-shanghai-2026-10-04.json` | [市中心版](guides/上海-市中心体验版.md) / [体验类专项版](guides/上海-体验类专项版.md) | [页面](https://wakuwaku-prog.github.io/travel-planner-kit/shanghai-dt-2026-10-04.html) |
| 南京 3 天 | 2026-10-02~04 | `data/trips/trip-nanjing-2026-10-02.json` | [攻略](guides/南京-nanjing-攻略.md) | [页面](https://wakuwaku-prog.github.io/travel-planner-kit/nanjing-2026-10-02.html) |
| 厦门 3 天 2 晚 | 2026-09-18~20 | `data/trips/trip-xiamen-2026-09-18.json` | [攻略](guides/厦门-xiamen-攻略.md) | [页面](https://wakuwaku-prog.github.io/travel-planner-kit/xiamen-2026-09-18.html) |

> **单仓库策略**：原独立实例仓库（travel-site / travel-site-nanjing / shanghai-daytrip）已于 2026-10-23 合并进本仓库并删除。所有行程站点统一由本仓库 GitHub Pages 出页面（`<slug>-<日期>.html`），不再为单个目的地单独建站。
> 历史版本行程在 `data/trips/archive/`（不参与建站，仅留档）；厦门原始调研产物在 `data/research/xiamen-*` 与 `data/raw/xiamen/`；2026-09-08 UI 重设计快照在 `history/2026-09-08-ui-redesign-v1/`。

## 许可

MIT（方法沉淀，数据与内容归各来源平台/作者所有）