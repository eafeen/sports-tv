# -*- coding: utf-8 -*-
"""
体育直播源生成器（无 token 直连源站版 / GitHub Actions）

原理（完全自给自足，不依赖任何第三方 token 或中转）：
  1. 从 JRKAN 站点首页拿 window.PLAY_HOSTS（base64 编码的 3 个播放域名）
     和 index.js?year=... 的地址
  2. index.js 是服务端动态生成的赛事清单，明文含：赛事名、主客队、开赛时间、线路ID
  3. 对每条线路：{host}/play/steam{线路ID}.html -> data-play 里解出 sm_id
     -> /play/{sm_id}.html -> msss.html?id=<urlencoded m3u8> -> 真实直连流
  4. 输出 live.m3u / live.txt，供 OK影视/TVBox「直播源」直接填 raw 地址

- 无任何 token、无 cqshushu、无代理；流地址直连源站 CDN
- 多域名镜像轮换，抗单域名失效
- 仅供个人学习、自用，请勿公开传播。
"""
import os
import re
import sys
import base64
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# 赛事清单脚本：托管在阿里云 OSS，无地域限制、无反爬、无需 token（主路径）
INDEX_URL = os.environ.get(
    "INDEX_URL",
    "https://im-imgs-bucket.oss-accelerate.aliyuncs.com/index.js",
)

# 播放域名（首页 PLAY_HOSTS 的 base64 解码结果，稳定；可配置覆盖）
# 首页若可访问会自动更新为最新值；海外/IP受限时直接用这些默认值
DEFAULT_PLAY_HOSTS = {
    "line1": "http://play.sportsteam368.com",
    "line2": "http://play.jgdhds.com",
    "line3": "http://play.sportsteam7777.com",
}
# 环境变量覆盖：格式 "line1=http://a.com|line2=http://b.com|line3=http://c.com"
_php = os.environ.get("PLAY_HOSTS", "").strip()
if _php:
    for _pair in _php.split("|"):
        if "=" in _pair:
            _k, _v = _pair.split("=", 1)
            DEFAULT_PLAY_HOSTS[_k.strip()] = _v.strip()

# JRKAN 镜像站首页（仅用于刷新 PLAY_HOSTS 的兜底路径；海外可能 403，失败不影响主路径）
SITE_HOSTS = os.environ.get(
    "SITE_HOSTS",
    "https://www.jrs15.com|https://www.jrs39.com|https://www.jrs80.com|https://www.jrs03.com",
).split("|")

REFERER = os.environ.get("REFERER", "")
OUT_DIR = os.environ.get("OUT_DIR", ".")
TIMEOUT = int(os.environ.get("TIMEOUT", "12"))
MAX_LINES = int(os.environ.get("MAX_LINES", "150"))
LINES_PER_MATCH = int(os.environ.get("LINES_PER_MATCH", "3"))  # 每场取几条线路

# 流域名重写（关键）：解签给出的 hdl3.hwshb.com 是不存在的域名（NXDOMAIN），
# 电视端解析不了会一直转圈；CDN 实际域名为 bhswh.com。格式 "旧=新|旧=新"。
REWRITE_PAIRS = []
for _pair in os.environ.get("STREAM_HOST_REWRITE", "hwshb.com=bhswh.com").split("|"):
    if "=" in _pair:
        _a, _b = _pair.split("=", 1)
        if _a.strip() and _b.strip():
            REWRITE_PAIRS.append((_a.strip(), _b.strip()))


def rewrite_stream_host(url):
    for old, new in REWRITE_PAIRS:
        url = url.replace(old, new)
    return url


def http_get(url, referer=None, timeout=None):
    timeout = timeout or TIMEOUT
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def parse_home(home_html, site_host):
    """从首页提取 index.js 完整地址和 PLAY_HOSTS（3个播放域名）"""
    # 首页里形如 src="//im-imgs-bucket.oss-accelerate.aliyuncs.com/index.js?year=20261207"
    idx = re.search(r'(?:src=["\']|["\'])((?:https?:)?//[^"\'\s>]*?index\.js\?year=\d+)', home_html)
    if not idx:
        idx = re.search(r'([^"\'\s>]*?index\.js\?year=\d+)', home_html)
    index_path = idx.group(1) if idx else None
    if index_path and index_path.startswith("//"):
        index_path = "https:" + index_path

    hosts = {}
    # PLAY_HOSTS = { line1: atob("..."), line2: atob("..."), ... }
    for m in re.finditer(r'(line[123])\s*:\s*atob\(\s*"([^"]+)"\s*\)', home_html):
        try:
            hosts[m.group(1)] = base64.b64decode(m.group(2)).decode("utf-8", "ignore")
        except Exception:
            pass
    return index_path, hosts


def parse_index(js_text):
    """
    解析 index.js 的 document.write 序列，返回赛事列表：
    [{name, time, lines:[(line_key, steam_id), ...]}]
    """
    matches = []
    cur = None
    for line in js_text.splitlines():
        if "data-lid=" in line and "lab_events" not in line:
            # 新赛事开始
            cur = {"name": "", "time": "", "lines": []}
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
        parts = [c.get("league", ""), c.get("home", ""), "VS", c.get("away", ""), c.get("time", "")]
        nm = " ".join(p for p in parts if p).strip()
        out.append({"name": nm, "league": c.get("league", ""), "lines": c["lines"]})
    return out


DIAG = []  # 收集前几条失败原因，便于海外环境排查


