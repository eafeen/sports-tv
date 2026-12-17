var rule = {
  // ========== 维护区：网址失效时，只改下面 host 这一行 ==========
  // 现用域名：https://www.88kanqiu.bar/  （2026-12 实测可用）
  // 备用域名：https://www.88kanqiu.tw/  https://www.88zhibo.me/
  title: '88看球',
  host: 'https://www.88kanqiu.bar/',
  // ============================================================
  url: '/',
  searchUrl: '',
  searchable: 0,
  quickSearch: 0,
  // 分类：侧栏 nav-pills 里的 a，取链接中的 /match/{id}/live 的 id 作为分类
  class_parse: '.live-nav-pills li a;a&&Text;a&&href;/match/(\\d+)/live',
  headers: { 'User-Agent': 'PC_UA' },
  timeout: 8000,
  play_parse: true,
  lazy: '',
  limit: 6,
  double: false,
  推荐: '*',
  // 一级：赛事列表项 .group-game-item
  // 媒体结构：标题=赛事类型+队名；图片=img data-src；描述=队名；备注=开赛时间；链接=a href (/live/{id}/play)
  一级: {
    'div': '.group-game-item',
    'title': '.game-type&&Text;.team-name:eq(0)&&Text;.team-name:eq(1)&&Text',
    'img': 'img&&data-src',
    'desc': '.team-name:eq(0)&&Text;.team-name:eq(1)&&Text',
    '备注': '.category-game-time&&Text',
    'url': '.btn&&href'
  },
  二级: {
    "title": ".game-info-container&&Text;.game-name&&Text",
    "img": "img&&src",
    "desc": ";;;.team-name:eq(0)&&Text;.team-name:eq(1)&&Text",
    "content": ".game-time&&Text",
    "tabs": "js:TABS=['实时直播']",
    // 取流原理（2026-12 实测）：
    // 详情页 /live/{id}/play 把线路藏在混淆 JS 里，但存在干净接口 /live/{id}/source，
    // 返回 {"data": "盐+base64(盐)"}，base64 解开后是 {links:[{url,name}]}。
    // 这里：从详情页 url 提取 id → 请求 /live/{id}/source → 正则抓 eyJ 开头的 base64 →
    // 用 CryptoJS 解码 → JSON.parse → 拼成 名称$地址，多条线路用 # 分隔。
    "lists": "js:LISTS=[];" +
      "var mid=(input.match(/\\/live\\/(\\d+)/)||[])[1];" +
      "if(mid){" +
        "var h=request('/live/'+mid+'/source');" +
        "var m=(h||'').match(/(eyJ[A-Za-z0-9+\\/=]+)/);" +
        "if(m){try{" +
          "var j=JSON.parse(CryptoJS.enc.Utf8.stringify(CryptoJS.enc.Base64.parse(m[1])));" +
          "var d=(j.links||[]).map(function(it){return (it.name||'线路')+'$'+it.url;});" +
          "TABS.forEach(function(tab){LISTS.push(d)});" +
        "}catch(e){}}" +
      "}"
  },
  搜索: ''
}
