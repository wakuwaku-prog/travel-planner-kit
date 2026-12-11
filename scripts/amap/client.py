#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""高德 Web 服务 API 的共用 HTTP 客户端。

把四个脚本原本各写一遍的 HTTP 层收拢到这里，统一处理四件事：

  1. Key 检查 —— 没有 AMAP_WEB_KEY 就立刻失败，而不是发出一个必然失败的请求，
     然后把失败结果写进 trip JSON（旧 route_fill.py 就是这么毁掉数据的）。
  2. 本地缓存 —— 以「去掉 key 后的规范化 URL」为键落到 data/cache/，
     命中就不再发 HTTP。改一个 POI 顺序重跑一遍不再重付整天配额。
  3. 重试与退避 —— 区分「重试也没用」（配额耗尽、Key 无效）和「退避后可重试」
     （访问过于频繁、HTTP 429/5xx、网络抖动），指数退避 + 抖动。
  4. 限速 —— 令牌桶把请求压在 AMAP_QPS（默认 3）以内，替代裸 time.sleep。

安全约定（重要）：
  - 异常消息里**永远不带完整 URL**：高德要求 key 走 query string，
    任何把 urlopen 的异常原样 repr / logging.exception 的地方都会泄漏 Key。
  - 缓存文件里存的是「去掉 key 的 URL」+ 响应体，响应体本身不含 Key。

用法：
    import client
    body = client.get("/direction/driving", {"origin": o, "destination": d},
                      ttl=client.TTL_DIRECTION)
