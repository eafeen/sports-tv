# -*- coding: utf-8 -*-
"""
体育直播源生成器（GitHub Actions 版）
原理：读取上游直播清单 -> 逐条解签 -> 提取真实 m3u8 -> 输出稳定 m3u/txt
- 上游清单默认来自 cqshushu（仅作"线路清单"，token 放环境变量 CQ_TOKEN）
- 解签逻辑为本地实现，不依赖任何第三方中转，生成的流地址直连源站 CDN
- 供 GitHub Actions 定时刷新，TVBox/OK影视填本仓库 raw 地址即可
仅供个人学习、自用，请勿公开传播。
"""
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# 上游清单地址（可配置：换成任意能提供同格式 m3u 的源）
# 环境变量覆盖优先级：LIST_URLS > 内置默认
LIST_URLS = os.environ.get(
    "LIST_URLS",
    "http://iptv.cqshushu.com/jrs.php?p=video&type=m3u&&token={token}|"
    "http://iptv.cqshushu.com/88kq.php?p=video&type=m3u&&token={token}",
).split("|")

# cqshushu token：只用来读清单，放 GitHub Secrets / 环境变量，不写死在仓库
CQ_TOKEN = os.environ.get("CQ_TOKEN", "").strip()

# 解签时的 Referer（部分源站校验）
REFERER = os.environ.get("REFERER", "https://www.jrs15.com/")

# 是否把解出的直连流再包一层 cqshushu 中转（当电视端直连源站 DNS 失败时开启）
# 开启后每条流地址为 iptv.cqshushu.com/xxx.php?url=<编码播放页>&token=<CQ_TOKEN>
# 注意：这会把 token 暴露在生成的 m3u 里，且仍受 token 有效期限制；默认关闭=纯直连
USE_RELAY = os.environ.get("USE_RELAY", "0") == "1"

# 输出目录（Actions 里=仓库根；本地可覆盖）
OUT_DIR = os.environ.get("OUT_DIR", ".")

# 解签并发/超时
TIMEOUT = int(os.environ.get("TIMEOUT", "12"))
MAX_LINES = int(os.environ.get("MAX_LINES", "120"))


