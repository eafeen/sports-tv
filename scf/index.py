# -*- coding: utf-8 -*-
"""
腾讯云函数 SCF · JRKAN 体育直播源（零 token / 国内 IP 实时解签）

原理：
  - 从阿里云 OSS 读赛事清单 index.js（赛事名/对阵/时间/线路ID，无 token）
  - 国内 IP 解签：steam{id}.html -> sm.html?id=N -> /play/N.html -> m3u8
  - 纯标准库，无第三方依赖

两种触发：
  1) HTTP 触发（函数 URL）：GET 即返回最新 m3u，OK影视「直播源」直接填函数 URL —— 推荐，零 token
  2) 定时触发：可选把 m3u 写回 GitHub（配 GITHUB_TOKEN 才写），保住 raw 地址

缓存：内存缓存 CACHE_TTL 秒，避免每次请求都全量解签；并发解签提速。
仅供个人学习、自用，请勿公开传播。
"""
import os
import re
import json
import base64
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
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
CACHE_TTL = int(os.environ.get("CACHE_TTL", "600"))       # 内存缓存秒数
LINES_PER_MATCH = int(os.environ.get("LINES_PER_MATCH", "3"))
MAX_MATCHES = int(os.environ.get("MAX_MATCHES", "60"))
TIMEOUT = int(os.environ.get("TIMEOUT", "10"))

# 流域名重写（关键）：源站解签给出的 hdl3.hwshb.com 是不存在的域名（NXDOMAIN），
# 电视端解析不了就会一直转圈；CDN 实际域名是 bhswh.com（hdl3/hdl5 均如此）。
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

_cache = {"m3u": None, "ts": 0, "count": 0}


def http_get(url, referer=None, timeout=None):
    timeout = timeout or TIMEOUT
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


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


def resolve_steam(play_host, steam_id):
    """steam{id}.html -> sm_id -> /play/{sm_id}.html -> 真实 m3u8"""
    try:
        play_url = f"{play_host}/play/steam{steam_id}.html"
        html = http_get(play_url, referer=play_host)
        m = re.search(r'(?:data-play="|sm\.html\?id=)([^"&\']+)', html)
        sm_id = None
        if m:
            sm2 = re.search(r'sm\.html\?id=(\d+)', m.group(0))
            if sm2:
                sm_id = sm2.group(1)
            elif m.group(1).isdigit():
                sm_id = m.group(1)
        if not sm_id:
            sm2 = re.search(r'sm\.html\?id=(\d+)', html)
            sm_id = sm2.group(1) if sm2 else steam_id
        inner = http_get(f"{play_host}/play/{sm_id}.html", referer=play_url)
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
    except Exception:
        return None


def safe_name(s):
    return re.sub(r"[\\/:*?\"<>|\r\n\t]", "", str(s)).strip()[:70]


def build_m3u():
    """生成 m3u 文本，返回 (m3u_str, 条数)"""
    js = http_get(INDEX_URL, timeout=20)
    matches = parse_index(js)
    if not matches:
        raise RuntimeError("赛事清单为空")

    tasks = []
    for m in matches[:MAX_MATCHES]:
        for lk, sid in m["lines"][:LINES_PER_MATCH]:
            host = DEFAULT_PLAY_HOSTS.get(lk)
            if host:
                tasks.append((m, lk, sid, host))

    results = [None] * len(tasks)
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(resolve_steam, t[3], t[2]): i for i, t in enumerate(tasks)}
        for fut in as_completed(futs):
            i = futs[fut]
            try:
                results[i] = fut.result()
            except Exception:
                results[i] = None

    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    lines = ["#EXTM3U", f'#EXTINF:-1 group-title="说明",生成时间 {now}（实时解签·零token）', "#"]
    seen = set()
    count = 0
    for (m, lk, sid, host), real in zip(tasks, results):
        if not real:
            continue
        key = real.split("?")[0]
        if key in seen:
            continue
        seen.add(key)
        grp = safe_name(m["league"])
        label = f'{safe_name(m["name"])} [{lk}]'
        lines.append(f'#EXTINF:-1 group-title="{grp}",{label}')
        lines.append(real)
        count += 1
    return "\n".join(lines) + "\n", count


def get_m3u(force=False):
    """带内存缓存地取 m3u"""
    import time as _t
    now = _t.time()
    if not force and _cache["m3u"] and (now - _cache["ts"] < CACHE_TTL):
        return _cache["m3u"], _cache["count"]
    m3u, count = build_m3u()
    if count < 3:
        raise RuntimeError(f"解签成功数过少({count})，疑似源站变更")
    _cache["m3u"], _cache["ts"], _cache["count"] = m3u, now, count
    return m3u, count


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
        force = False
        if is_http:
            qs = event.get("queryString") or {}
            force = str(qs.get("force", "")).lower() in ("1", "true", "yes")
        m3u, count = get_m3u(force=force)
    except Exception as e:
        msg = f"生成失败: {type(e).__name__} {str(e)[:120]}"
        if is_http:
            return {"statusCode": 500, "headers": {"Content-Type": "text/plain; charset=utf-8"},
                    "body": msg, "isBase64Encoded": False}
        return {"ok": False, "error": msg}

    if is_http:
        return {"statusCode": 200,
                "headers": {"Content-Type": "application/vnd.apple.mpegurl; charset=utf-8",
                            "Cache-Control": "no-cache", "Access-Control-Allow-Origin": "*"},
                "body": m3u, "isBase64Encoded": False}

    # 定时触发：可选写回 GitHub（配了 GITHUB_TOKEN 才写）
    result = {"ok": True, "count": count}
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
    # 本地自测
    print(main_handler({"httpMethod": "GET", "queryString": {}}, None)["body"][:500])