"""
import hashlib
import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://restapi.amap.com/v3"
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CACHE_DIR = os.path.join(BASE_DIR, "data", "cache")

# 默认 TTL（秒）。地理编码/POI 基本不变，路线会随施工变化，天气每天变。
TTL_GEOCODE = 30 * 24 * 3600
TTL_DIRECTION = 7 * 24 * 3600
TTL_WEATHER = 24 * 3600

# 重试也没用的 infocode：立刻失败并给出可操作提示。
# 注意：10003（日配额超限）故意放在这里而不是重试集合 —— 配额不会在几秒内恢复，
# 重试只会把失败拉长并掩盖真实原因。
FATAL_INFOCODES = {
    "10001": "Key 无效或格式错误",
    "10002": "该 Key 未开通此服务",
    "10003": "日调用量已达上限（重试无用，请等配额重置或换 Key）",
    "10005": "来源 IP 不在白名单",
    "10006": "签名校验失败",
    "10007": "Key 不存在或已删除",
    "10012": "权限不足",
    "10013": "Key 已被冻结",
    "10014": "请求的服务不存在",
    "10015": "服务已过期",
}

# 退避后可以重试的 infocode。
# 这张表故意保守：只收录确定的「频率限制」。如果控制台里看到别的可重试错误码，
# 用环境变量 AMAP_RETRY_INFOCODES 追加（逗号分隔），不要直接改这里。
RETRY_INFOCODES = {
    "10004": "访问过于频繁",
}

RETRY_HTTP_CODES = {429, 500, 502, 503, 504}


class AmapError(RuntimeError):
    """高德调用失败。消息里刻意不含 URL（URL 的 query 里带 Key）。"""

    def __init__(self, message, infocode=None, status=None):
        super().__init__(message)
        self.infocode = infocode
        self.status = status


class _RateLimiter:
    """最简令牌桶：把请求间隔压在 1/qps 秒，单进程多线程安全。"""

    def __init__(self, qps):
        self._interval = 1.0 / qps if qps and qps > 0 else 0.0
        self._lock = threading.Lock()
        self._next_ok = 0.0

    def wait(self):
        if self._interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_ok - now)
            self._next_ok = max(now, self._next_ok) + self._interval
        if delay > 0:
            time.sleep(delay)


def _qps():
    try:
        return float(os.environ.get("AMAP_QPS", "3"))
    except ValueError:
        return 3.0


_LIMITER = _RateLimiter(_qps())


def require_key():
    """返回 AMAP_WEB_KEY；缺失时抛 AmapError。"""
    key = os.environ.get("AMAP_WEB_KEY", "").strip()
    if not key:
        raise AmapError(
            "缺少环境变量 AMAP_WEB_KEY（高德 Web 服务 Key）。"
            "请在 .env 或当前 shell 里设置后再运行；本脚本不会用任何硬编码 Key。"
        )
    return key


def cli_require_key():
    """命令行入口用：缺 Key 时打印一行并以 1 退出，而不是抛栈。"""
    try:
        return require_key()
    except AmapError as exc:
        print(f"[fatal] {exc}", file=sys.stderr)
        raise SystemExit(1)


def _extra_retry_infocodes():
    raw = os.environ.get("AMAP_RETRY_INFOCODES", "")
    return {c.strip() for c in raw.split(",") if c.strip()}


def _cache_path(url_no_key):
    digest = hashlib.sha1(url_no_key.encode("utf-8")).hexdigest()
    return os.path.join(CACHE_DIR, f"amap-{digest}.json")


def _read_cache(url_no_key, ttl):
    if not ttl or ttl <= 0 or os.environ.get("AMAP_NO_CACHE"):
        return None
    try:
        with open(_cache_path(url_no_key), encoding="utf-8") as f:
            blob = json.load(f)
    except (OSError, ValueError):
        return None
    if blob.get("url") != url_no_key:
        return None
    try:
        age = time.time() - float(blob.get("fetchedAt", 0))
    except (TypeError, ValueError):
        return None
    if age > ttl:
        return None
    return blob.get("body")


def _write_cache(url_no_key, body):
    if os.environ.get("AMAP_NO_CACHE"):
        return
    path = _cache_path(url_no_key)
    tmp = f"{path}.tmp"
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"url": url_no_key, "fetchedAt": time.time(), "body": body},
                      f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        # 缓存写不进去不应该让主流程失败
        pass


def _backoff(attempt):
    delay = min(0.5 * (2 ** attempt), 8.0) + random.uniform(0, 0.3)
    time.sleep(delay)


def get(path, params, ttl=None, retries=3, timeout=20, key=None):
    """调用高德接口并返回解析后的 JSON。

    - status != "1" 一律抛 AmapError（不再让调用方自己判断 status，
      旧代码里「status 不是 1 就当成功路径继续走」是数据被毁的根源）。
    - 命中缓存时不发 HTTP，也不受限速影响。
    - 缓存键是去掉 key 后的规范化 URL，因此换 Key 不会读到脏缓存。
    """
    key = key if key is not None else require_key()
    query = {k: v for k, v in params.items() if k != "key"}
    url_no_key = f"{BASE}{path}?" + urllib.parse.urlencode(sorted(query.items()))
    cached = _read_cache(url_no_key, ttl)
    if cached is not None:
        return cached

    url = f"{BASE}{path}?" + urllib.parse.urlencode({**query, "key": key})
    retry_codes = set(RETRY_INFOCODES) | _extra_retry_infocodes()

    for attempt in range(retries + 1):
        _LIMITER.wait()
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:
                body = json.load(resp)
        except urllib.error.HTTPError as exc:
            code = exc.code
            if code in RETRY_HTTP_CODES and attempt < retries:
                _backoff(attempt)
                continue
            # from None：不要把含 Key 的原始异常挂进异常链
            raise AmapError(f"HTTP {code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            kind = type(exc).__name__
            if attempt < retries:
                _backoff(attempt)
                continue
            raise AmapError(f"网络错误（{kind}）") from None

        status = str(body.get("status", ""))
        infocode = str(body.get("infocode", ""))
        if status == "1":
            _write_cache(url_no_key, body)
            return body
        if infocode in FATAL_INFOCODES:
            raise AmapError(
                f"高德返回失败：{FATAL_INFOCODES[infocode]}（infocode={infocode}）",
                infocode=infocode, status=status)
        if infocode in retry_codes and attempt < retries:
            _backoff(attempt)
            continue
        raise AmapError(
            f"高德返回失败：{body.get('info', '未知错误')}（infocode={infocode}）",
            infocode=infocode, status=status)

    raise AmapError("重试次数用尽")
