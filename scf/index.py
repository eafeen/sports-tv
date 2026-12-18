# -*- coding: utf-8 -*-
"""
腾讯云函数 SCF · JRKAN 体育直播源（零 token / 国内 IP 实时解签 / 多源）

原理：
  - 从阿里云 OSS 读赛事清单 index.js（赛事名/对阵/时间/线路ID，无 token）
  - 打开每场的播放页 steam{id}.html，抓出页面上全部播放源按钮（9 个）
  - 两类源分别解签：
      A) /play/sm.html?id=N  -> /play/N.html -> msss.html?id=<urlencoded m3u8>
      B) /play/{txf,mgxl,kbs,pao,oo}/?id=... -> encodedStr -> XXTEA 解密 -> {ts,url}
  - 每场比赛汇总为一个 channel，输出 TVBox 直播 JSON（channels[].urls[]）即可在
    OK影视 点进条目后切换线路；同时兼容 m3u。
  - 纯标准库，无第三方依赖

两种触发：
  1) HTTP 触发（函数 URL）：默认返回 m3u；?fmt=json 返回 TVBox 多源 JSON
  2) 定时触发：可选把 m3u 写回 GitHub（配 GITHUB_TOKEN 才写）

缓存：内存缓存 CACHE_TTL 秒；并发解签提速。
仅供个人学习、自用，请勿公开传播。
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

# ---- 可配置项（也可在函数控制台用环境变量覆盖）----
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
CACHE_TTL = int(os.environ.get("CACHE_TTL", "600"))
MAX_MATCHES = int(os.environ.get("MAX_MATCHES", "40"))     # 最多处理多少场比赛
MAX_SOURCES = int(os.environ.get("MAX_SOURCES", "9"))      # 每场最多几个播放源
WORKERS = int(os.environ.get("WORKERS", "16"))             # 并发解签线程数
TIMEOUT = int(os.environ.get("TIMEOUT", "10"))

# paps.html 的 XXTEA 密钥（从混淆 JS 中还原，稳定值）
XXTEA_KEY = os.environ.get("XXTEA_KEY", "ABCDEFGHIJKLMNOPQRSTUVWX").encode("utf-8")

# 流域名重写：源站解签给出的 hdl3.hwshb.com 是不存在的域名（NXDOMAIN），
# 电视端解析不了就会一直转圈；CDN 实际域名是 bhswh.com。
# 格式 "旧=新|旧=新"，可配多个；设为空字符串可关闭重写。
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

_cache = {"channels": None, "ts": 0, "count": 0}


def http_get(url, referer=None, timeout=None):
    timeout = timeout or TIMEOUT
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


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


# ---------------- 赛事清单 ----------------

def parse_index(js_text):
    """解析 index.js 的 document.write 序列，返回赛事列表"""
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
                    "league": c["league"] or "体育", "lines": c["lines"]})
    return out


# ---------------- 播放页多源 ----------------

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
    """解一个播放源 -> 真实 m3u8"""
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


def build_channels():
    """抓取全部赛事的全部播放源，返回 TVBox channel 列表"""
    js = http_get(INDEX_URL, timeout=20)
    matches = parse_index(js)
    if not matches:
        raise RuntimeError("赛事清单为空")

    jobs = []
    for m in matches[:MAX_MATCHES]:
        lk, sid = m["lines"][0]
        host = DEFAULT_PLAY_HOSTS.get(lk) or DEFAULT_PLAY_HOSTS["line1"]
        jobs.append((m, host, sid))
    page_urls = [f"{host}/play/steam{sid}.html" for _, host, sid in jobs]

    # 阶段 A：并发抓播放页
    pages = [None] * len(jobs)
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(http_get, url, host): i
                for i, (url, (_, host, _)) in enumerate(zip(page_urls, jobs))}
        for fut, i in futs.items():
            try:
                pages[i] = fut.result()
            except Exception:
                pages[i] = None

    # 阶段 B：并发解每个源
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
                                   "league": safe_name(m["league"]), "urls": [], "labels": []})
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
                             "urls": d["urls"], "labels": d["labels"]})
    return channels


def build_m3u(channels):
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    lines = ["#EXTM3U", f'#EXTINF:-1 group-title="说明",生成时间 {now}（实时解签·多源·零token）', "#"]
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
        if fmt in ("json", "tvbox", "1"):
            body = build_json(channels)
            ctype = "application/json; charset=utf-8"
        else:
            body, ctype = m3u, "application/vnd.apple.mpegurl; charset=utf-8"
        return {"statusCode": 200,
                "headers": {"Content-Type": ctype, "Cache-Control": "no-cache",
                            "Access-Control-Allow-Origin": "*"},
                "body": body, "isBase64Encoded": False}

    result = {"ok": True, "count": count, "channels": len(channels)}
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
    for c in ch[:3]:
        print(c["name"], "->", len(c["urls"]), c["labels"])