def resolve_steam(play_host, steam_id):
    """steam{id}.html -> sm_id -> /play/{sm_id}.html -> 真实 m3u8"""
    try:
        play_url = f"{play_host}/play/steam{steam_id}.html"
        html = http_get(play_url, referer=play_host)
        # data-play="...sm.html?id=NNN..." 或直接含 sm.html?id=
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
            sm_id = sm2.group(1) if sm2 else steam_id  # 兜底：直接用 steam_id
        inner = http_get(f"{play_host}/play/{sm_id}.html", referer=play_url)
        m3 = re.search(r'msss\.html\?id=([^"&\'\s]+)', inner)
        if m3:
            real = urllib.parse.unquote(m3.group(1))
        else:
            m2 = re.search(r'(https?:)?//[^"\'\s]+\.m3u8[^"\'\s]*', inner)
            if not m2:
                if len(DIAG) < 5:
                    DIAG.append(f"inner页无m3u8: {play_host} sm={sm_id} len={len(inner)}")
                return None
            real = m2.group(0)
        if real.startswith("//"):
            real = "https:" + real
        if "%3A%2F%2F" in real or "%3A//" in real:
            real = urllib.parse.unquote(real)
        if ".m3u8" not in real:
            return None
        return rewrite_stream_host(real)
    except Exception as e:
        if len(DIAG) < 5:
            DIAG.append(f"{play_host} steam={steam_id}: {type(e).__name__} {str(e)[:60]}")
        return None


def safe_name(s):
    s = re.sub(r"[\\/:*?\"<>|\r\n\t]", "", str(s))
    return s.strip()[:70]


def main():
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    print("=" * 64)
    print("体育直播源生成器(无token直连版)  ", now)
    print("=" * 64)

    # 1. 主路径：直接从 OSS 读 index.js（无地域限制、无反爬、无需 token）
    index_js = None
    play_hosts = dict(DEFAULT_PLAY_HOSTS)  # 先用内置播放域名
    used_site = INDEX_URL
    try:
        js = http_get(INDEX_URL, referer="", timeout=20)
        index_js = parse_index(js)
        print(f"[采用] OSS {INDEX_URL.split('/')[-1]}  赛事 {len(index_js)} 场")
    except Exception as e:
        print(f"[OSS失败] {str(e)[:60]}，尝试镜像首页兜底")

    # 兜底路径：若 OSS 失败，试站点首页里引用的 index.js（HOME 可能 403，尽力而为）
    if not index_js:
        for site in SITE_HOSTS:
            site = site.strip().rstrip("/")
            try:
                home = http_get(site + "/", referer=REFERER or site, timeout=20)
                idx_path, ph = parse_home(home, site)
                if not idx_path:
                    continue
                if ph:  # 首页能拿到就用它的最新播放域名
                    play_hosts.update(ph)
                js_url = idx_path if idx_path.startswith("http") else urllib.parse.urljoin(site + "/", idx_path)
                index_js = parse_index(http_get(js_url, referer=site, timeout=20))
                if index_js:
                    used_site = site
                    print(f"[采用-兜底] {site}  赛事 {len(index_js)} 场")
                    break
            except Exception as e:
                print(f"[跳过] {site} -> {str(e)[:60]}")

    if not index_js:
        print("[错误] OSS 与所有镜像均无法获取赛事清单，保留上次结果不覆盖")
        sys.exit(0)

    # 2. 逐场逐线路解签
    m3u_lines = ["#EXTM3U", f'#EXTINF:-1 group-title="说明",生成时间 {now}（每2小时自动刷新·无token直连）', "#"]
    txt_lines = []
    ok = 0
    fail = 0
    seen = set()
    for m in index_js[:MAX_LINES]:
        nm = safe_name(m["name"])
        grp = safe_name(m["league"] or "体育")
        for line_key, steam_id in m["lines"][:LINES_PER_MATCH]:
            host = play_hosts.get(line_key)
            if not host:
                continue
            real = resolve_steam(host, steam_id)
            if not real:
                fail += 1
                continue
            key = real.split("?")[0]
            if key in seen:
                continue
            seen.add(key)
            label = f"{nm} [{line_key}]"
            m3u_lines.append(f'#EXTINF:-1 group-title="{grp}",{label}')
            m3u_lines.append(real)
            txt_lines.append(f"{label},{real}")
            ok += 1
            if ok <= 10 or ok % 10 == 0:
                print(f"  [OK] {label[:50]}")

    print("-" * 64)
    print(f"解签成功 {ok} 条，失败/跳过 {fail} 条")
    if DIAG:
        print("[诊断] 前几条失败原因：")
        for d in DIAG:
            print("   ", d)

    if ok < 3:
        print("[错误] 成功数过少，疑似源站变更，保留上次结果不覆盖")
        sys.exit(0)

    os.makedirs(OUT_DIR, exist_ok=True)
    m3u_path = os.path.join(OUT_DIR, "live.m3u")
    txt_path = os.path.join(OUT_DIR, "live.txt")
    with open(m3u_path, "w", encoding="utf-8") as f:
        f.write("\n".join(m3u_lines) + "\n")
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write("\n".join(txt_lines) + "\n")

    print("=" * 64)
    print(f"生成完成：{ok} 条源（镜像 {used_site}）")
    print(f"  {m3u_path}\n  {txt_path}")
    print("提示：源站流带签名会过期，本文件由定时任务每2小时自动刷新。无任何 token 依赖。")


if __name__ == "__main__":
    main()
