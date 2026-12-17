# SportsTV 体育直播源（TVBox / OK影视 自用配置）

体育看球专用配置，只保留看球相关站点。仅供个人学习自用，请勿传播或商用。

本仓库有**两套方案**，推荐使用【方案 A】：

| 方案 | 配置文件 | 实现方式 | 状态 |
|------|----------|----------|------|
| **A（推荐·已验证能播）** | `sports.json` | 内置采集器 jar（`csp_Sports88` 等） | ✅ OK影视实测 88看球可播 |
| B（备选·可自维护网址） | `sport.json` | drpy2 JS 规则 | 接口变更后易失效，需手动改规则 |

---

## 方案 A：内置采集器版（推荐，`sports.json`）

### 为什么它能播

88看球等站点在 TVBox 生态里靠的是**内置采集器**（`csp_Sports88`），域名和私有接口/key 硬编码在 spider.jar 的 dex 里，不读 drpy 规则、也不读你在配置里改的 host。这就是之前 drpy 版怎么换网址都没内容、而这份开箱即用的原因。

代价：网址写死在 jar 里，**你无法自己改网址**；好处：站点换域名也免疫，只要 jar 持续更新就能看。

### 站点列表

- ⚽ 88看球（`csp_Sports88`）
- ⚽ 飞球体育（`csp_SportsFeiqiu`）
- ⚽ 瓜子体育（`csp_SportsGuazi`）
- ⚽ 咖啡体育（`csp_SportsKafei`）

### 在 OK影视 / TVBox 里使用

设置 → 配置地址 → 填（注意仓库路径里的 `SportsTV/` 层级）：

```
https://raw.githubusercontent.com/eafeen/sports-tv/main/SportsTV/sports.json
```

国内 raw 打不开时可换镜像前缀：`https://ghproxy.net/https://raw.githubusercontent.com/...`

能看到 4 个 ⚽ 站点即导入成功，点进 88看球有赛事列表、能播即正常。

### spider.jar（核心文件）

路径：`libs/spider.jar`（1.8MB）

- md5：`74f28d2b50645632151773ca8ce89270`
- sha256：`1b38b1da1209ccd748c6e105437782ad7d8ad73b67cecf99ce5d0a82062b1dd0`
- 来源：`niuber/niuber` 仓库的 `tvbox/TVBoxOSC/tvbox/spider.jar`（已解压验证 dex 内含 Sports88/Feiqiu/Guazi/Kafei 采集器类与 `88kanqiu.la` host）

`sports.json` 里的 spider 字段用的是**你自己仓库的直连地址**：
```
https://raw.githubusercontent.com/eafeen/sports-tv/main/SportsTV/libs/spider.jar
```
这样不依赖第三方 gh-proxy。若你仓库的 jar 地址失效，可临时换成 niuber 原仓库直连（同样无代理）：
```
https://raw.githubusercontent.com/niuber/niuber/main/tvbox/TVBoxOSC/tvbox/spider.jar
```

### 后续维护

- **jar 老化不能播了**：去 `niuber/niuber`、`niubihu1/tvbox` 等仓库找更新的 spider.jar，下载覆盖 `libs/spider.jar`，md5 变了就同步改 README 里的校验值。
- **想彻底自己掌控**：jar 是编译产物无法直接改域名，只能整体替换；要自维护网址得回到方案 B 的 drpy 路线。

---

## 方案 B：drpy2 JS 规则版（备选，`sport.json`）

### 目录结构

```
sport.json                 配置入口
sports.json                方案A 配置入口（推荐）
libs/
  spider.jar               方案A 的内置采集器
  js/
    88看球.js               ⚽88看球    ← 网址在 host 行
    jrk.js                  ⚽JRKAN球迷 ← 网址在 host 行
    310直播.js              ⚽310看球   ← 网址在 host 行
    武享吧.js               🥎格斗直播  ← 网址在 host 行
    drpy2.min.js            drpy2 解析引擎（核心，勿动）
    cheerio.min.js / crypto-js.js / gbk.js / 模板.js   引擎依赖
  qie.py                    企鹅体育 py 采集器
  企鹅直播.json             企鹅直播 XPath 规则
```

### 使用

配置地址填 `.../main/SportsTV/sport.json`，需要一个**支持 drpy2 的新版** TVBox / OK影视。

### 网址维护（2026-12 实测）

| 站点 | 状态 | 说明 |
|------|------|------|
| 88看球 | ⚠️ 已修复但易再失效 | `88看球.js`：host=`88kanqiu.bar`，取流走隐藏接口 `/live/{id}/source`。**曾因 request 传相对路径导致"暂无线路"，已改为从 input 自动提取域名 + 完整 URL** |
| JRKAN球迷 (jrs15) | ❌ drpy 无法适配 | AES 加密接口动态渲染，赛事 ID 与播放页 ID 两套体系，抓不到流。用 `jrs-source/gen_source.py` 另生成 m3u |
| 310看球 | ⚠️ 未验证 | `www.310.tv` 实测 502 |

**关键教训：drpy 规则 js 里的 request 一律用完整 URL，绝不用相对路径**（赛事能显示但无线路的高频原因）。

---

## 推送到 GitHub

GitHub 网页建**空仓库**（不勾初始化 README），本机终端：

```bash
cd "C:/Users/Administrator/WorkBuddy/spaces/2026_12_15_10-32-30/SportsTV"
git add .
git commit -m "add built-in spider sports config"
git branch -M main
git remote add origin https://github.com/eafeen/sports-tv.git
git push -u origin main
```

cmd 里若无 git，用 `push-to-github.bat`（自动定位 WorkBuddy 便携 git）。认证用 Personal Access Token（勾 `repo`），**不要把 token 写进命令或提交到仓库**。

不想用 git 就走网页上传：见 `网页上传说明.md`，把整个 SportsTV 文件夹拖进去即可（保留 libs 目录结构）。

## 说明

- 这些是**动态抓取的体育站点**，不是固定频道 m3u；比赛结束即失效，靠站点自身更新。
- 仅供个人学习自用，请勿传播、勿商用。
