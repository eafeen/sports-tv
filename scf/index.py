# -*- coding: utf-8 -*-
"""
腾讯云函数 SCF · 体育直播源（JRKAN + 大米 双源 / 零 token / 国内 IP 实时解签 / 多源合并）

原理：
  - JRKAN：读 OSS 赛事清单 index.js -> 播放页 steam{id}.html -> 抓全部播放源按钮
      A) /play/sm.html?id=N  -> /play/N.html -> msss.html?id=<urlencoded m3u8>
      B) /play/{txf,mgxl,kbs,pao,oo}/?id=... -> encodedStr -> XXTEA 解密 -> {ts,url}
  - 大米：读 damizhibo.com/list.json -> signals[].url 直链 m3u8（无需解签）
  - 两源按「队名集合 + 日期」归一化匹配，同一场比赛的线路合并进一个 channel 的 urls[]，
    点进 OK影视 条目即可切换线路；两源互为备份，一源挂了另一源仍在。
  - 输出 TVBox 直播 JSON（channels[].urls[]）；仍兼容 m3u。纯标准库，无第三方依赖。

触发：
  1) HTTP（函数 URL）：默认 m3u；?fmt=json 多源 JSON；?fmt=debug 看两源统计
  2) 定时：可选把 m3u 写回 GitHub（配 GITHUB_TOKEN 才写）

缓存：内存 CACHE_TTL 秒；并发解签 + 并发探测提速。仅供个人学习自用，请勿公开传播。
"""
import os
import re
import json
import base64
import struct
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# ---- JRKAN 配置 ----
INDEX_URL = os.environ.get("INDEX_URL", "https://im-imgs-bucket.oss-accelerate.aliyuncs.com/index.js")
DEFAULT_PLAY_HOSTS = {
    "line1": "http://play.sportsteam368.com",
    "line2": "http://play.jgdhds.com",
    "line3": "http://play.sportsteam7777.com",
}
_php = os.environ.get("PLAY_HOSTS", "").strip()
if _php:
    for _pair in _php.split("|"):
        if "=" in _pair:
            _k, _v = _pair.split("=", 1)
            DEFAULT_PLAY_HOSTS[_k.strip()] = _v.strip()

# ---- 大米配置 ----
DAMI_LIST_URL = os.environ.get("DAMI_LIST_URL", "https://damizhibo.com/list.json")
DAMI_BASE = os.environ.get("DAMI_BASE", "https://damizhibo.com")
# 可选：探测每条流是否可用。默认关闭——把直链交给 TVBox 自己试播更稳（播放器有失败切换），
# 且 404 常表示该场未开赛/已结束而非域名失效，探测反而可能误杀。需要过滤失效线路时设 1。
DAMI_PROBE = os.environ.get("DAMI_PROBE", "0").strip().lower() not in ("0", "false", "no")
# 播放页额外线路（on8on8/vivo155/suanzsd6 等包装流），默认关闭：list.json 已含核心线路
DAMI_EXTRA = os.environ.get("DAMI_EXTRA", "0").strip().lower() not in ("0", "false", "no")

CACHE_TTL = int(os.environ.get("CACHE_TTL", "600"))
MAX_MATCHES = int(os.environ.get("MAX_MATCHES", "40"))     # JRKAN 最多处理多少场
MAX_SOURCES = int(os.environ.get("MAX_SOURCES", "9"))      # 每场最多几个播放源
WORKERS = int(os.environ.get("WORKERS", "16"))             # 并发线程数
TIMEOUT = int(os.environ.get("TIMEOUT", "10"))
PROBE_TIMEOUT = int(os.environ.get("PROBE_TIMEOUT", "5"))  # 单条流探测超时

# paps.html 的 XXTEA 密钥（从混淆 JS 中还原，稳定值）
XXTEA_KEY = os.environ.get("XXTEA_KEY", "ABCDEFGHIJKLMNOPQRSTUVWX").encode("utf-8")