def http_get(url, referer=None, timeout=None):
    timeout = timeout or TIMEOUT
    headers = {
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def parse_m3u(text):
    """解析 m3u，返回 [(名称, 地址)]"""
    lines = text.splitlines()
    items = []
    for i, line in enumerate(lines):
        if line.startswith("#EXTINF"):
            name = line.split(",", 1)[-1].strip()
            if i + 1 < len(lines) and lines[i + 1].strip() and not lines[i + 1].startswith("#"):
                items.append((name, lines[i + 1].strip()))
    return items


def extract_play_url(channel_url):
    """从频道地址里取出真实播放页 URL（cqshushu 中转格式 ?url=<encoded>）"""
    if "url=" not in channel_url:
        return None
    m = re.search(r"[?&]url=([^&]+)", channel_url)
    if not m:
        return None
    dec = urllib.parse.unquote(m.group(1))
    # 可能多层编码
    if "%" in dec and "http" in dec:
        dec = urllib.parse.unquote(dec)
    if dec.startswith("http"):
        return dec
    return None


def resolve_stream(play_url):
    """
    从播放页解签出真实 m3u8（直连源站 CDN，无第三方 token）。
    支持两类：
      A) sm.html?id=<线路ID>  -> /play/<线路ID>.html -> msss.html?id=<urlencoded m3u8>
      B) steam<ID>.html       -> 直接拼 /play/<ID>.html -> 同上
    """
    try:
        pu = urllib.parse.urlparse(play_url)
        host = pu.scheme + "://" + pu.netloc
        qs = urllib.parse.parse_qs(pu.query)

        # A) sm.html?id=NNN
        if "sm.html" in pu.path:
            pid = (qs.get("id") or [None])[0]
            if not pid:
                return None
            inner_url = f"{host}/play/{pid}.html"
        # B) steamNNN.html
        elif "steam" in pu.path:
            m = re.search(r"steam(\d+)\.html", pu.path)
            if not m:
                return None
            pid = m.group(1)
            inner_url = f"{host}/play/{pid}.html"
        else:
            return None

        inner = http_get(inner_url, referer=play_url)
        # iframe src=msss.html?id=<encoded m3u8>  或直接含 m3u8
        m = re.search(r"msss\.html\?id=([^\"&'\s]+)", inner)
        if m:
            real = urllib.parse.unquote(m.group(1))
        else:
            m2 = re.search(r"(https?:)?//[^\"'\s]+\.m3u8[^\"'\s]*", inner)
            if not m2:
                return None
            real = m2.group(0)
            if real.startswith("//"):
                real = "https:" + real
        if real.startswith("//"):
            real = "https:" + real
        # 去掉二次编码残留
        if "%3A%2F%2F" in real or "%3A//" in real:
            real = urllib.parse.unquote(real)
        if ".m3u8" not in real:
            return None
        return real
    except Exception:
        return None


def safe_name(s):
    s = re.sub(r"[\\/:*?\"<>|\r\n\t]", "", str(s))
    return s.strip()[:60]


def group_of(name):
    m = re.match(r"\[([^\]]+)\]", name)
    if m:
        return m.group(1)[:20]
    first = name.split()[0] if name else "体育"
    return first[:20]


def main():
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    print("=" * 64)
    print("体育直播源生成器  ", now)
    print("=" * 64)

    if not CQ_TOKEN:
        print("[警告] 未设置 CQ_TOKEN，将跳过需要 token 的上游清单")

    # 1. 读取上游清单
    channels = []
    seen = set()
    for tmpl in LIST_URLS:
        url = tmpl.replace("{token}", CQ_TOKEN)
        try:
            text = http_get(url, referer="http://iptv.cqshushu.com/", timeout=20)
        except Exception as e:
            print(f"[清单请求失败] {url[:80]} -> {e}")
            continue
        items = parse_m3u(text)
        print(f"清单 {url.split('?')[0].split('/')[-1]}: {len(items)} 条")
        for name, addr in items:
            # 过滤公告/说明类非赛事条目
            if any(k in name for k in ("到期日期", "续期", "公告", "请购买", "TOKEN", "说明", "测试频道")):
                continue
            if addr in seen:
                continue
            seen.add(addr)
            channels.append((name, addr))

    print(f"合计 {len(channels)} 条频道（去重后）")
    if not channels:
        print("[错误] 未获取到任何频道，保留上次结果不覆盖")
        sys.exit(0)

    # 2. 逐条解签（按真实流地址去重，避免多个镜像 host 产生重复条目）
    m3u_lines = ["#EXTM3U", f'#EXTINF:-1 group-title="说明",生成时间 {now}（每2小时自动刷新）', "#"]
    txt_lines = []
    ok = 0
    fail = 0
    seen_stream = set()
    for name, addr in channels[:MAX_LINES]:
        play_url = extract_play_url(addr)
        # 已经是直连 m3u8 的，直接用
        if not play_url and (".m3u8" in addr or ".flv" in addr or ".mp4" in addr):
            real = addr
        else:
            real = resolve_stream(play_url) if play_url else None
        if not real:
            fail += 1
            continue
        # 用去掉签名参数的路径做去重键（同一场同一线路在不同镜像 host 上会重复）
        key = real.split("?")[0]
        if key in seen_stream:
            continue
        seen_stream.add(key)
        nm = safe_name(name)
        grp = group_of(nm)
        m3u_lines.append(f'#EXTINF:-1 group-title="{grp}",{nm}')
        m3u_lines.append(real)
        txt_lines.append(f"{nm},{real}")
        ok += 1
        if ok <= 8 or ok % 10 == 0:
            print(f"  [OK] {nm[:40]}")

    print("-" * 64)
    print(f"解签成功 {ok} 条，失败/跳过 {fail} 条")

    if ok < 3:
        print("[错误] 成功数过少，疑似上游变更或 token 失效，保留上次结果不覆盖")
        sys.exit(0)

    # 3. 写出（带生成时间注释，方便排查是否停更）
    os.makedirs(OUT_DIR, exist_ok=True)
    m3u_path = os.path.join(OUT_DIR, "live.m3u")
    txt_path = os.path.join(OUT_DIR, "live.txt")
    with open(m3u_path, "w", encoding="utf-8") as f:
        f.write("\n".join(m3u_lines) + "\n")
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write("\n".join(txt_lines) + "\n")

    print("=" * 64)
    print(f"生成完成：{ok} 条源")
    print(f"  {m3u_path}")
    print(f"  {txt_path}")
    print("提示：源站流带 token/签名，会过期；本文件由定时任务每隔2小时自动刷新。")


if __name__ == "__main__":
    main()
