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
    // 关键：drpy 的 request() 不会自动拼 host，必须传完整 URL！
    // 所以从 input（详情页完整URL）里提取域名 base，再拼 /live/{id}/source。
    // 这样域名换了，只要 host 改了、一级能列出赛事，取流就自动跟随新域名。
    "lists": "js:LISTS=[];" +
      "var base=(input.match(/^(https?:\\/\\/[^/]+)/)||[])[1]||'https://www.88kanqiu.bar';" +
      "var mid=(input.match(/\\/live\\/(\\d+)/)||[])[1];" +
      "if(mid){" +
        "var h=request(base+'/live/'+mid+'/source');" +
        "var m=(h||'').match(/(eyJ[A-Za-z0-9+\\/=]+)/);" +
        "if(m){try{" +
          "var txt=CryptoJS.enc.Utf8.stringify(CryptoJS.enc.Base64.parse(m[1]));" +
          "var j=JSON.parse(txt);" +
          "var d=(j.links||[]).map(function(it){return (it.name||'线路')+'$'+it.url;});" +
          "TABS.forEach(function(tab){LISTS.push(d)});" +
        "}catch(e){log('88解流失败:'+e.message)}}" +
      "}"
  },
  搜索: ''
}
