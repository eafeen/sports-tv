#!/usr/bin/env bash
# 一键补全依赖文件（在你自己能访问 GitHub 的网络下运行）
# 用法：在 SportsTV 目录里执行  bash fetch-deps.sh
set -u
SRC="https://raw.githubusercontent.com/liu673cn/box/main"
cd "$(dirname "$0")"
mkdir -p libs/js libs

echo ">> drpy2.min.js （drpy 站点核心引擎，必须）"
curl -fsSL "$SRC/libs/js/drpy2.min.js" -o libs/js/drpy2.min.js && echo "   OK" || echo "   [失败] 稍后重试或手动下载"

echo ">> qie.py （企鹅体育 python 采集器）"
curl -fsSL "$SRC/libs/qie.py" -o libs/qie.py && echo "   OK" || echo "   [跳过] 不影响看球站点"

echo ">> 企鹅直播.json （企鹅直播 xpath 配置）"
curl -fsSL "$SRC/libs/%E4%BC%81%E9%B9%85%E7%9B%B4%E6%92%AD.json" -o libs/企鹅直播.json && echo "   OK" || echo "   [跳过] 不影响看球站点"

echo ""
echo "完成。当前项目文件："
find . -type f -not -path './.git/*' | sort