# 流域名重写：源站解签给出的 hdl3.hwshb.com 不存在（NXDOMAIN），电视端解析不了会转圈；
# CDN 实际域名是 bhswh.com。格式 "旧=新|旧=新"；设为空可关闭。
_rewrite_pairs = []
for _pair in os.environ.get("STREAM_HOST_REWRITE", "hwshb.com=bhswh.com").split("|"):
    if "=" in _pair:
        _a, _b = _pair.split("=", 1)
        if _a.strip() and _b.strip():
            _rewrite_pairs.append((_a.strip(), _b.strip()))


def rewrite_stream_host(url):
    for old, new in _rewrite_pairs:
        url = url.replace(old, new)
    return url


# GitHub 写回（可选；定时触发且配了 GITHUB_TOKEN 才用）
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GH_REPO = os.environ.get("GH_REPO", "eafeen/sports-tv").strip()
GH_PATH = os.environ.get("GH_PATH", "SportsTV/live/live.m3u").strip()
GH_BRANCH = os.environ.get("GH_BRANCH", "main").strip()

_cache = {"channels": None, "ts": 0, "count": 0, "stats": {}}


def http_get(url, referer=None, timeout=None):
    timeout = timeout or TIMEOUT
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def probe_stream(url):
    """轻量探测一条流是否当前可用（只读前 256 字节）。国内云函数上结果准确。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": DAMI_BASE + "/"})
        with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT) as r:
            r.read(256)
            return r.status == 200
    except Exception:
        return False


# ---------------- XXTEA 解密（paps.html 那套） ----------------

def _u32(x):
    return x & 0xFFFFFFFF


def xxtea_decrypt(data, key=XXTEA_KEY):
    n = len(data) // 4
    if n < 2:
        return data
    v = list(struct.unpack("<%dI" % n, data[:n * 4]))
    k = list(struct.unpack("<4I", key.ljust(16, b"\0")[:16]))
    delta = 0x9E3779B9
    total = _u32((6 + 52 // n) * delta)
    y = v[0]
    while total != 0:
        e = (total >> 2) & 3
        for p in range(n - 1, -1, -1):
            z = v[p - 1] if p > 0 else v[n - 1]
            mx = _u32((((z >> 5) ^ _u32(y << 2)) + (_u32(y >> 3) ^ _u32(z << 4)))
                      ^ (_u32(total ^ y) + (k[(p & 3) ^ e] ^ z)))
            y = v[p] = _u32(v[p] - mx)
        total = _u32(total - delta)
    return struct.pack("<%dI" % n, *v)


def decrypt_source_token(s):
    """XXTEA.decryptFromBase64(encodedStr, KEY) -> 明文 JSON 字符串"""
    raw = base64.b64decode(s + "=" * (-len(s) % 4))
    return xxtea_decrypt(raw).rstrip(b"\0").decode("utf-8", "ignore")


# ---------------- JRKAN 赛事清单 ----------------

def parse_index(js_text):
    """解析 index.js 的 document.write 序列，返回赛事列表（保留 home/away/time 供跨源匹配）"""
    matches = []
    cur = None
    for line in js_text.splitlines():
        if "data-lid=" in line and "lab_events" not in line:
            cur = {"league": "", "time": "", "home": "", "away": "", "lines": []}
            matches.append(cur)
        if cur is None:
            continue
        m = re.search(r'lab_events[^>]*>.*?<span class="name">([^<]+)</span>', line)
        if m:
            cur["league"] = m.group(1).strip()
        m = re.search(r'lab_time[^>]*>\s*([^<]+?)\s*<', line)
        if m:
            cur["time"] = m.group(1).strip()
        m = re.search(r'lab_team_home[^>]*>.*?<strong class="name">([^<]+)</strong>', line)
        if m:
            cur["home"] = m.group(1).strip()
        m = re.search(r'lab_team_away[^>]*>.*?<strong class="name">([^<]+)</strong>', line)
        if m:
            cur["away"] = m.group(1).strip()
        m = re.search(r'getPlayUrl\(\s*"(line\d)"\s*,\s*"(\d+)"\s*\)', line)
        if m:
            cur["lines"].append((m.group(1), m.group(2)))
    out = []
    for c in matches:
        if not c["lines"]:
            continue
        parts = [c["league"], c["home"], "VS", c["away"], c["time"]]
        out.append({"name": " ".join(p for p in parts if p).strip(),
                    "league": c["league"] or "体育", "home": c["home"],
                    "away": c["away"], "time": c["time"], "lines": c["lines"]})
    return out


# ---------------- JRKAN 播放页多源 ----------------

def extract_sources(html):
    """从播放页抓出全部播放源按钮 -> [(名称, data-play 路径)]"""
    out = []
    seen = set()
    for m in re.finditer(r'data-play="([^"]+)"[^>]*>.*?<strong>([^<]+)</strong>', html, re.S):
        path, name = m.group(1).strip(), m.group(2).strip()
        if not path or path in seen:
            continue
        seen.add(path)
        out.append((name, path))
    return out


def resolve_source(host, path, referer):
    """解一个 JRKAN 播放源 -> 真实 m3u8"""
    try:
        if "sm.html?id=" in path:
            sm = re.search(r'sm\.html\?id=(\d+)', path)
            if not sm:
                return None
            inner = http_get(f"{host}/play/{sm.group(1)}.html", referer=referer)
            m3 = re.search(r'msss\.html\?id=([^"&\'\s]+)', inner)
            if m3:
                real = urllib.parse.unquote(m3.group(1))
            else:
                m2 = re.search(r'(https?:)?//[^"\'\s]+\.m3u8[^"\'\s]*', inner)
                if not m2:
                    return None
                real = m2.group(0)
            if real.startswith("//"):
                real = "https:" + real
            if "%3A%2F%2F" in real or "%3A//" in real:
                real = urllib.parse.unquote(real)
            return rewrite_stream_host(real) if ".m3u8" in real else None

        # paps / XXTEA 类
        page = http_get(host + path, referer=referer)
        m = re.search(r'var encodedStr\s*=\s*"([^"]+)"', page)
        if not m:
            m = re.search(r'"en_str"\s*:\s*"([^"]+)"', page)
        if not m:
            return None
        txt = decrypt_source_token(m.group(1))
        u = re.search(r'"url"\s*:\s*"([^"]+)"', txt)
        if not u:
            return None   # txf 类解出的是参数 JSON，需另一套接口，暂跳过
        return rewrite_stream_host(u.group(1).replace("\\/", "/"))
    except Exception:
        return None


def safe_name(s):
    return re.sub(r"[\\/:*?\"<>|\r\n\t]", "", str(s)).strip()[:70]


# ---------------- 大米赛事清单 ----------------

def parse_dami(text):
    """解析大米 list.json -> 赛事列表（signals[].url 为直链 m3u8，无需解签）"""
    try:
        rows = json.loads(text)
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        sigs = r.get("signals") or []
        if not isinstance(sigs, list) or not sigs:
            continue
        home = str(r.get("home_team") or "").strip()
        away = str(r.get("away_team") or "").strip()
        league = str(r.get("league_name") or "").strip()
        tm = str(r.get("match_time") or "").strip()
        nid = str(r.get("nami_id") or "").strip()
        urls, labels = [], []
        for s in sigs:
            if not isinstance(s, dict):
                continue
            u = str(s.get("url") or "").strip().replace("\\/", "/")
            if ".m3u8" not in u or u in urls:
                continue
            urls.append(u)
            labels.append(safe_name(s.get("label") or "线路"))
        if not urls:
            continue
        name = " ".join(p for p in (league, home, "VS", away, tm) if p)
        out.append({"name": safe_name(name), "league": safe_name(league or "体育"),
                    "home": home, "away": away, "time": tm, "id": nid,
                    "urls": urls, "labels": labels})
    return out


def dami_extra_urls(match_id):
    """（可选）从大米播放页补充 list.json 之外的线路（on8on8/vivo155/suanzsd6 等）"""
    try:
        html = http_get(f"{DAMI_BASE}/live/{match_id}.html",
                        referer=DAMI_BASE + "/", timeout=TIMEOUT)
    except Exception:
        return []
    found = []
    for m in re.finditer(r'https?://[^"\' <>]+?\.m3u8[^"\' <>]*', html):
        u = m.group(0).replace("\\/", "/")
        if u not in found:
            found.append(u)
    for m in re.finditer(r'(?:liveUrl|url)=([^&"\' ]+\.m3u8[^&"\' ]*)', html):
        u = urllib.parse.unquote(m.group(1)).replace("\\/", "/")
        if u not in found:
            found.append(u)
    return found


def build_dami_channels():
    txt = http_get(DAMI_LIST_URL, referer=DAMI_BASE + "/", timeout=20)
    matches = parse_dami(txt)
    if not matches:
        return []

    if DAMI_EXTRA:
        def extra(im):
            i, m = im
            return i, dami_extra_urls(m["id"]) if m["id"] else []
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for i, found in ex.map(extra, enumerate(matches)):
                for u in found:
                    if u not in matches[i]["urls"]:
                        matches[i]["urls"].append(u)
                        matches[i]["labels"].append("大米-备用")

    if DAMI_PROBE:
        slots = [(i, j, m["urls"][j]) for i, m in enumerate(matches)
                 for j in range(len(m["urls"]))]
        flags = [False] * len(slots)
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futs = {ex.submit(probe_stream, s[2]): k for k, s in enumerate(slots)}
            for fut, k in futs.items():
                try:
                    flags[k] = fut.result()
                except Exception:
                    flags[k] = False
        for k, (i, j, _) in enumerate(slots):
            if not flags[k]:
                matches[i]["urls"][j] = None
        for m in matches:
            pairs = [(u, l) for u, l in zip(m["urls"], m["labels"]) if u]
            m["urls"] = [u for u, _ in pairs]
            m["labels"] = [l for _, l in pairs]

    return [{"name": m["name"], "group": m["league"], "urls": m["urls"],
             "labels": m["labels"], "home": m["home"], "away": m["away"],
             "time": m["time"], "source": "大米"}
            for m in matches if m["urls"]]


# ---------------- 两源构建与合并 ----------------

def build_jrkan_channels():
    js = http_get(INDEX_URL, timeout=20)
    matches = parse_index(js)
    if not matches:
        raise RuntimeError("JRKAN 赛事清单为空")

    jobs = []
    for m in matches[:MAX_MATCHES]:
        lk, sid = m["lines"][0]
        host = DEFAULT_PLAY_HOSTS.get(lk) or DEFAULT_PLAY_HOSTS["line1"]
        jobs.append((m, host, sid))
    page_urls = [f"{host}/play/steam{sid}.html" for _, host, sid in jobs]

    pages = [None] * len(jobs)
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(http_get, url, host): i
                for i, (url, (_, host, _)) in enumerate(zip(page_urls, jobs))}
        for fut, i in futs.items():
            try:
                pages[i] = fut.result()
            except Exception:
                pages[i] = None

    tasks = []
    for i, (m, host, sid) in enumerate(jobs):
        if not pages[i]:
            continue
        for name, path in extract_sources(pages[i])[:MAX_SOURCES]:
            tasks.append((i, m, name, host, path, page_urls[i]))

    results = [None] * len(tasks)
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(resolve_source, t[3], t[4], t[5]): j for j, t in enumerate(tasks)}
        for fut, j in futs.items():
            try:
                results[j] = fut.result()
            except Exception:
                results[j] = None

    buckets = {}
    for (i, m, name, host, path, _), real in zip(tasks, results):
        if not real:
            continue
        d = buckets.setdefault(i, {"name": safe_name(m["name"]),
                                   "league": safe_name(m["league"]), "urls": [], "labels": [],
                                   "home": m["home"], "away": m["away"], "time": m["time"]})
        key = real.split("?")[0]
        if key in [u.split("?")[0] for u in d["urls"]]:
            continue
        d["urls"].append(real)
        d["labels"].append(safe_name(name))
    channels = []
    for i in sorted(buckets):
        d = buckets[i]
        if d["urls"]:
            channels.append({"name": d["name"], "group": d["league"],
                             "urls": d["urls"], "labels": d["labels"],
                             "home": d["home"], "away": d["away"], "time": d["time"],
                             "source": "JR"})
    return channels


def norm_team(s):
    s = re.sub(r"\s+", "", str(s or ""))
    s = re.sub(r"[（(][^)）]*[)）]", "", s)
    return s.lower()


def match_key(ch):
    """同一场比赛的键：两队名（排序后集合）+ 月日；队名缺失时退化为名称匹配"""
    a, b = norm_team(ch.get("home")), norm_team(ch.get("away"))
    m = re.search(r"(\d{1,2})[-/](\d{1,2})", str(ch.get("time") or ""))
    day = "%02d-%02d" % (int(m.group(1)), int(m.group(2))) if m else ""
    if not a or not b:
        return ("__name__", ch.get("name", ""), day)
    pair = (a, b) if a < b else (b, a)
    return (pair, day)


def merge_channels(groups):
    """把多源 channel 按 match_key 合并：同一场的线路并进一个 urls[]，顺序去重"""
    buckets, order = {}, []
    for channels, source in groups:
        for ch in channels:
            key = match_key(ch)
            if key not in buckets:
                buckets[key] = {"name": ch["name"], "group": ch["group"],
                                "urls": [], "labels": [], "sources": []}
                order.append(key)
            d = buckets[key]
            if source not in d["sources"]:
                d["sources"].append(source)
            for u, l in zip(ch["urls"], ch["labels"]):
                if u.split("?")[0] in [x.split("?")[0] for x in d["urls"]]:
                    continue
                d["urls"].append(u)
                d["labels"].append(l)
    out = []
    for k in order:
        d = buckets[k]
        if not d["urls"]:
            continue
        out.append({"name": d["name"], "group": d["group"],
                    "urls": d["urls"], "labels": d["labels"]})
    return out


def build_channels():
    stats, groups = {}, []
    try:
        jr = build_jrkan_channels()
        groups.append((jr, "JR"))
        stats["jrkan"] = {"matches": len(jr), "urls": sum(len(c["urls"]) for c in jr)}
    except Exception as e:
        stats["jrkan"] = {"error": "%s %s" % (type(e).__name__, str(e)[:80])}
    try:
        dm = build_dami_channels()
        groups.append((dm, "大米"))
        stats["dami"] = {"matches": len(dm), "urls": sum(len(c["urls"]) for c in dm)}
    except Exception as e:
        stats["dami"] = {"error": "%s %s" % (type(e).__name__, str(e)[:80])}

    merged = merge_channels(groups)
    stats["options"] = {"PROBE": DAMI_PROBE, "EXTRA": DAMI_EXTRA}
    stats["total"] = {"channels": len(merged), "urls": sum(len(c["urls"]) for c in merged)}
    _cache["stats"] = stats
    if not merged:
        raise RuntimeError("两源均无有效赛事: " + json.dumps(stats, ensure_ascii=False)[:200])
    return merged


# ---------------- 输出 ----------------

def build_m3u(channels):
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    lines = ["#EXTM3U", f'#EXTINF:-1 group-title="说明",生成时间 {now}（JR+大米双源·多线路·零token）', "#"]
    count = 0
    for ch in channels:
        for i, url in enumerate(ch["urls"]):
            label = ch["labels"][i] if i < len(ch["labels"]) else f"源{i + 1}"
            lines.append(f'#EXTINF:-1 group-title="{ch["group"]}",{ch["name"]} [{label}]')
            lines.append(url)
            count += 1
    return "\n".join(lines) + "\n", count


def build_json(channels):
    return json.dumps({"name": "⚽ 实时体育", "epg": "", "logo": "",
                       "channels": [{"name": c["name"], "group": c["group"], "urls": c["urls"]}
                                    for c in channels]},
                      ensure_ascii=False)


def get_channels(force=False):
    import time as _t
    now = _t.time()
    if not force and _cache["channels"] and (now - _cache["ts"] < CACHE_TTL):
        return _cache["channels"]
    channels = build_channels()
    count = sum(len(c["urls"]) for c in channels)
    if count < 3:
        raise RuntimeError(f"解签成功数过少({count})，疑似源站变更")
    _cache["channels"], _cache["ts"], _cache["count"] = channels, now, count
    return channels


def github_put_file(token, repo, path, content, message, branch):
    """通过 GitHub Contents API 更新文件（标准库实现）"""
    api = f"https://api.github.com/repos/{repo}/contents/{urllib.parse.quote(path)}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "scf-sports-source"}

    def call(method, data=None):
        body = json.dumps(data).encode("utf-8") if data is not None else None
        req = urllib.request.Request(api, data=body, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8", "ignore"))

    sha = None
    try:
        sha = call("GET").get("sha")
    except Exception:
        pass
    payload = {"message": message, "content": base64.b64encode(content.encode("utf-8")).decode(),
               "branch": branch}
    if sha:
        payload["sha"] = sha
    return call("PUT", payload)


def main_handler(event, context):
    """SCF 入口"""
    event = event or {}
    is_http = ("httpMethod" in event) or ("requestContext" in event) or ("headers" in event and "path" in event)

    try:
        force, fmt = False, "m3u"
        if is_http:
            qs = event.get("queryString") or {}
            force = str(qs.get("force", "")).lower() in ("1", "true", "yes")
            fmt = str(qs.get("fmt", "m3u")).lower()
        channels = get_channels(force=force)
    except Exception as e:
        msg = f"生成失败: {type(e).__name__} {str(e)[:120]}"
        if is_http:
            return {"statusCode": 500, "headers": {"Content-Type": "text/plain; charset=utf-8"},
                    "body": msg, "isBase64Encoded": False}
        return {"ok": False, "error": msg}

    m3u, count = build_m3u(channels)
    if is_http:
        if fmt == "debug":
            body = json.dumps({"stats": _cache["stats"],
                               "sample": [{"name": c["name"], "group": c["group"],
                                           "urls": len(c["urls"])} for c in channels[:8]]},
                              ensure_ascii=False)
            ctype = "application/json; charset=utf-8"
        elif fmt in ("json", "tvbox", "1"):
            body = build_json(channels)
            ctype = "application/json; charset=utf-8"
        else:
            body, ctype = m3u, "application/vnd.apple.mpegurl; charset=utf-8"
        return {"statusCode": 200,
                "headers": {"Content-Type": ctype, "Cache-Control": "no-cache",
                            "Access-Control-Allow-Origin": "*"},
                "body": body, "isBase64Encoded": False}

    result = {"ok": True, "count": count, "channels": len(channels), "stats": _cache["stats"]}
    if GH_TOKEN:
        try:
            github_put_file(GH_TOKEN, GH_REPO, GH_PATH, m3u,
                            f"chore: 云函数刷新直播源 {datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')}")
            result["github"] = "updated"
        except Exception as e:
            result["github"] = f"failed: {str(e)[:100]}"
    else:
        result["github"] = "skipped(no GITHUB_TOKEN)"
    return result


if __name__ == "__main__":
    ch = build_channels()
    print("channels:", len(ch), "urls:", sum(len(c["urls"]) for c in ch))
    print("stats:", json.dumps(_cache["stats"], ensure_ascii=False))
    for c in ch[:5]:
        print(c["name"], "->", len(c["urls"]), c["labels"][:4])
