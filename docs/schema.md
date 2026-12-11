# trip-*.json 数据模型

网站 / 路线 / 导出全部由 `data/trips/trip-<目的地>.json` 驱动。必填字段如下（示例用占位值，不含真实目的地数据）。

```jsonc
{
  "meta": {
    "destination": "示例市",            // 目的地名称（slug 请用拼音/英文）
    "slug": "demo",
    "dates": ["2026-01-01", "2026-01-02", "2026-01-03"],
    "days": 3,
    "departureCity": "示例出发地",
    "travelers": "2人",
    "budget": "舒适",                  // 穷游/舒适/富游
    "preferences": ["风光", "美食"],
    "pace": "均衡",                    // 休闲/均衡/特种兵
    "sources": { "videos": 10, "posts": 20 },
    "generatedAt": "2026-01-01",
    "status": "调研完成"
  },
  "sources": [
    { "id": "v01", "platform": "bilibili", "type": "video", "url": "…",
      "title": "…", "author": "…", "status": "已转写", "summary": "…", "used": true },
    { "id": "x01", "platform": "xiaohongshu", "type": "post", "url": "…",
      "title": "…", "author": "…", "likes": "1234", "used": false }
  ],
  "pois": [
    { "id": "p01", "category": "景点", "name": "示例景点", "address": "…",
      "lng": 116.0, "lat": 24.0, "day": 1, "slot": "上午", "durationMin": 120,
      "bookingRequired": false, "ticketPrice": "免费", "openHours": "全天",
      "tags": ["拍照"], "notes": "…", "sourceIds": ["v01"], "checked": true }
  ],
  "hotels":  [ { "id": "h01", "name": "…", "area": "…", "lng": 116.0, "lat": 24.0,
                 "priceRange": "¥300-600/晚", "recommend": true, "notes": "…" } ],
  "restaurants": [ { "id": "r01", "name": "…", "type": "…", "avgPrice": 50,
                     "lng": 116.0, "lat": 24.0, "dianpingKeyword": "…", "tips": "…" } ],
  "experiences": [ { "id": "e01", "name": "…", "where": "…", "durationMin": 90,
                     "price": "…", "bookingRequired": false, "bestFor": "…" } ],
  "itinerary": [
    { "day": 1, "date": "2026-01-01", "theme": "…", "area": "…",
      "items": [ { "poiId": "p01", "time": "09:00-12:00" } ],
      "dailyRoute": { "api": "driving", "mode": "driving", "distanceKm": 0, "durationMin": 0, "note": "由 route_fill.py 回填" },
      "notes": "…" }
  ],
  "tips": {
    "weather": { "season": "…", "high": 30, "low": 18, "advice": "…" },
    "packing": ["…"],
    "bookings": [ { "item": "…", "how": "…", "deadline": "提前X天" } ],
    "transportSchedules": [ { "line": "…", "note": "…" } ],
    "safety": ["…"],
    "customs": ["…"]
  }
}
```

## 字段约定

- `poiId`/`sourceIds` 必须与同级 ID 一致，保证可追溯
- `lng/lat` 用 GCJ-02（高德系）；`route_fill.py` 与 `export_routes.py` 回填/导出时保持同一坐标系
- `checked` 为前端默认勾选；用户可在网站上取消（加入/移出当日路线）
- **备选点约定**：`checked:false` 且不出现在任何 `itinerary.items` 里的 POI 只在「景点指南」展示为备选，可被用户在网站上加入某天
- `geoQuery` / `geoFallback`（可选，pois/hotels/restaurants 通用）：`fill_geo.py` 按此关键词走高德 `/place/text`（citylimit 限定目的地）搜索回填坐标与 poiId；geoQuery 未命中时用 geoFallback，再失败按 `address` 走 `/geocode/geo` 兜底（此时无 poiId）
- `meta.sources` 用于展示调研达标情况（videos ≥10、posts ≥20 为推荐线）
- `dailyRoute.api`（枚举 `driving` / `walking` / `transit` / `manual`，可选但**强烈建议显式写**）：脚本不再靠 `mode` 里的中文「步行」猜交通方式；缺失时 `route_fill.py` / `export_routes.py` 默认**拒绝改写数据**并退出 1，需 `--allow-guess` 显式放行；`manual:true` 的天用人工 legs、不走 API
- **必填 / 可选的容错口径（与 `build_site.py` 实现一致）**：
  - 必填：`meta.destination`、`meta.days`、`meta.dates`（非空数组）、顶层 `itinerary` 与 `pois`（非空数组）。任一缺失或 JSON 损坏 → 脚本报错退出（stderr 指出**文件与字段**），不渲染半残页面。
  - 可选：`meta` 其余字段（`slug`/`budget`/`pace`/`preferences`/`departureCity`/`travelers`…）、顶层 `restaurants`/`experiences`/`hotels`/`sources`、`tips` 及其子字段（`bookings`/`transportSchedules`/`weather.advice`/`packing`/`safety`/`customs`）。缺失时用空字符串 / 空数组默认值继续构建。
  - 点位坐标：`pois`/`hotels`/`restaurants` 缺 `lng` 或 `lat` 时不崩溃，导航按钮降级为「🧭 待回填坐标」占位，地图数据里该点被跳过。
  - `meta.slug` 缺失时，localStorage 行程 ID 退回文件名；「导入路线」面板无法精确匹配 `site/export/` 导出物，会打印警告并显示提示（不再静默列出所有行程的文件）。