# SportsTV 体育直播源（TVBox 自用配置）

从 `liu673cn/box` 精简出来的**体育看球专用** TVBox 配置，只保留看球相关站点。
仅供个人学习自用，请勿传播或商用。

## 目录结构

```
sport.json                 配置入口（TVBox 里填这个文件的 raw 地址）
libs/
  js/
    88看球.js               ⚽88看球    ← 网址在 host 行
    jrk.js                  ⚽JRKAN球迷 ← 网址在 host 行
    310直播.js              ⚽310看球   ← 网址在 host 行
    武享吧.js               🥎格斗直播  ← 网址在 host 行
    drpy2.min.js            drpy2 解析引擎（核心，勿动）
    cheerio.min.js          引擎依赖
    crypto-js.js            引擎依赖
    gbk.js                  编码依赖
    模板.js                 引擎依赖
  qie.py                    企鹅体育 py 采集器
  企鹅直播.json             企鹅直播 XPath 规则
fetch-deps.sh               （备用）从原仓库重新拉取依赖
```

## 在 TVBox / OK影视 里使用

1. 把本仓库推到 GitHub 后，设置 → 配置地址 → 填：
   ```
   https://raw.githubusercontent.com/<你的用户名>/<仓库名>/main/sport.json
   ```
   国内打不开 raw 时可换镜像：`https://ghproxy.net/https://raw.githubusercontent.com/...`
2. 返回首页，能看到「⚽88看球 / ⚽JRKAN球迷 / ⚽310看球 / 🥎格斗直播」即导入成功。
3. 需要一个**支持 drpy2 的新版** TVBox / OK影视 / 影音仓，老版不认这些站点。
4. 企鹅体育两个站点依赖 App 内置的 `py_qie` / `csp_XPath` 采集器，部分盒子可能不显示，属正常。

## 网址维护（核心）

哪个站打不开，通常就是站点换了域名。**只改对应脚本开头的 `host` 一行**，配置地址不用动：

| 站点 | 文件 | 维护位置 | 备用域名（写注释里了） |
|------|------|----------|----------------------|
| 88看球 | `libs/js/88看球.js` | 第 5 行 `host:` | `www.88kanqiu.cc` |
| JRKAN球迷 | `libs/js/jrk.js` | 第 6 行 `host:` | `www.jrkan365.com` / `www.jrskan.com` / `jrsyyds.com` / `www.jryyds.com` |
| 310看球 | `libs/js/310直播.js` | 第 4 行 `host:` | — |

改完提交推送即可：

```bash
git add .
git commit -m "update host"
git push
```

## 从零推到自己的 GitHub

在 GitHub 网页点 New 建一个**空仓库**（不要勾选初始化 README），然后在本机终端：

```bash
cd "C:/Users/Administrator/WorkBuddy/spaces/2026_12_15_10-32-30/SportsTV"
git init
git add .
git commit -m "sports tvbox source"
git branch -M main
git remote add origin https://github.com/<你的用户名>/<仓库名>.git
git push -u origin main
```

push 时若要求认证：GitHub → Settings → Developer settings → Personal access tokens 生成 token（勾 `repo`），
在密码框粘贴 token。**不要把 token 写进命令或提交到仓库。**

## 依赖坏了怎么修

`drpy2.min.js` 等引擎文件一般不用动。若疑似损坏，在本机终端跑 `bash fetch-deps.sh`
从 `liu673cn/box` 重新拉取全部依赖（需要能连 GitHub raw）。

## 说明

- 这些是**动态抓取的体育站点**，不是固定频道 m3u；比赛结束即失效，靠站点自身更新。
- 站点域名和解析规则会变，维护就是改 `host` + 偶尔更新规则，属于正常保养。
- 仅供个人学习自用，请勿传播、勿商用。
