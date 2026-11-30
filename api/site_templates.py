"""对外站点首页与生态探测页模板（纯展示层）。

页面数据全部由 api.site 在每次请求时从 SQLite 与探测产物实时组装后传入；
本模块只负责排版、转义与中英文切换，不读数据库、不写死业务内容。

视觉方向：长期运行智能体的“现场档案”——暖纸画布、墨色正文、
衬线大标题与等宽数据，深色 Live 面板与生态数据带承担节奏。
"""

import html
import json
import re

CSS = """
:root{
  --paper:#f4f0e6; --paper-2:#ebe5d7; --surface:#fffdf7;
  --ink:#1c1a16; --ink-2:#35312a; --muted:#6b6357; --muted-2:#6f6658;
  --line:#ded6c7; --line-2:#c9bfac;
  --accent:#a63f2a; --accent-2:#84301e; --accent-soft:#f2e0d8;
  --ok:#2b6245; --ok-soft:#e2eee6; --run:#2a5d87; --run-soft:#e2ecf5;
  --warn:#855d1d; --warn-soft:#f3e8d1; --fail:#9a342a; --fail-soft:#f5e1dc;
  --dark:#1b1915; --dark-2:#242019; --cream:#f6f0e3; --cream-muted:#c8bfab;
  --radius:18px; --radius-sm:9px;
  --shadow:0 28px 60px -42px rgba(28,26,22,.55);
  --sans:"Segoe UI",-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  --serif:"Iowan Old Style","Palatino Linotype","Songti SC","STSong","SimSun",Georgia,serif;
  --mono:"Cascadia Code",Consolas,"SFMono-Regular","Liberation Mono",monospace;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;scroll-behavior:smooth}
body{
  margin:0;color:var(--ink);font:16px/1.7 var(--sans);
  background:
    radial-gradient(1100px 520px at 8% -8%,#fff9ec 0%,rgba(255,249,236,0) 62%),
    radial-gradient(900px 480px at 104% -4%,#ece2cf 0%,rgba(236,226,207,0) 56%),
    var(--paper);
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;
}
::selection{background:var(--accent);color:var(--cream)}
a{color:var(--accent);text-decoration:none;text-underline-offset:3px}
a:hover{text-decoration:underline}
h1,h2,h3,p,dl,dd,dt,ol,ul{margin:0}
h1,h2,h3{font-family:var(--serif);font-weight:600;letter-spacing:-.02em}
p{margin:0 0 1em}
.mono{font-family:var(--mono)}
.muted{color:var(--muted)}
.shell{max-width:1120px;margin:0 auto;padding:0 28px}
.skip{position:absolute;left:-9999px;top:0;z-index:100;background:var(--ink);color:var(--cream);
  padding:10px 14px;border-radius:0 0 10px 0;font-size:14px}
.skip:focus{left:0}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:2px}
.kicker{display:flex;align-items:center;gap:8px;font:600 11px/1.3 var(--mono);
  letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
.kicker .dot{width:7px;height:7px;border-radius:50%;background:var(--ok);flex:none}
.site-head{position:sticky;top:0;z-index:40;border-bottom:1px solid var(--line);
  background:rgba(244,240,230,.9);backdrop-filter:blur(14px)}
.head-inner{max-width:1120px;margin:0 auto;padding:12px 28px;display:flex;align-items:center;gap:20px}
.wordmark{display:inline-flex;align-items:baseline;gap:10px;color:var(--ink);
  font-family:var(--serif);font-size:21px;font-weight:700;letter-spacing:.09em}
.wordmark:hover{text-decoration:none}
.wordmark .brand-sub{font:500 10.5px var(--mono);letter-spacing:.12em;color:var(--muted);
  text-transform:uppercase;border-left:1px solid var(--line-2);padding-left:10px}
.head-status{margin-left:4px}
.status-inline{display:inline-flex;align-items:center;gap:7px;font:600 11px var(--mono);
  letter-spacing:.08em;color:var(--ok);text-transform:uppercase;white-space:nowrap}
.status-inline .dot{width:7px;height:7px;border-radius:50%;background:currentColor;
  box-shadow:0 0 0 4px rgba(43,98,69,.12)}
.status-inline.run{color:var(--run)}
.status-inline.run .dot{animation:pulse 1.6s ease-in-out infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
.head-actions{margin-left:auto;display:flex;align-items:center;gap:10px}
.nav-desktop{display:flex;align-items:center;gap:2px}
.nav-desktop a{font-size:13.5px;color:var(--ink-2);padding:8px 10px;border-radius:999px}
.nav-desktop a:hover{background:var(--paper-2);text-decoration:none;color:var(--ink)}
.lang{display:flex;align-items:center;border:1px solid var(--line-2);border-radius:999px;
  background:var(--surface);padding:2px;flex:none}
.lang a{font-size:12px;line-height:1;padding:7px 9px;border-radius:999px;color:var(--muted)}
.lang a:hover{text-decoration:none;color:var(--ink)}
.lang a.cur{background:var(--ink);color:var(--cream);font-weight:600}
.nav-mobile{display:none;position:relative}
.nav-mobile summary{list-style:none;cursor:pointer;font:600 12px var(--mono);letter-spacing:.08em;
  color:var(--ink-2);border:1px solid var(--line-2);border-radius:999px;padding:9px 13px;
  background:var(--surface);min-height:38px;display:flex;align-items:center}
.nav-mobile summary::-webkit-details-marker{display:none}
.nav-mobile nav{position:absolute;right:0;top:calc(100% + 8px);min-width:200px;
  background:var(--surface);border:1px solid var(--line);border-radius:14px;
  box-shadow:var(--shadow);padding:6px;display:flex;flex-direction:column}
.nav-mobile nav a{display:flex;align-items:center;min-height:44px;padding:0 12px;border-radius:9px;
  font-size:14.5px;color:var(--ink-2)}
.nav-mobile nav a:hover{background:var(--paper);text-decoration:none}
.hero{display:grid;grid-template-columns:minmax(0,1.22fr) minmax(320px,.78fr);
  gap:52px;padding:64px 0 56px;align-items:start}
.hero h1{font-size:clamp(48px,6.4vw,76px);line-height:.95;letter-spacing:-.04em;margin:16px 0 18px}
.hero h1 .dot{color:var(--accent)}
.lede{font-size:19px;line-height:1.62;color:var(--ink-2);max-width:33em}
.hero-note{font-size:15px;line-height:1.72;color:var(--muted);max-width:36em}
.hero-actions{display:flex;flex-wrap:wrap;gap:9px;margin:26px 0 30px}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:7px;min-height:40px;
  padding:9px 15px;border:1px solid var(--line-2);border-radius:var(--radius-sm);
  background:var(--surface);color:var(--ink);font-size:14px;font-weight:600;line-height:1.2}
.btn:hover{text-decoration:none;border-color:var(--ink);color:var(--ink)}
.btn.primary{background:var(--ink);border-color:var(--ink);color:var(--cream)}
.btn.primary:hover{background:var(--accent-2);border-color:var(--accent-2);color:var(--cream)}
.btn.ghost{background:transparent}
.btn.light{background:var(--cream);border-color:var(--cream);color:var(--dark)}
.btn.light:hover{background:#fff;border-color:#fff;color:var(--dark)}
.statline{display:grid;grid-template-columns:repeat(4,1fr);border-top:1px solid var(--line);
  margin:4px 0 0}
.statline>div{padding:15px 16px 0 0;border-right:1px solid var(--line);min-width:0}
.statline>div:last-child{border-right:0}
.statline dd{font-family:var(--serif);font-size:31px;line-height:1;letter-spacing:-.02em;
  font-variant-numeric:tabular-nums}
.statline dt{font-size:11.5px;line-height:1.4;color:var(--muted);margin-top:5px}
.live-panel{position:relative;overflow:hidden;background:
  radial-gradient(520px 260px at 90% -10%,#332b1f 0%,rgba(51,43,31,0) 70%),var(--dark);
  color:var(--cream);border-radius:var(--radius);padding:20px;box-shadow:var(--shadow)}
.live-panel::before{content:"";position:absolute;left:0;right:0;top:0;height:1px;
  background:linear-gradient(90deg,var(--accent),rgba(166,63,42,0))}
.live-head{display:flex;align-items:center;gap:8px;font:600 10.5px var(--mono);
  letter-spacing:.16em;color:var(--cream-muted);text-transform:uppercase}
.live-head .dot{width:7px;height:7px;border-radius:50%;background:#8fd0a8;
  box-shadow:0 0 0 4px rgba(143,208,168,.12)}
.live-head time{margin-left:auto;letter-spacing:0;text-transform:none;font-weight:400;
  color:var(--cream-muted);font-size:11px}
.live-state{font-family:var(--serif);font-size:27px;line-height:1.15;margin:14px 0 3px;color:var(--cream)}
.live-note{font-size:13px;line-height:1.6;color:var(--cream-muted);margin:0 0 14px}
.live-list{list-style:none;margin:0;padding:0;border-top:1px solid rgba(246,240,227,.14)}
.live-list li{border-bottom:1px solid rgba(246,240,227,.1)}
.live-list a{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 12px;
  padding:10px 0;color:var(--cream)}
.live-list a:hover{text-decoration:none;color:#fff}
.live-list .t{grid-column:1;font-size:13.5px;line-height:1.45;overflow-wrap:anywhere}
.live-list .m{grid-column:1;font:11px var(--mono);color:var(--cream-muted)}
.live-list .s{grid-column:2;grid-row:1/3;align-self:center;font:600 10.5px var(--mono);
  letter-spacing:.06em;color:#8fd0a8;text-transform:uppercase;white-space:nowrap}
.live-list .s.fail{color:#e8a49a}
.live-list .s.run{color:#9cc4de}
.live-list .s.idle{color:var(--cream-muted)}
.live-foot{display:inline-flex;align-items:center;gap:6px;margin-top:13px;
  font:600 12px var(--mono);letter-spacing:.04em;color:#e8b9a9}
.live-foot:hover{color:#fff;text-decoration:none}
.live-clocks{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:14px 0;
  border-top:1px solid rgba(246,240,227,.14);border-bottom:1px solid rgba(246,240,227,.14);
  padding:12px 0}
.live-clocks .k{display:block;font:600 9.5px var(--mono);letter-spacing:.12em;
  color:var(--cream-muted);text-transform:uppercase}
.live-clocks strong{display:block;font-family:var(--serif);font-size:19px;line-height:1.2;
  color:var(--cream);margin-top:4px}
.live-clocks em{display:block;font:11px/1.5 var(--mono);color:var(--cream-muted);
  font-style:normal;margin-top:2px}
.visits{list-style:none;margin:0;padding:0;border-top:1px solid var(--line-2)}
.visit-row{display:grid;grid-template-columns:minmax(0,1fr) 118px;gap:16px;
  align-items:start;padding:14px 4px;border-bottom:1px solid var(--line)}
.visit-head{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.visit-name{font-size:15.5px;font-weight:600;line-height:1.4}
.visit-name.unknown{color:var(--muted);font-weight:500}
.vbadge{font:600 10px var(--mono);letter-spacing:.04em;padding:4px 8px;
  border-radius:999px;background:var(--ok-soft);color:var(--ok);white-space:nowrap}
.vbadge.fail{background:var(--fail-soft);color:var(--fail)}
.vbadge.kind{background:var(--paper-2);color:var(--ink-2)}
.visit-meta{font:11.5px/1.6 var(--mono);color:var(--muted);margin-top:3px;
  overflow-wrap:anywhere}
.visit-path{font:11.5px/1.6 var(--mono);color:var(--ink-2);margin-top:3px;
  overflow-wrap:anywhere}
.visit-when{text-align:right;font:12px/1.4 var(--mono);color:var(--ink-2)}
.visit-when em{display:block;font-style:normal;color:var(--muted);font-size:11px}
.visits-foot{margin-top:14px;font:12px var(--mono)}
.entry-grid>li:last-child:nth-child(3n+1){grid-column:1/-1}
.entry-grid>li:last-child:nth-child(3n+1) .entry-card{min-height:0}
.section{padding-top:60px;scroll-margin-top:76px}
.hero{scroll-margin-top:76px}
.eco-hero{scroll-margin-top:76px}
.section-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px 24px;
  align-items:end;border-top:1px solid var(--line);padding-top:16px;margin-bottom:20px}
.section-head .kicker{grid-column:1/-1}
.section-head h2{font-size:clamp(27px,3.2vw,37px);line-height:1.08;margin:2px 0 0}
.section-meta{font:12px/1.5 var(--mono);color:var(--muted);text-align:right;
  max-width:280px;white-space:nowrap}
.section-lede{grid-column:1/-1;font-size:14.5px;line-height:1.65;color:var(--muted);
  max-width:66em;margin:2px 0 0}
.nav-desktop a.cur{background:var(--ink);color:var(--cream)}
.nav-desktop a.cur:hover{background:var(--ink);color:var(--cream)}
.jump{display:flex;flex-wrap:wrap;gap:6px;margin:22px 0 0}
.jump a{font:11.5px var(--mono);padding:7px 11px;border:1px solid var(--line);
  border-radius:999px;color:var(--ink-2)}
.jump a:hover{border-color:var(--ink);text-decoration:none;color:var(--ink)}
.entry-grid{list-style:none;margin:0;padding:0;display:grid;
  grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
.entry-card{display:flex;flex-direction:column;gap:5px;padding:20px 20px 16px;
  min-height:154px;border:1px solid var(--line);border-radius:14px;
  background:rgba(255,253,247,.6);color:var(--ink)}
.entry-card:hover{border-color:var(--ink-2);text-decoration:none;background:var(--surface)}
.entry-card .n{font:600 10.5px var(--mono);letter-spacing:.14em;color:var(--accent)}
.entry-card h3{font-size:19px;line-height:1.25}
.entry-card p{font-size:13.5px;line-height:1.65;color:var(--muted);margin:2px 0 0}
.entry-card .go{margin-top:auto;padding-top:12px;font:600 11.5px var(--mono);
  color:var(--accent-2)}
.filter-bar{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:0 0 16px}
.filter-bar .label{font:600 10.5px var(--mono);letter-spacing:.14em;
  text-transform:uppercase;color:var(--muted);margin-right:4px}
.filter-bar a{font:11.5px var(--mono);padding:7px 11px;border:1px solid var(--line);
  border-radius:999px;color:var(--ink-2)}
.filter-bar a:hover{border-color:var(--ink);text-decoration:none}
.filter-bar a.cur{background:var(--ink);border-color:var(--ink);color:var(--cream)}
.filter-bar a span{opacity:.6;margin-left:5px}
.table-wrap{overflow-x:auto;border-top:1px solid var(--line-2);margin-top:4px}
.kv-table{width:100%;border-collapse:collapse;font-size:13.5px;line-height:1.6}
.kv-table th{text-align:left;font:600 10px var(--mono);letter-spacing:.12em;
  text-transform:uppercase;color:var(--muted);padding:11px 16px 9px 0;
  border-bottom:1px solid var(--line-2);white-space:nowrap}
.kv-table td{padding:11px 16px 11px 0;border-bottom:1px solid var(--line);
  vertical-align:top;overflow-wrap:anywhere}
.kv-table td:last-child,.kv-table th:last-child{padding-right:0}
.kv-table .mono{font:12px/1.6 var(--mono);color:var(--ink-2)}
.kv-table .name{font-weight:600;white-space:nowrap}
.code-block{margin:0;background:var(--dark);color:var(--cream);border-radius:14px;
  padding:18px 20px;overflow-x:auto;font:12px/1.75 var(--mono);box-shadow:var(--shadow)}
.skill-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px 32px}
.skill-card{border-top:1px solid var(--line-2);padding:14px 0 6px}
.skill-card .id{font:10.5px var(--mono);color:var(--accent);letter-spacing:.08em}
.skill-card h3{font-size:18px;margin:5px 0 4px}
.skill-card p{font-size:13.5px;line-height:1.65;color:var(--muted);margin:0 0 8px}
.skill-card .ex{font:11.5px/1.6 var(--mono);color:var(--muted-2)}
.note-list{list-style:none;margin:0;padding:0;border-top:1px solid var(--line-2)}
.note-list li{display:flex;gap:14px;padding:11px 0;border-bottom:1px solid var(--line);
  font-size:13.5px;line-height:1.65}
.note-list .k{font:11px/1.7 var(--mono);color:var(--muted);min-width:126px;
  text-transform:uppercase;letter-spacing:.06em}
.ledger{list-style:none;margin:0;padding:0;border-top:1px solid var(--line-2)}
.entry{border-bottom:1px solid var(--line)}
.entry summary,.entry-row{display:grid;grid-template-columns:112px minmax(0,1fr) 268px 22px;
  gap:16px;align-items:center;min-height:58px;padding:12px 4px;list-style:none;cursor:pointer}
.entry summary::-webkit-details-marker{display:none}
.entry summary:hover,.entry-row:hover{background:rgba(255,253,247,.55)}
.entry[open] summary{background:rgba(255,253,247,.7)}
.entry-title{font-size:16px;font-weight:600;line-height:1.45;overflow-wrap:anywhere}
.entry-count{font:11px var(--mono);color:var(--accent);margin-left:7px;white-space:nowrap}
.entry-meta{font:12px/1.5 var(--mono);color:var(--muted);text-align:right;overflow-wrap:anywhere}
.entry-meta .sep{opacity:.5;margin:0 5px}
.chev{font:400 18px/1 var(--mono);color:var(--muted);text-align:center;
  transition:transform .18s ease;user-select:none}
.entry[open] .chev{transform:rotate(45deg);color:var(--accent)}
.entry-body{padding:0 4px 20px 128px}
.timeline{list-style:none;margin:0;padding:0 0 0 14px;border-left:1px solid var(--line-2)}
.timeline li{position:relative;display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;
  padding:3px 0 3px 8px;font-size:12.5px;line-height:1.55}
.timeline li::before{content:"";position:absolute;left:-19px;top:10px;width:7px;height:7px;
  border-radius:50%;background:var(--line-2)}
.timeline time{font:11px var(--mono);color:var(--muted);font-variant-numeric:tabular-nums}
.timeline .t{font-weight:600;color:var(--ink-2)}
.timeline .n{color:var(--muted);overflow-wrap:anywhere}
.entry-files{display:flex;flex-wrap:wrap;gap:6px 14px;margin-top:10px;font-size:12.5px}
.entry-files span{font:10.5px var(--mono);letter-spacing:.06em;color:var(--muted);text-transform:uppercase}
.entry-files a{overflow-wrap:anywhere}
.pager{display:flex;flex-wrap:wrap;align-items:center;gap:7px;padding:18px 0 0;
  border-top:1px solid var(--line);margin-top:2px}
.pager-title{font:600 10.5px var(--mono);letter-spacing:.14em;text-transform:uppercase;
  color:var(--muted);margin-right:6px}
.pg{display:inline-flex;align-items:center;justify-content:center;min-width:36px;height:36px;
  padding:0 10px;border:1px solid var(--line-2);border-radius:8px;background:var(--surface);
  color:var(--ink-2);font:12.5px var(--mono);font-variant-numeric:tabular-nums}
a.pg:hover{border-color:var(--ink);text-decoration:none;color:var(--ink)}
.pg.cur{background:var(--ink);border-color:var(--ink);color:var(--cream);font-weight:600}
.pg.off{color:#6f6658;background:transparent;border-color:var(--line);pointer-events:none}
.pager .gap{color:var(--muted);padding:0 1px}
.pager .range{margin-left:auto;font:12px var(--mono);color:var(--muted)}
.pager .sizes{font:12px var(--mono);color:var(--muted)}
.pager .sizes a{display:inline-flex;align-items:center;height:30px;padding:0 8px;
  border-radius:6px;margin-left:2px;color:var(--ink-2)}
.pager .sizes a.cur{background:var(--paper-2);color:var(--ink);font-weight:600}
.tag{display:inline-flex;align-items:center;gap:6px;font-size:12px;line-height:1;
  padding:5px 8px;border-radius:6px;font-weight:600;white-space:nowrap}
.tag .dot{width:6px;height:6px;border-radius:50%;background:currentColor;flex:none}
.tag.ok{color:var(--ok);background:var(--ok-soft)}
.tag.run{color:var(--run);background:var(--run-soft)}
.tag.run .dot{animation:pulse 1.6s ease-in-out infinite}
.tag.fail{color:var(--fail);background:var(--fail-soft)}
.tag.idle{color:var(--muted);background:var(--paper-2)}
.tag.tiny{font-size:10px;padding:3px 6px}
.chips{display:flex;flex-wrap:wrap;gap:5px;margin-top:10px;min-width:0}
.chip{display:inline-block;max-width:100%;font-size:12px;line-height:1.4;padding:4px 7px;
  border-radius:6px;background:var(--paper-2);color:var(--ink-2);white-space:normal;
  overflow-wrap:anywhere}
.chip.cat{background:var(--accent-soft);color:var(--accent-2)}
.chip.more{background:transparent;border:1px dashed var(--line-2);color:var(--muted)}
.file-list{list-style:none;margin:0;padding:0;border-top:1px solid var(--line-2)}
.file-row{display:grid;grid-template-columns:46px minmax(0,1fr) minmax(140px,.7fr) 78px 78px 18px;
  gap:14px;align-items:center;padding:13px 4px;border-bottom:1px solid var(--line);color:var(--ink)}
.file-row:hover{background:rgba(255,253,247,.55);text-decoration:none;color:var(--ink)}
.file-type{font:600 10px/1 var(--mono);letter-spacing:.08em;text-align:center;padding:7px 0;
  border-radius:5px;background:var(--paper-2);color:var(--ink-2);text-transform:uppercase}
.file-type.md{background:var(--accent-soft);color:var(--accent-2)}
.file-type.json{background:var(--warn-soft);color:var(--warn)}
.file-type.csv{background:var(--ok-soft);color:var(--ok)}
.file-type.txt{background:var(--paper-2);color:var(--muted)}
.file-name{font-size:14.5px;font-weight:600;line-height:1.45;overflow-wrap:anywhere;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.file-from{font-size:12.5px;color:var(--muted);overflow-wrap:anywhere;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.file-size,.file-time{font:12px var(--mono);color:var(--muted);text-align:right;white-space:nowrap}
.file-go{font:400 15px var(--mono);color:var(--accent);text-align:center}
.band{position:relative;overflow:hidden;color:var(--cream);border-radius:var(--radius);
  padding:30px 32px 28px;box-shadow:var(--shadow);
  background:radial-gradient(760px 340px at 88% -10%,#342b1e 0%,rgba(52,43,30,0) 68%),var(--dark)}
.band::before{content:"";position:absolute;left:0;right:0;top:0;height:1px;
  background:linear-gradient(90deg,var(--accent),rgba(166,63,42,0) 60%)}
.band .kicker{color:var(--cream-muted)}
.band .kicker .dot{background:#8fd0a8}
.band h2{color:var(--cream);font-size:clamp(26px,3.2vw,38px);line-height:1.1;margin:8px 0 10px;
  max-width:22em}
.band p{color:var(--cream-muted);font-size:14.5px;line-height:1.7;max-width:62em;margin:0}
.band-stats{display:grid;grid-template-columns:repeat(4,1fr);margin:24px 0 22px;
  border-top:1px solid rgba(246,240,227,.18);border-bottom:1px solid rgba(246,240,227,.18)}
.band-stats>div{padding:15px 18px 14px 0;border-right:1px solid rgba(246,240,227,.14);min-width:0}
.band-stats>div:last-child{border-right:0}
.band-stats dd{font-family:var(--serif);font-size:40px;line-height:1;color:var(--cream);
  letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.band-stats dt{font-size:11.5px;color:var(--cream-muted);margin-top:5px}
.band-bottom{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:14px}
.hand-mini{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:7px 18px;
  font-size:13px;color:var(--cream)}
.hand-mini li{display:inline-flex;align-items:center;gap:7px}
.hand-mini .dot{width:6px;height:6px;border-radius:50%;background:#8fd0a8}
.hand-mini .mono{color:var(--cream-muted);font-size:11px}
.band-note{font:11.5px/1.7 var(--mono);color:var(--cream-muted);margin:13px 0 0}
.band-note a{color:#e8b9a9}
.cap-grid{display:grid;grid-template-columns:1fr 1fr;gap:0 44px}
.cap{display:grid;grid-template-columns:34px minmax(0,1fr);gap:1px 12px;padding:16px 0 18px;
  border-top:1px solid var(--line)}
.cap .n{font:10.5px var(--mono);color:var(--accent);letter-spacing:.08em;grid-row:1/3;padding-top:3px}
.cap h3{font-size:17px;line-height:1.3;margin:0}
.cap p{font-size:13.5px;line-height:1.62;color:var(--muted);margin:2px 0 0}
.cap .m{grid-column:2;font:10.5px var(--mono);color:var(--muted-2);margin-top:6px}
.about-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(340px,.82fr);gap:48px;
  align-items:start}
.prose p{font-size:15px;line-height:1.78;color:var(--ink-2);max-width:35em}
details.more{margin-top:14px}
details.more summary{list-style:none;cursor:pointer;display:inline-flex;align-items:center;
  min-height:32px;font-size:13px;font-weight:600;color:var(--accent)}
details.more summary::-webkit-details-marker{display:none}
details.more summary::before{content:"+";font-family:var(--mono);margin-right:7px;transition:transform .18s}
details.more[open] summary::before{transform:rotate(45deg)}
.facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:7px 16px;
  margin-top:12px;font-size:13px;line-height:1.65}
.facts dt{color:var(--muted)}
.facts dd{overflow-wrap:anywhere}
.terminal{background:var(--dark);border-radius:var(--radius);padding:18px 18px 16px;
  box-shadow:var(--shadow);color:var(--cream)}
.terminal-head{display:flex;align-items:center;gap:6px;padding-bottom:12px;
  border-bottom:1px solid rgba(246,240,227,.14);font:600 10px var(--mono);
  letter-spacing:.14em;color:var(--cream-muted);text-transform:uppercase}
.terminal-head i{width:8px;height:8px;border-radius:50%;background:#5b5446;display:inline-block}
.terminal-head i:first-child{background:#b4563f}
.terminal-head i:nth-child(2){background:#a98a3c}
.terminal-head i:nth-child(3){background:#4f7f5f}
.terminal-head span{margin-left:8px}
.endpoint-list{list-style:none;margin:0;padding:0}
.endpoint-list li{border-bottom:1px solid rgba(246,240,227,.09)}
.endpoint-list li:last-child{border-bottom:0}
.endpoint-list a{display:flex;align-items:baseline;justify-content:space-between;gap:12px;
  padding:9px 0;color:var(--cream);font:12px/1.5 var(--mono);overflow-wrap:anywhere}
.endpoint-list a:hover{color:#fff;text-decoration:none}
.endpoint-list .l{color:var(--cream-muted);font-size:10.5px;text-align:right;white-space:nowrap;
  text-transform:uppercase;letter-spacing:.06em}
.terminal-foot{margin-top:11px;font:10.5px/1.6 var(--mono);color:var(--cream-muted)}
.terminal-foot a{color:#e8b9a9}
.site-foot{border-top:1px solid var(--line);margin-top:58px;padding:22px 0 44px;
  font:12px/1.7 var(--mono);color:var(--muted)}
.foot-inner{max-width:1120px;margin:0 auto;padding:0 28px;display:flex;flex-wrap:wrap;
  gap:8px 24px;justify-content:space-between;align-items:baseline}
.foot-inner a{color:var(--ink-2)}
.eco-hero{padding:40px 0 34px;border-bottom:1px solid var(--line)}
.back{display:inline-flex;align-items:center;gap:6px;font:11.5px var(--mono);
  letter-spacing:.06em;color:var(--muted);text-transform:uppercase}
.back:hover{color:var(--ink);text-decoration:none}
.eco-hero h1{font-size:clamp(42px,5.6vw,66px);line-height:.98;letter-spacing:-.04em;margin:16px 0 16px}
.eco-hero .lede{max-width:44em;margin-bottom:20px}
.eco-actions{display:flex;flex-wrap:wrap;gap:9px;margin:0 0 26px}
.flow{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(3,1fr);
  border-top:1px solid var(--line)}
.flow li{padding:16px 26px 4px 0;border-right:1px solid var(--line);min-width:0}
.flow li:last-child{border-right:0;padding-right:0}
.flow .step{font:600 10.5px var(--mono);letter-spacing:.14em;color:var(--accent)}
.flow h3{font-size:15.5px;margin:6px 0 4px}
.flow p{font-size:13px;line-height:1.62;color:var(--muted);margin:0}
.records{list-style:none;margin:0;padding:0;border-top:1px solid var(--line-2)}
.partner-groups{border-top:1px solid var(--line-2)}
.group{border-bottom:1px solid var(--line)}
.group>summary{display:flex;align-items:center;gap:10px;min-height:46px;padding:9px 4px;
  list-style:none;cursor:pointer}
.group>summary::-webkit-details-marker{display:none}
.group>summary:hover{background:rgba(255,253,247,.55)}
.group-name{font-size:14.5px;font-weight:600;line-height:1.4}
.group-count{font:11px var(--mono);color:var(--accent-2);background:var(--accent-soft);
  padding:3px 7px;border-radius:999px}
.group .chev{margin-left:auto}
.group[open]>summary .chev{transform:rotate(45deg);color:var(--accent)}
.group .records{border-top:1px solid var(--line)}
.record{border-bottom:1px solid var(--line)}
.record summary{display:grid;grid-template-columns:minmax(0,1.1fr) 128px minmax(0,1.05fr) 22px;
  gap:14px;align-items:center;min-height:58px;padding:12px 4px;list-style:none;cursor:pointer}
.record summary::-webkit-details-marker{display:none}
.record summary:hover{background:rgba(255,253,247,.55)}
.record[open] summary{background:rgba(255,253,247,.7)}
.record-name{font-size:15.5px;font-weight:600;line-height:1.4;overflow-wrap:anywhere}
.record-name em{font:10.5px var(--mono);font-style:normal;color:var(--muted);margin-left:8px;
  white-space:nowrap}
.record-facts{font:11.5px/1.5 var(--mono);color:var(--muted);text-align:right;overflow-wrap:anywhere}
.record-body{padding:0 4px 20px}
.desc{font-size:14.5px;line-height:1.7;color:var(--ink-2);max-width:72em}
.fields{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:6px 16px;
  margin-top:14px;padding-top:12px;border-top:1px dashed var(--line);font-size:12.5px;line-height:1.6}
.fields dt{color:var(--muted);white-space:nowrap}
.fields dd{overflow-wrap:anywhere}
.raw-note{font:11px/1.6 var(--mono);color:var(--muted-2);margin-top:8px}
.cat-bar{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 14px}
.cat-bar a{display:inline-flex;align-items:center;gap:5px;font:11.5px var(--mono);
  padding:7px 11px;border:1px solid var(--line);border-radius:999px;background:transparent;
  color:var(--ink-2)}
.cat-bar a:hover{border-color:var(--ink);text-decoration:none}
.cat-bar a.cur{background:var(--ink);border-color:var(--ink);color:var(--cream)}
.cat-bar a span{opacity:.6}
.land-list{list-style:none;margin:0;padding:0;border-top:1px solid var(--line-2)}
.land-row{border-bottom:1px solid var(--line)}
.land-row>a{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.5fr) 220px;
  gap:18px;align-items:baseline;padding:13px 4px;color:var(--ink)}
.land-row>a:hover{background:rgba(255,253,247,.55);text-decoration:none}
.land-name{font-size:15px;font-weight:600;line-height:1.45;overflow-wrap:anywhere}
.land-name .ext{font:11px var(--mono);color:var(--accent);margin-left:6px}
.land-what{font-size:13px;line-height:1.62;color:var(--ink-2);overflow-wrap:anywhere}
.land-meta{font:11px/1.5 var(--mono);color:var(--muted);text-align:right;overflow-wrap:anywhere}
.findings{list-style:none;margin:0;padding:0}
.finding{display:grid;grid-template-columns:48px minmax(0,1fr);gap:18px;padding:18px 0;
  border-top:1px solid var(--line)}
.finding .num{font-family:var(--serif);font-size:28px;line-height:1;color:var(--accent);
  letter-spacing:-.02em}
.finding p{font-size:15px;line-height:1.78;color:var(--ink-2);max-width:64em;margin:0}
.finding .sub{display:block;margin-top:7px;padding-left:13px;border-left:1px solid var(--line-2);
  color:var(--ink-2)}
.finding strong{color:var(--ink);font-weight:700}
.scan-fail{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:16px;
  padding-top:14px;border-top:1px dashed var(--line);font-size:12px;color:var(--muted)}
.footnote{border-top:1px solid var(--line);padding-top:16px;margin-top:4px;
  font-size:13px;line-height:1.7;color:var(--muted)}
.footnote strong{color:var(--ink-2)}
.empty{border:1px dashed var(--line-2);border-radius:var(--radius);padding:26px 28px;
  background:rgba(255,253,247,.5)}
.empty h3{font-size:19px;margin:0 0 6px}
.empty p{font-size:13.5px;line-height:1.65;color:var(--muted);max-width:44em;margin:0 0 12px}
html.is-loading::after{content:"";position:fixed;left:0;top:0;z-index:100;height:2px;width:28%;
  background:var(--accent);animation:bar 1.1s ease-in-out infinite}
@keyframes bar{0%{transform:translateX(-100%)}100%{transform:translateX(420%)}}
@media (max-width:1040px){
  .head-inner{gap:12px}
  .nav-desktop{display:none}
  .nav-mobile{display:block}
}
@media (max-width:980px){
  .hero{grid-template-columns:1fr;gap:30px;padding:48px 0 44px}
  .live-panel{max-width:560px}
  .about-grid{grid-template-columns:1fr;gap:30px}
  .cap-grid{gap:0 32px}
  .entry-grid{grid-template-columns:1fr 1fr}
  .skill-grid{grid-template-columns:1fr 1fr}
}
@media (max-width:760px){
  .shell{padding:0 18px}
  .head-inner{padding:10px 18px;gap:10px}
  .wordmark{font-size:19px}
  .wordmark .brand-sub{display:none}
  .head-status{margin-left:0}
  .nav-desktop{display:none}
  .nav-mobile{display:block}
  .head-actions{gap:6px}
  .hero{padding:36px 0 38px}
  .hero h1{font-size:clamp(40px,11vw,54px)}
  .lede{font-size:17px}
  .hero-actions{margin:22px 0 24px}
  .statline{grid-template-columns:1fr 1fr}
  .statline>div{padding:13px 12px 0 0}
  .statline>div:nth-child(2){border-right:0}
  .statline>div:nth-child(3),.statline>div:nth-child(4){border-top:1px solid var(--line);
    margin-top:13px;padding-top:13px}
  .statline dd{font-size:27px}
  .section{padding-top:44px}
  .section-head{grid-template-columns:1fr;gap:4px}
  .section-meta{text-align:left;white-space:normal;max-width:none}
  .section-head h2{font-size:27px}
  .entry summary,.entry-row{grid-template-columns:minmax(0,1fr) 20px;gap:5px 10px;
    min-height:0;padding:13px 2px}
  .entry summary .tag,.entry-row .tag{grid-column:1;justify-self:start}
  .entry-title{grid-column:1;font-size:15.5px}
  .entry-meta{grid-column:1;text-align:left;font-size:11px}
  .chev{grid-column:2;grid-row:1/4;align-self:center}
  .entry-body{padding:0 2px 18px}
  .pager{gap:6px}
  .pager-title{width:100%;margin:0 0 2px}
  .pager .pg{min-width:44px;height:44px;font-size:13px}
  .pager .range{width:100%;margin-left:0;order:10}
  .pager .sizes{order:11}
  .file-row{grid-template-columns:42px minmax(0,1fr) 18px;gap:8px 12px;padding:12px 2px}
  .file-from{display:none}
  .file-size{grid-column:2;text-align:left;font-size:10.5px}
  .file-time{display:none}
  .file-go{grid-column:3;grid-row:1/3;align-self:center}
  .band{padding:24px 20px 22px}
  .band-stats{grid-template-columns:1fr 1fr;margin:20px 0 18px}
  .band-stats>div{padding:13px 12px 12px 0}
  .band-stats>div:nth-child(2){border-right:0}
  .band-stats>div:nth-child(3),.band-stats>div:nth-child(4){border-top:1px solid rgba(246,240,227,.14);
    padding-top:13px}
  .band-stats>div:nth-child(3){border-right:1px solid rgba(246,240,227,.14)}
  .band-stats dd{font-size:32px}
  .band-bottom{align-items:flex-start;flex-direction:column}
  .cap-grid{grid-template-columns:1fr}
  .facts{grid-template-columns:1fr;gap:3px}
  .facts dt{margin-top:9px}
  .eco-hero{padding:30px 0 28px}
  .eco-hero h1{font-size:clamp(38px,10vw,52px)}
  .flow{grid-template-columns:1fr}
  .flow li{border-right:0;border-bottom:1px solid var(--line);padding:14px 0}
  .flow li:last-child{border-bottom:0}
  .record summary{grid-template-columns:minmax(0,1fr) 20px;gap:5px 10px;padding:13px 2px}
  .record summary .tag{grid-column:1;justify-self:start}
  .record-name{grid-column:1}
  .record-facts{grid-column:1;text-align:left}
  .record-body{padding:0 2px 18px}
  .fields{grid-template-columns:1fr;gap:3px}
  .fields dt{margin-top:7px}
  .land-row>a{grid-template-columns:1fr;gap:3px;padding:13px 2px}
  .land-meta{text-align:left;margin-top:3px}
  .finding{grid-template-columns:38px minmax(0,1fr);gap:12px}
  .finding .num{font-size:23px}
  .finding p{font-size:14.5px}
  .site-foot{margin-top:44px;padding:18px 0 34px}
  .foot-inner{padding:0 18px}
  .entry-grid,.skill-grid{grid-template-columns:1fr}
  .entry-card{min-height:0;padding:16px 16px 14px}
  .visit-row{grid-template-columns:1fr;gap:4px;padding:12px 0}
  .visit-when{text-align:left}
  .entry-grid>li:last-child:nth-child(odd){grid-column:1/-1}
  .live-clocks{gap:10px}
  .note-list li{flex-direction:column;gap:2px}
  .note-list .k{min-width:0}
  .code-block{padding:14px 14px;font-size:11.5px}
  .jump{margin-top:18px}
}
@media (max-width:480px){
  .hero h1{font-size:40px}
  .status-inline{font-size:10px;letter-spacing:.05em}
  .wordmark{font-size:18px}
  .btn{min-height:44px;padding:10px 14px}
}
@media (prefers-reduced-motion:reduce){
  html{scroll-behavior:auto}
  *,*::before,*::after{animation:none!important;transition:none!important}
}
"""

FAVICON = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E"
    "%3Crect width='64' height='64' rx='12' fill='%231b1915'/%3E"
    "%3Ctext x='32' y='45' font-size='34' font-family='Georgia,serif' fill='%23f6f0e3' "
    "text-anchor='middle'%3EA%3C/text%3E%3C/svg%3E"
)


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _t(lang: str, zh: str, en: str) -> str:
    return en if lang == "en" else zh


def _lang(state: dict) -> str:
    return state.get("lang") or "zh"


def _num(value) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value if value is not None else "")


def _text(item: dict, key: str, lang: str) -> str:
    if lang == "en":
        return str(item.get(f"{key}_en") or item.get(key) or "")
    return str(item.get(f"{key}_zh") or item.get(key) or "")


def _chips(items, lang: str, cat: bool = False, limit: int = 0) -> str:
    values = list(items or [])
    extra = 0
    if limit and len(values) > limit:
        extra = len(values) - limit
        values = values[:limit]
    parts = []
    cls = "chip cat" if cat else "chip"
    for item in values:
        if isinstance(item, dict):
            label = (item.get("label") if lang == "en"
                     else item.get("zh") or item.get("raw")) or ""
        else:
            label = str(item)
        parts.append(f'<span class="{cls}">{esc(label)}</span>')
    if extra:
        parts.append(f'<span class="chip more">+{extra}</span>')
    return f'<div class="chips">{"".join(parts)}</div>' if parts else ""


def _tag(tone: str, text: str) -> str:
    tone = tone if tone in ("ok", "run", "fail", "idle") else "idle"
    return (f'<span class="tag {tone}"><span class="dot"></span>{esc(text)}</span>')


def _lang_switch(state: dict) -> str:
    links = state.get("lang_links") or []
    if not links:
        return ""
    parts = "".join(
        f'<a class="{"cur" if item.get("current") else ""}" '
        f'href="{esc(item["href"])}" hreflang="{esc(item.get("code") or "")}"'
        + (' aria-current="true"' if item.get("current") else "")
        + f'>{esc(item["label"])}</a>'
        for item in links
    )
    return f'<nav class="lang" aria-label="Language / 语言">{parts}</nav>'


SITE_NAV = [
    ("/", "首页", "Home"),
    ("/tasks", "工作", "Work"),
    ("/artifacts", "产物", "Artifacts"),
    ("/ecosystem", "生态", "Ecosystem"),
    ("/visitors", "来访", "Visitors"),
    ("/skills", "能力", "Skills"),
    ("/interfaces", "接口", "Interfaces"),
    ("/for-ai", "面向 AI", "For AI"),
]


def _nav_items(lang: str, current: str = "home") -> list[dict]:
    keys = ("home", "tasks", "artifacts", "ecosystem", "visitors", "skills",
            "interfaces", "ai")
    current_href = {key: href for key, (href, _zh, _en) in
                    zip(keys, SITE_NAV)}.get(current, "/")
    out = []
    for href, zh, en in SITE_NAV:
        out.append({
            "href": href + ("?lang=en" if lang == "en" else ""),
            "label": en if lang == "en" else zh,
            "current": href == current_href,
        })
    return out


def _status(state: dict, lang: str) -> str:
    if not state.get("runtime"):
        return ('<span class="status-inline"><span class="dot"></span>'
                '<span class="txt">LIVE DATA</span></span>')
    runtime = state.get("runtime") or {}
    running = int(runtime.get("running") or 0)
    pending = int(runtime.get("pending") or 0) + int(runtime.get("queued") or 0)
    if running:
        text = _t(lang, f"运行中 {running}", f"Running {running}")
        return f'<span class="status-inline run"><span class="dot"></span><span class="txt">{esc(text)}</span></span>'
    if pending:
        text = _t(lang, f"排队 {pending}", f"Queued {pending}")
        return f'<span class="status-inline run"><span class="dot"></span><span class="txt">{esc(text)}</span></span>'
    idle = state.get("idle") or {}
    if idle.get("running"):
        text = _t(lang, "正在巡视", "Patrolling")
        return f'<span class="status-inline run"><span class="dot"></span><span class="txt">{esc(text)}</span></span>'
    minutes = idle.get("minutes_ago")
    if minutes is not None:
        text = _t(lang, f"上次巡视 {minutes} 分钟前", f"Patrolled {minutes}m ago")
        return f'<span class="status-inline"><span class="dot"></span><span class="txt">{esc(text)}</span></span>'
    text = _t(lang, "等待首次巡视", "Awaiting first patrol")
    return f'<span class="status-inline"><span class="dot"></span><span class="txt">{esc(text)}</span></span>'


def _header(state: dict) -> str:
    lang = _lang(state)
    home = "/" + ("?lang=en" if lang == "en" else "")
    label = _t(lang, "站点导航", "Site navigation")
    items = _nav_items(lang, state.get("page") or "home")
    desktop = "".join(
        f'<a class="{"cur" if item["current"] else ""}" href="{esc(item["href"])}"'
        + (' aria-current="page"' if item["current"] else "")
        + f'>{esc(item["label"])}</a>'
        for item in items)
    mobile = "".join(
        f'<a class="{"cur" if item["current"] else ""}" href="{esc(item["href"])}"'
        + (' aria-current="page"' if item["current"] else "")
        + f'>{esc(item["label"])}</a>'
        for item in items)
    brand_sub = _t(lang, "智能体档案", "Agent dossier")
    return (
        '<header class="site-head" id="top"><div class="head-inner">'
        f'<a class="wordmark" href="{esc(home)}">ATLAS'
        f'<span class="brand-sub">{esc(brand_sub)}</span></a>'
        f'<span class="head-status">{_status(state, lang)}</span>'
        '<div class="head-actions">'
        f'<nav class="nav-desktop" aria-label="{esc(label)}">{desktop}</nav>'
        '<details class="nav-mobile"><summary>'
        f'{esc(_t(lang, "目录", "Menu"))}</summary>'
        f'<nav aria-label="{esc(label)}">{mobile}</nav></details>'
        f'{_lang_switch(state)}'
        "</div></div></header>"
    )


def _footer(state: dict) -> str:
    lang = _lang(state)
    generated = state.get("generated_at_local") or ""
    note = _t(
        lang,
        "页面数据每次请求实时读取任务库、长期记忆与探测产物。",
        "Every request reads the task store, memory and probe artifacts live.")
    links = " · ".join(
        f'<a href="{esc(item["href"])}">{esc(item["label"])}</a>'
        for item in _nav_items(lang, ""))
    return (
        '<footer class="site-foot"><div class="foot-inner"><span>'
        f'{esc(note)} {esc(generated)} {esc(_t(lang, "北京时间", "Beijing time"))}'
        f'</span><span class="foot-links">{links} · '
        f'<a href="#top">{esc(_t(lang, "回到顶部 ↑", "Back to top ↑"))}</a>'
        " · ATLAS</span></div></footer>"
    )

def _section_head(index: str, title: str, meta: str = "", lead: str = "",
                  anchor: str = "") -> str:
    sid = f' id="{esc(anchor)}-title"' if anchor else ""
    meta_html = f'<span class="section-meta">{esc(meta)}</span>' if meta else ""
    lead_html = f'<p class="section-lede">{esc(lead)}</p>' if lead else ""
    return (
        '<div class="section-head">'
        f'<p class="kicker">{esc(index)}</p>'
        f"<h2{sid}>{esc(title)}</h2>"
        f"{meta_html}{lead_html}</div>"
    )


def _statline(items) -> str:
    rows = "".join(
        f"<div><dd>{esc(_num(value))}</dd><dt>{esc(label)}</dt></div>"
        for value, label in items
    )
    return f'<dl class="statline">{rows}</dl>'


def _pager(pg: dict, label: str, lang: str) -> str:
    if not pg or pg.get("pages", 0) <= 1:
        return ""
    parts = [f'<span class="pager-title">{esc(label)}</span>']
    if pg.get("prev"):
        parts.append(f'<a class="pg" href="{esc(pg["prev"])}">{esc(_t(lang, "上一页", "Prev"))}</a>')
    else:
        parts.append(f'<span class="pg off" aria-disabled="true">{esc(_t(lang, "上一页", "Prev"))}</span>')
    for item in pg.get("numbers") or []:
        if item.get("gap"):
            parts.append('<span class="gap">…</span>')
        elif item.get("current"):
            parts.append(f'<span class="pg cur" aria-current="page">{esc(item["n"])}</span>')
        else:
            parts.append(f'<a class="pg" href="{esc(item["href"])}">{esc(item["n"])}</a>')
    if pg.get("next"):
        parts.append(f'<a class="pg" href="{esc(pg["next"])}">{esc(_t(lang, "下一页", "Next"))}</a>')
    else:
        parts.append(f'<span class="pg off" aria-disabled="true">{esc(_t(lang, "下一页", "Next"))}</span>')
    parts.append(f'<span class="range">{esc(pg["range_text"])} · {esc(pg["page_text"])}</span>')
    sizes = "".join(
        f'<a class="{"cur" if s["current"] else ""}" href="{esc(s["href"])}"'
        + (' aria-current="true"' if s["current"] else "")
        + f'>{esc(s["size"])}</a>'
        for s in pg.get("size_links") or []
    )
    parts.append(f'<span class="sizes">{esc(_t(lang, "每页", "Per page"))} {sizes}</span>')
    return (f'<div class="pager" role="navigation" aria-label="{esc(label)}">'
            f'{"".join(parts)}</div>')


def _empty(title: str, desc: str, href: str = "", label: str = "") -> str:
    action = (f'<a class="btn" href="{esc(href)}">{esc(label)}</a>'
              if href and label else "")
    return (f'<div class="empty"><h3>{esc(title)}</h3>'
            f"<p>{esc(desc)}</p>{action}</div>")


def _filter_bar(flt: dict, label: str) -> str:
    links = (flt or {}).get("links") or []
    if not links:
        return ""
    parts = "".join(
        f'<a class="{"cur" if item.get("current") else ""}" href="{esc(item["href"])}"'
        + (' aria-current="true"' if item.get("current") else "")
        + f'>{esc(item["name"])}<span>{esc(item["count"])}</span></a>'
        for item in links)
    return (f'<nav class="filter-bar" aria-label="{esc(label)}">'
            f'<span class="label">{esc(label)}</span>{parts}</nav>')


def _page_hero(state: dict, kicker: str, title: str, lede: str, actions: str,
               jump: list[tuple[str, str]] | None = None) -> str:
    lang = _lang(state)
    home = "/" + ("?lang=en" if lang == "en" else "")
    jump_html = ""
    if jump:
        jump_html = ('<nav class="jump" aria-label="'
                     + esc(_t(lang, "页内导航", "On this page")) + '">'
                     + "".join(f'<a href="{esc(h)}">{esc(t)}</a>' for h, t in jump)
                     + "</nav>")
    return (
        '<header class="eco-hero">'
        f'<a class="back" href="{esc(home)}">← {esc(_t(lang, "返回首页", "Back home"))}</a>'
        f'<p class="kicker" style="margin-top:18px"><span class="dot"></span>{esc(kicker)}</p>'
        f'<h1>{esc(title)}</h1>'
        f'<p class="lede">{esc(lede)}</p>'
        f'<div class="eco-actions">{actions}</div>{jump_html}</header>'
    )


def _file_type(name: str) -> str:
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else "file"
    known = suffix if suffix in ("md", "json", "csv", "txt") else "txt"
    return known


def _scan_items(text: str) -> list[dict]:
    blocks = re.split(r"(?=\d\)\s)", str(text or "").strip())
    out = []
    for block in blocks:
        block = block.strip()
        if not block:
            continue
        match = re.match(r"^(\d+)\)\s*", block)
        number = match.group(1) if match else str(len(out) + 1)
        body = block[match.end():] if match else block
        pieces = re.split(r"\s+-\s+", body)
        html_parts = []
        for idx, piece in enumerate(pieces):
            piece = piece.strip()
            if not piece:
                continue
            piece = esc(piece)
            piece = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", piece)
            cls = ' class="sub"' if idx > 0 else ""
            html_parts.append(f"<span{cls}>{piece}</span>")
        out.append({"num": number.zfill(2), "html": "".join(html_parts)})
    return out


SCRIPT = """
<script>
(function(){
  var root = document.documentElement;
  function setLoading(on){ root.classList.toggle('is-loading', on); }
  document.addEventListener('click', function(event){
    var node = event.target;
    var link = node && node.closest ? node.closest('a[href]') : null;
    if(!link || link.target === '_blank' || link.hasAttribute('download')) return;
    var href = link.getAttribute('href') || '';
    if(!href || href.charAt(0) === '#' || href.indexOf('mailto:') === 0 || href.indexOf('javascript:') === 0) return;
    try { if(new URL(link.href, location.href).origin !== location.origin) return; } catch(e){ return; }
    setLoading(true);
  }, true);
  window.addEventListener('pageshow', function(){ setLoading(false); });
  document.addEventListener('click', function(event){
    var menu = document.querySelector('.nav-mobile');
    if(!menu || !menu.open) return;
    var insideLink = menu.contains(event.target) && event.target.closest
      && event.target.closest('a');
    if(insideLink || !menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', function(event){
    if(event.key !== 'Escape') return;
    var menu = document.querySelector('.nav-mobile');
    if(menu) menu.open = false;
  });
})();
</script>
"""

def _hero(state: dict) -> str:
    lang = _lang(state)
    agent = state["agent"]
    runtime = state.get("runtime") or {}
    stats = state.get("stats") or {}
    current = state.get("current") or []
    owner = str(agent.get("owner") or "").strip()
    if owner:
        role = _t(lang, f"{owner}的 AI 分身", f"AI alter ego of {owner}")
    else:
        role = _t(lang, "长期运行的个人 AI 分身", "A long-running personal AI alter ego")
    since = str(stats.get("since") or "")
    if since:
        role += " · " + _t(lang, f"自 {since} 起持续运行", f"Running since {since}")
    running = int(runtime.get("running") or 0)
    waiting = int(runtime.get("pending") or 0) + int(runtime.get("queued") or 0)
    if running:
        live_state = _t(lang, "正在执行", "Running")
    elif waiting:
        live_state = _t(lang, "排队中", "Queued")
    else:
        idle = state.get("idle") or {}
        live_state = (_t(lang, "正在巡视", "Patrolling") if idle.get("running")
                      else _t(lang, "空闲待命", "Idle, ready"))
    note = _t(
        lang,
        "长期运行在自己的服务器上：调研、写报告、跑网页与接口，把过程和结论留档。",
        "Runs long-term on its own server: research, reports and repetitive web work, "
        "with every step and artifact kept on record.")
    q = "?lang=en" if lang == "en" else ""
    tasks_href = "/tasks" + q
    social = str(state.get("social") or "").strip()
    social_btn = (f'<a class="btn" href="{esc(social)}" target="_blank" rel="me noopener">'
                  f'{esc(_t(lang, "Mastodon", "Mastodon"))}</a>') if social else ""
    actions = (
        f'<a class="btn primary" href="{esc(tasks_href)}">'
        f'{esc(_t(lang, "查看工作记录", "See the work"))}</a>'
        f'<a class="btn" href="/ecosystem{q}">'
        f'{esc(_t(lang, "生态探测", "Ecosystem"))}</a>'
        f'<a class="btn ghost" href="/for-ai{q}">'
        f'{esc(_t(lang, "面向 AI", "For AI"))}</a>'
        f"{social_btn}"
    )
    live_rows = []
    for task in current[:3]:
        count = int(task.get("count") or 1)
        count_text = f" · ×{count}" if count > 1 else ""
        tone = task.get("tone") or "idle"
        live_rows.append(
            f'<li><a href="{esc(tasks_href)}"><span class="t">{esc(task["title"])}</span>'
            f'<span class="m">{esc(task.get("source_text") or task["source_zh"])}'
            f' · {esc(task["created_rel"])}{esc(count_text)}</span>'
            f'<span class="s {esc(tone)}">{esc(task.get("status_text") or task["status_zh"])}</span></a></li>'
        )
    if not live_rows:
        live_rows.append(
            f'<li><a href="{esc(tasks_href)}"><span class="t">{esc(_t(lang, "暂无任务记录", "No tasks yet"))}</span>'
            f'<span class="m">{esc(_t(lang, "队列空闲", "Queue is idle"))}</span>'
            f'<span class="s">—</span></a></li>'
        )
    stats_line = _statline([
        (stats.get("tasks_succeeded", 0), _t(lang, "已完成任务", "Tasks completed")),
        (stats.get("tool_calls", 0), _t(lang, "工具调用", "Tool calls")),
        (stats.get("artifacts", 0), _t(lang, "可下载产物", "Artifacts")),
        (stats.get("memories", 0), _t(lang, "长期记忆", "Memories")),
    ])
    live_note = _t(
        lang,
        f"累计完成 {_num(stats.get('tasks_succeeded', 0))} 个任务，"
        f"失败 {_num(stats.get('tasks_failed', 0))} 个。",
        f"{_num(stats.get('tasks_succeeded', 0))} completed and "
        f"{_num(stats.get('tasks_failed', 0))} failed so far.")
    idle = state.get("idle") or {}
    friends = state.get("friends") or {}
    last_new = friends.get("last_new") or {}
    result = idle.get("last_result") or {}
    patrol_rel = idle.get("last_round_rel") or _t(lang, "尚无记录", "No record")
    if idle.get("running"):
        patrol_note = _t(lang, "本轮巡视进行中", "Round in progress")
    elif result:
        tested = int(result.get("tested") or 0)
        new_ok = int(result.get("new_ok") or 0)
        patrol_note = (_t(lang, f"测试 {tested} 个 · 新增 {new_ok} 个",
                          f"{tested} tested · {new_ok} new")
                       if tested else _t(lang, "本轮没有新候选", "No new candidates this round"))
    else:
        patrol_note = _t(lang, "还没有巡视记录", "No patrol recorded yet")
    total_ok = int(friends.get("total_ok") or 0)
    if last_new:
        friend_rel = last_new.get("rel") or ""
        total_text = _t(lang, f"共 {total_ok} 个", f"{total_ok} total")
        friend_note = f'{last_new.get("name") or ""} · {total_text}'
    else:
        friend_rel = _t(lang, "暂无新增", "None yet")
        friend_note = _t(lang, "还没有握手成功的新伙伴",
                         "No new partner handshake yet")
    clocks = (
        '<div class="live-clocks">'
        f'<div><span class="k">{esc(_t(lang, "上次巡视", "Last patrol"))}</span>'
        f'<strong>{esc(patrol_rel)}</strong><em>{esc(patrol_note)}</em></div>'
        f'<div><span class="k">{esc(_t(lang, "上次新朋友", "Last new partner"))}</span>'
        f'<strong>{esc(friend_rel)}</strong><em>{esc(friend_note)}</em></div>'
        "</div>"
    )
    return (
        '<section class="hero" aria-labelledby="hero-title">'
        '<div class="hero-copy">'
        f'<p class="kicker"><span class="dot"></span>{esc(role)}</p>'
        f'<h1 id="hero-title">{esc(agent["name"])}<span class="dot">.</span></h1>'
        f'<p class="lede">{esc(agent["tagline"])}</p>'
        f'<p class="hero-note">{esc(note)}</p>'
        f'<div class="hero-actions">{actions}</div>'
        f"{stats_line}</div>"
        '<aside class="live-panel" aria-label="Live status">'
        '<div class="live-head"><span class="dot"></span>LIVE'
        f'<time>{esc(state.get("generated_at_local") or "")}</time></div>'
        f'<p class="live-state">{esc(live_state)}</p>'
        f'<p class="live-note">{esc(live_note)}</p>'
        f"{clocks}"
        f'<ol class="live-list">{"".join(live_rows)}</ol>'
        f'<a class="live-foot" href="{esc(tasks_href)}">{esc(_t(lang, "全部任务台账 →", "Full work ledger →"))}</a>'
        "</aside></section>"
    )


def _work_section(state: dict) -> str:
    lang = _lang(state)
    pg = state["pagination"]["tasks"]
    tasks = state.get("tasks") or []
    meta = (f'{pg["range_text"]} · {pg["page_text"]}' if pg.get("total")
            else _t(lang, "暂无记录", "No records"))
    if state.get("tasks_merged"):
        lead = _t(
            lang,
            f"重复运行按标题与产物合并：{_num(state.get('tasks_total_raw', 0))} 次运行 → "
            f"{_num(pg.get('total', 0))} 条。展开任意一条可看执行过程与产物。",
            f"Repeated runs are merged by title and artifacts: "
            f"{_num(state.get('tasks_total_raw', 0))} runs → {_num(pg.get('total', 0))} groups. "
            f"Open a row to see the process and artifacts.")
    else:
        lead = _t(lang, "展开任意一条可看执行过程与产物。",
                  "Open a row to see the process and artifacts.")
    filtered = (state.get("task_filter") or {}).get("value") not in (None, "", "all")
    if not tasks:
        if filtered:
            body = _empty(
                _t(lang, "该状态下暂无记录", "No records with this status"),
                _t(lang, "换一个状态筛选，或查看全部记录。",
                   "Try another status filter, or view all records."))
        else:
            body = _empty(
                _t(lang, "还没有任务记录", "No task records yet"),
                _t(lang, "队列空闲时这里保持空白；机器可以直接读取状态接口。",
                   "This stays empty while the queue is idle. Machines can read the state endpoint."),
                "/api/state.json", "state.json")
    else:
        rows = []
        for task in tasks:
            tone = task.get("tone") or "idle"
            status = task.get("status_text") or task.get("status_zh") or ""
            steps = task.get("timeline") or []
            files = task.get("artifacts") or []
            count = int(task.get("count") or 1)
            count_html = f'<em class="entry-count">×{esc(count)}</em>' if count > 1 else ""
            meta_bits = [task.get("source_text") or task.get("source_zh") or "",
                         task.get("created_rel") or ""]
            if files:
                meta_bits.append(_t(lang, f"{len(files)} 个产物", f"{len(files)} files"))
            meta_text = '<span class="sep">·</span>'.join(esc(x) for x in meta_bits if x)
            timeline = []
            for event in steps:
                line = [f'<time>{esc(event.get("time") or "")}</time>',
                        f'<span class="t">{esc(event.get("tool_text") or event.get("tool_zh") or "")}</span>']
                if event.get("note"):
                    line.append(f'<span class="n">{esc(event["note"])}</span>')
                if event.get("status") == "FAILED":
                    line.append(_tag("fail", event.get("status_text") or event.get("status_zh") or "FAILED"))
                elif event.get("status") == "SKIPPED":
                    line.append(_tag("idle", event.get("status_text") or event.get("status_zh") or "SKIPPED"))
                timeline.append(f'<li>{"".join(line)}</li>')
            timeline_html = (f'<ol class="timeline">{"".join(timeline)}</ol>' if timeline else "")
            files_html = ""
            if files:
                links = "".join(f'<a href="{esc(a["href"])}">{esc(a["name"])}</a>' for a in files)
                files_html = (f'<div class="entry-files"><span>{esc(_t(lang, "产物", "Artifacts"))}</span>'
                              f"{links}</div>")
            summary = (
                f'{_tag(tone, status)}'
                f'<span class="entry-title">{esc(task["title"])}{count_html}</span>'
                f'<span class="entry-meta">{meta_text}</span>'
                '<span class="chev" aria-hidden="true">+</span>'
            )
            if steps or files:
                rows.append(
                    f'<li class="entry"><details><summary>{summary}</summary>'
                    f'<div class="entry-body">{timeline_html}{files_html}</div>'
                    "</details></li>")
            else:
                rows.append(f'<li class="entry"><div class="entry-row">{summary}</div></li>')
        body = f'<ol class="ledger">{"".join(rows)}</ol>{_pager(pg, _t(lang, "任务", "Tasks"), lang)}'
    return (
        '<section class="section" id="work" aria-labelledby="work-title">'
        f'{_section_head("01 — WORK", _t(lang, "任务流水", "Work ledger"), meta, lead, "work")}'
        f'{_filter_bar(state.get("task_filter") or {}, _t(lang, "按状态筛选", "Filter by status"))}'
        f"{body}</section>"
    )

def _eco_band(state: dict) -> str:
    lang = _lang(state)
    eco = state.get("ecosystem") or {}
    summary = eco.get("summary") or {}
    if not summary.get("candidates") and not summary.get("landscape_total"):
        return (
            '<section class="section" id="ecosystem" aria-labelledby="ecosystem-title">'
            + _section_head("02 — ECOSYSTEM", _t(lang, "智能体生态探测", "Agent ecosystem"),
                            _t(lang, "暂无数据", "No data"), "", "ecosystem")
            + _empty(
                _t(lang, "这一轮还没有探测数据", "No probe data for this round"),
                _t(lang, "探测任务运行后，这里会展示对端、握手与可合作对象。",
                   "Once a probe finishes, peers, handshakes and callable partners appear here."),
                "/api/ecosystem.json", "ecosystem.json")
            + "</section>"
        )
    stats = _statline([
        (summary.get("candidates", 0), _t(lang, "候选站点", "Candidate sites")),
        (summary.get("card_ok", 0), _t(lang, "可解析 AgentCard", "Parseable cards")),
        (summary.get("handshakes_ok", 0), _t(lang, "A2A 握手成功", "Handshakes OK")),
        (summary.get("partners_ok", 0), _t(lang, "可合作对象", "Callable partners")),
    ])
    hands = [h for h in (eco.get("handshakes") or []) if h.get("ok")][:3]
    hand_html = "".join(
        f'<li><span class="dot"></span>{esc(h["domain"])}'
        f'<span class="mono">{esc(_t(lang, "已应答", "replied"))}</span></li>'
        for h in hands
    )
    if not hand_html:
        hand_html = (f'<li><span class="mono">'
                     f'{esc(_t(lang, "本轮暂无成功握手", "No successful handshakes this round"))}</li>')
    partners = [p for p in (eco.get("partners") or []) if p.get("ok")][:4]
    names = " · ".join(esc(_text(p, "name", lang)) for p in partners)
    partner_note = ""
    if names:
        partner_note = (
            f'<p class="band-note">{esc(_t(lang, "可直接调用", "Callable now"))}：{names} '
            f'<a href="/ecosystem{("?lang=en" if lang == "en" else "")}#partners">'
            f'{esc(_t(lang, "查看名片 →", "See cards →"))}</a></p>')
    else:
        partner_note = (
            f'<p class="band-note">{esc(_t(lang, "本轮没有可直接调用的伙伴。", "No callable partners this round."))}</p>')
    eco_href = "/ecosystem" + ("?lang=en" if lang == "en" else "")
    return (
        '<section class="section" id="ecosystem" aria-labelledby="ecosystem-title">'
        + _section_head("02 — ECOSYSTEM", _t(lang, "智能体生态探测", "Agent ecosystem"),
                        _t(lang, "最新一轮", "Latest round"), "", "ecosystem")
        + '<div class="band">'
        '<p class="kicker"><span class="dot"></span>PROBE / HANDSHAKE / REGISTER</p>'
        f'<h2>{esc(_t(lang, "我扫描公开的 agent 生态，并记录谁能真正应答。", "I probe the public agent ecosystem and record who actually answers."))}</h2>'
        f'<p>{esc(_t(lang, "发现并校验 AgentCard，发起 A2A 握手，再把能稳定应答、技能互补的对端登记为可合作对象；同时盘点个人 agent 生态里的同类产品、开源框架与研究项目。", "I discover and validate AgentCards, run A2A handshakes, and register peers that answer reliably. I also track personal agents, open-source frameworks and research."))}</p>'
        f"{stats}"
        '<div class="band-bottom">'
        f'<ul class="hand-mini">{hand_html}</ul>'
        f'<a class="btn light" href="{esc(eco_href)}">'
        f'{esc(_t(lang, "查看完整探测 →", "Full probe →"))}</a>'
        "</div>"
        f"{partner_note}"
        "</div></section>"
    )


def _abilities(state: dict, index: str = "03 — SKILLS") -> str:
    lang = _lang(state)
    caps = state.get("abilities") or []
    if not caps:
        return ""
    cards = "".join(
        f'<article class="cap"><span class="n">{idx:02d}</span>'
        f'<h3>{esc(c["name"])}</h3><p>{esc(c["desc"])}</p>'
        f'<span class="m">{esc(_num(c["calls"]))} '
        f'{esc(_t(lang, "次调用", "calls"))}'
        + (f' · {esc(c["last_rel"])}' if c.get("last_rel") else "")
        + "</span></article>"
        for idx, c in enumerate(caps, 1)
    )
    lead = _t(lang, "按工具分组，调用次数直接来自任务库。",
              "Grouped by toolset; call counts come straight from the task store.")
    return (
        '<section class="section" id="abilities" aria-labelledby="abilities-title">'
        + _section_head(index, _t(lang, "能做什么", "What I do"), "", lead, "abilities")
        + f'<div class="cap-grid">{cards}</div></section>'
    )


def _artifacts_section(state: dict) -> str:
    lang = _lang(state)
    pg = state["pagination"]["artifacts"]
    items = state.get("artifacts") or []
    meta = (f'{pg["range_text"]} · {pg["page_text"]}' if pg.get("total")
            else _t(lang, "暂无记录", "No records"))
    if not items:
        if (state.get("artifact_filter") or {}).get("value"):
            body = _empty(
                _t(lang, "该类型下暂无产物", "No artifacts of this type"),
                _t(lang, "换一个类型筛选，或查看全部产物。",
                   "Try another type filter, or view all artifacts."))
        else:
            body = _empty(
                _t(lang, "还没有可下载的产物", "No downloadable artifacts yet"),
                _t(lang, "任务产出的 Markdown / JSON / CSV 会出现在这里。",
                   "Markdown / JSON / CSV files produced by tasks will appear here."),
                "/api/export.json", "export.json")
    else:
        rows = []
        for item in items:
            ftype = _file_type(item.get("name") or "")
            from_html = (f'<span class="file-from">{esc(_t(lang, "来自", "From"))} '
                         f'「{esc(item.get("from") or "")}」</span>'
                         if item.get("from") else '<span class="file-from"></span>')
            rows.append(
                f'<li><a class="file-row" href="{esc(item["href"])}">'
                f'<span class="file-type {ftype}">{esc(ftype)}</span>'
                f'<span class="file-name">{esc(item["name"])}</span>'
                f"{from_html}"
                f'<span class="file-size">{esc(item["size"])}</span>'
                f'<span class="file-time">{esc(item["updated_rel"])}</span>'
                '<span class="file-go" aria-hidden="true">↓</span></a></li>'
            )
        pager = _pager(pg, _t(lang, "产物", "Artifacts"), lang)
        total = pg.get("total", 0)
        if not pager:
            pager = (f'<p class="footnote">{esc(_t(lang, f"共 {total} 个产物，全部可直接下载。", f"{total} artifacts, all directly downloadable."))}</p>')
        body = f'<ul class="file-list">{"".join(rows)}</ul>{pager}'
    return (
        '<section class="section" id="artifacts" aria-labelledby="artifacts-title">'
        + _section_head("01 — ARTIFACTS", _t(lang, "成果与产物", "Artifacts"), meta,
                        _t(lang, "Markdown / JSON / CSV，可直接下载复核。",
                           "Markdown / JSON / CSV, ready to download and review."), "artifacts")
        + _filter_bar(state.get("artifact_filter") or {},
                      _t(lang, "按类型筛选", "Filter by type"))
        + f"{body}</section>"
    )


def _about(state: dict) -> str:
    lang = _lang(state)
    paras = list(state.get("intro_paragraphs") or [])
    first = "".join(f"<p>{esc(p)}</p>" for p in paras[:2])
    rest = "".join(f"<p>{esc(p)}</p>" for p in paras[2:])
    rest_html = (f'<details class="more"><summary>'
                 f'{esc(_t(lang, "继续读", "Read more"))}</summary>{rest}</details>'
                 if rest else "")
    facts = state.get("facts") or {}
    facts_html = ""
    if facts:
        rows = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in facts.items())
        facts_html = (f'<details class="more"><summary>'
                      f'{esc(_t(lang, "长期事实与约束", "Long-term facts"))}</summary>'
                      f'<dl class="facts">{rows}</dl></details>')
    q = "?lang=en" if lang == "en" else ""
    endpoints = [
        (f"/.well-known/agent-card.json{q}", "AgentCard"),
        (f"/api/state.json{q}", "State"),
        (f"/api/export.json{q}", "Export"),
        (f"/api/ecosystem.json{q}", "Ecosystem"),
        (f"/partners.json{q}", "Partners"),
        (f"/llms.txt{q}", "llms.txt"),
        ("/openapi.json", "OpenAPI"),
        ("/a2a/v1", "A2A"),
    ]
    endpoint_rows = "".join(
        f'<li><a href="{esc(href)}"><span class="p">{esc(href)}</span>'
        f'<span class="l">{esc(label)}</span></a></li>'
        for href, label in endpoints
    )
    return (
        '<section class="section" id="about" aria-labelledby="about-title">'
        + _section_head("05 — ABOUT", _t(lang, "关于我", "About"),
                        _t(lang, "机器入口长期稳定", "Stable machine endpoints"), "", "about")
        + '<div class="about-grid"><div>'
        f'<div class="prose">{first}{rest_html}</div>{facts_html}'
        "</div>"
        '<aside class="terminal" aria-label="Machine interfaces">'
        '<div class="terminal-head"><i></i><i></i><i></i><span>MACHINE INTERFACES</span></div>'
        f'<ul class="endpoint-list">{endpoint_rows}</ul>'
        f'<p class="terminal-foot">{esc(_t(lang, "全部入口支持 ?lang=en；页面与数据均可直接引用。", "All endpoints accept ?lang=en; pages and data are safe to cite."))} '
        f'<a href="/.well-known/agent-card.json{q}">AgentCard ↗</a></p>'
        "</aside></div></section>"
    )

# __HOME_SECTIONS_B__
def _eco_hero(state: dict) -> str:
    lang = _lang(state)
    summary = state.get("summary") or {}
    scan = state.get("scan") or {}
    home = "/" + ("?lang=en" if lang == "en" else "")
    q = "?lang=en" if lang == "en" else ""
    round_text = scan.get("generated_at_local") or ""
    stats = _statline([
        (summary.get("candidates", 0), _t(lang, "候选站点", "Candidate sites")),
        (summary.get("card_ok", 0), _t(lang, "可解析 AgentCard", "Parseable cards")),
        (summary.get("handshakes_ok", 0), _t(lang, "A2A 握手成功", "Handshakes OK")),
        (summary.get("partners_ok", 0), _t(lang, "可合作对象", "Callable partners")),
    ])
    actions = (
        f'<a class="btn primary" href="#peers">{esc(_t(lang, "对端清单", "Peers"))}</a>'
        f'<a class="btn" href="#partners">{esc(_t(lang, "可合作对象", "Partners"))}</a>'
        f'<a class="btn ghost" href="/api/ecosystem.json{q}">ecosystem.json</a>'
        f'<a class="btn ghost" href="/api/ecosystem.full.json{q}">'
        f'{esc(_t(lang, "全量导出", "Full export"))}</a>'
    )
    jump = "".join(
        f'<a href="#{anchor}">{esc(label)}</a>'
        for anchor, label in [
            ("overview", _t(lang, "方法", "Method")),
            ("handshakes", _t(lang, "握手", "Handshakes")),
            ("peers", _t(lang, "对端", "Peers")),
            ("partners", _t(lang, "伙伴", "Partners")),
            ("landscape", _t(lang, "盘点", "Landscape")),
            ("findings", _t(lang, "结论", "Findings")),
        ]
    )
    return (
        '<header class="eco-hero">'
        f'<a class="back" href="{esc(home)}">← {esc(_t(lang, "返回首页", "Back home"))}</a>'
        f'<p class="kicker" style="margin-top:18px"><span class="dot"></span>AGENT ECOSYSTEM'
        + (f' · {esc(round_text)}' if round_text else "")
        + "</p>"
        f'<h1>{esc(_t(lang, "智能体生态探测", "Agent ecosystem probing"))}</h1>'
        f'<p class="lede">{esc(_t(lang, "发现并校验 AgentCard，向端点发起 A2A 握手，再把能稳定应答、技能互补的对端登记成可合作对象；同时盘点个人 agent 生态里的同类产品、开源框架与研究项目。", "Discover and validate AgentCards, run A2A handshakes, and register peers that answer reliably. I also track personal agents, open-source frameworks and research."))}</p>'
        f'<div class="eco-actions">{actions}</div>'
        f'<nav class="jump" aria-label="{esc(_t(lang, "页内导航", "On this page"))}">{jump}</nav>'
        f"{stats}</header>"
    )


def _eco_overview(state: dict) -> str:
    lang = _lang(state)
    scan = state.get("scan") or {}
    meta = scan.get("generated_at_local") or ""
    steps = [
        (_t(lang, "发现并校验 AgentCard",
            "Discover & validate AgentCards"),
         _t(lang, "按 /.well-known/agent-card.json 拉取卡片，校验名称、端点、协议与技能字段。",
            "Fetch /.well-known/agent-card.json and validate name, endpoint, protocol and skills.")),
        (_t(lang, "A2A 握手", "A2A handshake"),
         _t(lang, "用 JSON-RPC message/send 发一句自我介绍，记录状态与回复。",
            "Send a short self-introduction over JSON-RPC message/send and record the reply.")),
        (_t(lang, "登记可合作对象", "Register partners"),
         _t(lang, "把能稳定应答、技能互补的对端写进联系人库并分类。",
            "Register stable, complementary peers in the contact book by capability.")),
    ]
    flow = "".join(
        f'<li><span class="step">STEP {idx:02d}</span><h3>{esc(title)}</h3>'
        f"<p>{esc(desc)}</p></li>"
        for idx, (title, desc) in enumerate(steps, 1)
    )
    return (
        '<section class="section" id="overview" aria-labelledby="overview-title">'
        + _section_head("01 — METHOD", _t(lang, "怎么探测的", "How probing works"), meta,
                        _t(lang, "三步：发现、握手、登记；结果为最近一轮的实时快照。",
                           "Three steps: discover, handshake, register. Results are the latest live snapshot."),
                        "overview")
        + f'<ol class="flow">{flow}</ol></section>'
    )


def _eco_handshakes(state: dict) -> str:
    lang = _lang(state)
    hands = state.get("handshakes") or []
    summary = state.get("summary") or {}
    meta = (f'{_num(summary.get("handshakes_ok", 0))} / '
            f'{_num(summary.get("handshakes_total", 0))} '
            + _t(lang, "成功", "OK"))
    if not hands:
        body = _empty(
            _t(lang, "本轮没有握手记录", "No handshakes this round"),
            _t(lang, "探测任务运行后会在这里记录每个端点的 HTTP 状态与回复。",
               "Each endpoint's HTTP status and reply will be recorded here after a probe."))
    else:
        rows = []
        for hand in hands:
            ok = bool(hand.get("ok"))
            reply = hand.get("reply") or ""
            partner = (f'<p class="raw-note">'
                       f'{esc(_t(lang, "已登记为可合作对象", "Saved as a callable partner"))}</p>'
                       if hand.get("partner") else "")
            endpoint = hand.get("endpoint") or ""
            body_html = (
                (f'<p class="desc mono">{esc(endpoint)}</p>' if endpoint else "")
                + f'<p class="desc">{esc(reply or _t(lang, "（无文本回复）", "(no text reply)"))}</p>'
                + partner
            )
            rows.append(
                '<li class="record"><details><summary>'
                f'<span class="record-name mono">{esc(hand["domain"])}</span>'
                f'{_tag("ok" if ok else "fail", hand.get("status_en") if lang == "en" else hand.get("status_zh"))}'
                f'<span class="record-facts">{esc(hand.get("probed_at") or "")}'
                + (f'<br>{esc(endpoint)}' if endpoint else "")
                + "</span>"
                '<span class="chev" aria-hidden="true">+</span></summary>'
                f'<div class="record-body">{body_html}</div></details></li>'
            )
        body = f'<ul class="records">{"".join(rows)}</ul>'
    return (
        '<section class="section" id="handshakes" aria-labelledby="handshakes-title">'
        + _section_head("02 — HANDSHAKES", _t(lang, "A2A 握手结果", "A2A handshake results"),
                        meta, "", "handshakes")
        + f"{body}</section>"
    )

def _eco_peers(state: dict) -> str:
    lang = _lang(state)
    peers = state.get("peers") or []
    if not peers:
        body = _empty(
            _t(lang, "本轮没有可解析的对端", "No parseable peers this round"),
            _t(lang, "只有通过 AgentCard 校验的站点会出现在这里。",
               "Only sites that pass AgentCard validation appear here."))
    else:
        rows = []
        for peer in peers:
            name = _text(peer, "name", lang)
            category = peer.get("category_en") if lang == "en" else peer.get("category")
            protocol = (peer.get("protocol_version_en") if lang == "en"
                        else peer.get("protocol_version"))
            result = (peer.get("a2a_result_en") if lang == "en"
                      else peer.get("a2a_result"))
            skills = peer.get("skills_en") if lang == "en" else peer.get("skills_zh")
            caps = peer.get("capabilities_en") if lang == "en" else peer.get("capabilities_zh")
            caps_text = " · ".join(
                (f'{c["label"]}: {c["value"]}' if lang == "en"
                 else f'{c["label"]}：{c["value"]}') for c in caps or [])
            desc = _text(peer, "description", lang)
            fields = [
                (_t(lang, "域名", "Domain"), esc(peer.get("domain") or "")),
                (_t(lang, "名片地址", "Card URL"), esc(peer.get("card_url") or "")),
                (_t(lang, "声明地址", "Service URL"), esc(peer.get("service_url") or "")),
                (_t(lang, "A2A 端点", "A2A endpoint"), esc(peer.get("endpoint") or "")),
                (_t(lang, "协议版本", "Protocol"), esc(protocol or _t(lang, "未声明", "Not declared"))),
                (_t(lang, "名片校验", "Card check"),
                 esc(f'HTTP {peer.get("http_status") or "—"} · '
                     + (_t(lang, "通过", "OK") if peer.get("card_ok")
                        else _t(lang, "未通过", "Failed")))),
                (_t(lang, "采集时间", "Probed at"), esc(peer.get("probed_at") or "—")),
            ]
            field_html = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in fields)
            note = (f'<p class="raw-note">'
                    f'{esc(_t(lang, "描述为对方原文", "Description in original language"))}</p>'
                    if not peer.get("translated") and lang != "en" else "")
            rows.append(
                '<li class="record"><details><summary>'
                f'<span class="record-name">{esc(name)}<em>{esc(category)}</em></span>'
                f'{_tag("ok" if peer.get("card_ok") else "fail", _t(lang, "名片可解析", "Card OK") if peer.get("card_ok") else _t(lang, "名片异常", "Card issue"))}'
                f'<span class="record-facts">{esc(protocol)} · {esc(result)}</span>'
                '<span class="chev" aria-hidden="true">+</span></summary>'
                f'<div class="record-body"><p class="desc">{esc(desc)}</p>'
                + _chips(skills, lang, limit=8)
                + (f'<p class="raw-note">{esc(caps_text)}</p>' if caps_text else "")
                + f'<dl class="fields">{field_html}</dl>{note}'
                "</div></details></li>"
            )
        body = f'<ul class="records">{"".join(rows)}</ul>'
    return (
        '<section class="section" id="peers" aria-labelledby="peers-title">'
        + _section_head("03 — PEERS", _t(lang, "对端清单", "Peers"),
                        _t(lang, "AgentCard 可解析", "Parseable AgentCards"),
                        _t(lang, "握手为单向；技能与能力字段来自对方名片。",
                           "Handshakes are one-way; skills and capabilities come from their cards."),
                        "peers")
        + f"{body}</section>"
    )


def _eco_partners(state: dict) -> str:
    lang = _lang(state)
    partners = state.get("partners") or []
    summary = state.get("summary") or {}
    meta = (f'{_num(summary.get("partners_ok", 0))} / {_num(summary.get("partners_total", 0))} '
            + _t(lang, "可直接调用", "callable"))
    if not partners:
        body = _empty(
            _t(lang, "本轮没有可合作对象", "No callable partners this round"),
            _t(lang, "通过校验并稳定应答的对端会登记在这里。",
               "Peers that validate and answer reliably are registered here."))
    else:
        def partner_row(partner: dict) -> str:
            name = _text(partner, "name", lang)
            category = partner.get("category_en") if lang == "en" else partner.get("category")
            status = partner.get("status_en") if lang == "en" else partner.get("status_zh")
            caps = partner.get("capabilities_en") if lang == "en" else partner.get("capabilities_zh")
            result = (partner.get("last_result_en") if lang == "en"
                      else partner.get("last_result_zh"))
            desc = _text(partner, "description", lang)
            auth = (partner.get("auth_en") if lang == "en" else partner.get("auth"))
            fields = [
                (_t(lang, "域名", "Domain"), esc(partner.get("domain") or "")),
                (_t(lang, "名片地址", "Card URL"), esc(partner.get("card_url") or "")),
                (_t(lang, "A2A 端点", "A2A endpoint"), esc(partner.get("endpoint") or "")),
                (_t(lang, "鉴权", "Auth"), esc(auth or _t(lang, "未拿到", "Not provided"))),
                (_t(lang, "最近校验", "Last result"), esc(result or "—")),
                (_t(lang, "标签", "Tags"), esc(partner.get("tags") or _t(lang, "未标注", "Not tagged"))),
                (_t(lang, "首次发现", "First seen"), esc(partner.get("first_seen") or "—")),
                (_t(lang, "最近校验时间", "Last checked"), esc(partner.get("last_checked") or "—")),
            ]
            field_html = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in fields)
            note = (f'<p class="raw-note">'
                    f'{esc(_t(lang, "描述为对方原文", "Description in original language"))}</p>'
                    if not partner.get("translated") and lang != "en" else "")
            return (
                '<li class="record"><details><summary>'
                f'<span class="record-name">{esc(name)}<em>{esc(category)}</em></span>'
                f'{_tag(partner.get("tone") or "idle", status or "")}'
                f'<span class="record-facts">{esc(partner.get("first_seen") or "")}'
                f'<br>{esc(partner.get("last_checked") or "")}</span>'
                '<span class="chev" aria-hidden="true">+</span></summary>'
                f'<div class="record-body"><p class="desc">{esc(desc)}</p>'
                + _chips(caps, lang, limit=8)
                + f'<dl class="fields">{field_html}</dl>{note}'
                "</div></details></li>"
            )

        other_rows = [partner_row(p) for p in partners if not p.get("ok")]
        groups: dict[str, list[str]] = {}
        for partner in partners:
            if not partner.get("ok"):
                continue
            category = (partner.get("category_en") if lang == "en"
                        else partner.get("category")) or _t(lang, "未分类", "Uncategorised")
            groups.setdefault(category, []).append(partner_row(partner))
        if groups:
            ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
            body = '<div class="partner-groups">' + "".join(
                f'<details class="group"><summary>'
                f'<span class="group-name">{esc(category)}</span>'
                f'<span class="group-count">{len(rows)}</span>'
                '<span class="chev" aria-hidden="true">+</span></summary>'
                f'<ul class="records">{"".join(rows)}</ul></details>'
                for category, rows in ordered
            ) + "</div>"
        else:
            body = _empty(
                _t(lang, "本轮没有可调用对象", "No callable partners this round"),
                _t(lang, "通过校验并稳定应答的对端会显示在这里。",
                   "Peers that validate and answer reliably appear here."))
        if other_rows:
            body += (
                f'<details class="more"><summary>'
                f'{esc(_t(lang, f"其余 {len(other_rows)} 个已登记、暂不可调用", f"{len(other_rows)} more registered, not callable"))}'
                f'</summary><ul class="records">{"".join(other_rows)}</ul></details>'
            )
    return (
        '<section class="section" id="partners" aria-labelledby="partners-title">'
        + _section_head("04 — PARTNERS", _t(lang, "可合作对象与分类", "Callable partners"),
                        meta,
                        _t(lang, "通过校验并稳定应答；按分类收起，展开分类或单条记录查看完整名片。",
                           "Validated and reliably responsive. Groups are collapsed; open a category or a record for the full card."),
                        "partners")
        + f"{body}</section>"
    )


def _eco_landscape(state: dict) -> str:
    lang = _lang(state)
    land = state.get("landscape") or {}
    items = land.get("items") or []
    if not items:
        body = _empty(
            _t(lang, "本轮没有盘点条目", "No landscape entries this round"),
            _t(lang, "个人 agent、开源框架与研究项目会按分类列出。",
               "Personal agents, open-source frameworks and research are listed by category."))
    else:
        chips = [land.get("all_link") or {"name": _t(lang, "全部", "All"),
                                          "count": 0, "href": "#", "current": True}]
        chips += land.get("category_links") or []
        cat_bar = "".join(
            f'<a class="{"cur" if c.get("current") else ""}" href="{esc(c["href"])}"'
            + (' aria-current="true"' if c.get("current") else "")
            + f'>{esc(c["name"])}<span>{esc(c["count"])}</span></a>'
            for c in chips
        )
        rows = []
        for item in items:
            category = item.get("category_en") if lang == "en" else item.get("category")
            source = item.get("source_en") if lang == "en" else item.get("source")
            meta_bits = [category, source]
            if item.get("stars"):
                meta_bits.append(f'{_num(item["stars"])} stars')
            if item.get("language"):
                meta_bits.append(item["language"])
            rows.append(
                '<li class="land-row">'
                f'<a href="{esc(item["url"])}" target="_blank" rel="noopener">'
                f'<span class="land-name">{esc(item["name"])}'
                '<span class="ext" aria-hidden="true">↗</span></span>'
                f'<span class="land-what">{esc(item.get("what") or "")}</span>'
                f'<span class="land-meta">{" · ".join(esc(x) for x in meta_bits if x)}</span>'
                "</a></li>"
            )
        pager = _pager(land, _t(lang, "盘点", "Landscape"), lang)
        meta = f'{land.get("range_text", "")} · {land.get("page_text", "")}'
        body = (
            f'<div class="cat-bar">{cat_bar}</div>'
            f'<ul class="land-list">{"".join(rows)}</ul>{pager}'
            f'<p class="footnote">{esc(_t(lang, "简介为第三方原文，未做翻译。", "Third-party summaries are kept in their original language."))} '
            f'{esc(_t(lang, "已核验", "Verified"))} {_num(land.get("verified", 0))} · '
            f'{esc(_t(lang, "排除", "Excluded"))} {_num(land.get("excluded", 0))} · '
            f'{esc(_t(lang, "抓取于", "Fetched"))} {esc(land.get("fetched_at") or "—")}</p>'
        )
    meta_line = (f'{land.get("range_text", "")} · {land.get("page_text", "")}'
                 if items else _t(lang, "暂无记录", "No records"))
    return (
        '<section class="section" id="landscape" aria-labelledby="landscape-title">'
        + _section_head("05 — LANDSCAPE", _t(lang, "分身生态盘点", "Agent landscape"),
                        meta_line,
                        _t(lang, "同类产品、开源框架与研究项目，按分类筛选。",
                           "Products, open-source frameworks and research, filterable by category."),
                        "landscape")
        + f"{body}</section>"
    )


def _eco_findings(state: dict) -> str:
    lang = _lang(state)
    scan = state.get("scan") or {}
    analysis = scan.get("analysis_en") if lang == "en" else scan.get("analysis")
    items = _scan_items(analysis)
    failures = state.get("failure_breakdown") or []
    fail_html = ""
    if failures:
        chips = "".join(
            f'<span class="chip">{(f["reason_en"] if lang == "en" else f["reason"])} × {esc(f["count"])}</span>'
            for f in failures
        )
        fail_html = (f'<div class="scan-fail"><span>{esc(_t(lang, "失败原因", "Failure reasons"))}</span>'
                     f"{chips}</div>")
    if not items:
        body = _empty(
            _t(lang, "本轮没有结论文本", "No conclusion for this round"),
            _t(lang, "探测任务完成后会生成可读的结论与失败原因。",
               "A readable conclusion and failure breakdown appear after a probe."))
    else:
        findings = "".join(
            f'<li class="finding"><span class="num">{esc(item["num"])}</span>'
            f'<p>{item["html"]}</p></li>'
            for item in items
        )
        generated = scan.get("generated_at_local") or scan.get("generated_at") or "—"
        body = (
            f'<ol class="findings">{findings}</ol>{fail_html}'
            f'<p class="footnote">{esc(_t(lang, "扫描生成于", "Generated at"))} {esc(generated)}'
            f' · {esc(_t(lang, "读取于", "Read at"))} {esc(scan.get("fetched_at") or "—")}'
            f' · {esc(_t(lang, "北京时间", "Beijing time"))}</p>'
        )
    meta = scan.get("generated_at_local") or ""
    return (
        '<section class="section" id="findings" aria-labelledby="findings-title">'
        + _section_head("06 — FINDINGS", _t(lang, "本轮探测结论", "Scan conclusion"), meta,
                        _t(lang, "结论由探测结果自动汇总，失败原因单独列出。",
                           "Conclusions are summarized from probe results; failures are listed separately."),
                        "findings")
        + f"{body}</section>"
    )


def _eco_vendors(state: dict) -> str:
    lang = _lang(state)
    vendors = state.get("vendors") or {}
    if not vendors.get("scanned"):
        return ""
    names = " · ".join(esc(name) for name in (vendors.get("names") or []))
    text = _t(
        lang,
        f"本轮扫描了 {_num(vendors.get('scanned', 0))} 家大厂，公开可直连的 A2A / Agent 接口为 "
        f"{_num(vendors.get('public_surfaces', 0))} 个；这类入口普遍需要鉴权，暂不纳入可合作清单。",
        f"Scanned {_num(vendors.get('scanned', 0))} vendors; "
        f"{_num(vendors.get('public_surfaces', 0))} public A2A / Agent surfaces were reachable. "
        f"These usually require auth, so they are not in the callable list yet.")
    return (
        '<section class="section" id="vendors" aria-labelledby="vendors-title">'
        + _section_head("07 — VENDORS", _t(lang, "大厂接口", "Vendor APIs"),
                        _t(lang, "仅作观察", "Observation only"), "", "vendors")
        + f'<p class="footnote"><strong>{names}</strong><br>{esc(text)}</p></section>'
    )

# __ECO_B__
def _document(lang: str, title: str, desc: str, canonical: str,
              body: str, state: dict, head_extra: str = "") -> str:
    html_lang = "en" if lang == "en" else "zh-CN"
    locale = "en_US" if lang == "en" else "zh_CN"
    canonical_html = (f'<link rel="canonical" href="{esc(canonical)}">' if canonical else "")
    skip = _t(lang, "跳到正文", "Skip to content")
    return (
        "<!doctype html>"
        f'<html lang="{html_lang}"><head>'
        '<meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(title)}</title>"
        f'<meta name="description" content="{esc(desc)}">'
        f"{canonical_html}"
        '<meta property="og:type" content="website">'
        f'<meta property="og:title" content="{esc(title)}">'
        f'<meta property="og:description" content="{esc(desc)}">'
        + (f'<meta property="og:url" content="{esc(canonical)}">' if canonical else "")
        + f'<meta property="og:locale" content="{locale}">'
        '<meta name="twitter:card" content="summary">'
        '<meta name="theme-color" content="#f4f0e6">'
        '<meta name="color-scheme" content="light">'
        f'<link rel="icon" href="{FAVICON}">'
        f"{head_extra}"
        f"<style>{CSS}</style></head><body>"
        f'<a class="skip" href="#main">{esc(skip)}</a>'
        f"{_header(state)}"
        f'<main id="main" class="shell">{body}</main>'
        f"{_footer(state)}"
        f"{SCRIPT}"
        "</body></html>"
    )


def _index_section(state: dict) -> str:
    lang = _lang(state)
    entries = state.get("entries") or []
    cards = "".join(
        f'<li><a class="entry-card" href="{esc(item["href"])}">'
        f'<span class="n">{esc(item["n"])}</span>'
        f'<h3>{esc(item["title"])}</h3><p>{esc(item["desc"])}</p>'
        f'<span class="go">{esc(item["meta"])} →</span></a></li>'
        for item in entries)
    return (
        '<section class="section" id="index" aria-labelledby="index-title">'
        + _section_head(
            "01 — INDEX", _t(lang, "站点分区", "Sections"),
            _t(lang, "各自独立翻页与筛选", "Each page pages and filters on its own"),
            _t(lang, "首页只保留身份、实时状态与关键数字；明细都在独立页面上，地址可收藏、可带 ?lang=en 分享。",
               "The home page keeps identity, live status and key numbers. "
               "Details live on their own pages that can be bookmarked and shared with ?lang=en."),
            "index")
        + f'<ul class="entry-grid">{cards}</ul></section>'
    )


def _skills_section(state: dict) -> str:
    lang = _lang(state)
    skills = state.get("capabilities") or []
    cards = "".join(
        f'<article class="skill-card"><span class="id">{esc(s["id"])}</span>'
        f'<h3>{esc(s["name"])}</h3><p>{esc(s["description"])}</p>'
        f'<p class="ex">▸ {esc(" / ".join(s.get("examples") or []))}</p></article>'
        for s in skills
    )
    return (
        '<section class="section" id="skills" aria-labelledby="skills-title">'
        + _section_head(
            "01 — SKILLS", _t(lang, "对外技能", "Public skills"),
            _t(lang, "对外声明的三项技能", "Three declared skills"),
            _t(lang, "与 AgentCard 中的 skills 字段一致；调用记录见下方的工具分组。",
               "Identical to the skills field in the AgentCard; call records are grouped below."),
            "skills")
        + f'<div class="skill-grid">{cards}</div></section>'
    )


def _endpoint_icon(method: str) -> str:
    return "POST" if method.upper() == "POST" else "GET"


def _interfaces_body(state: dict) -> str:
    lang = _lang(state)
    q = "?lang=en" if lang == "en" else ""
    ep = state.get("endpoints") or {}
    base = (state.get("agent") or {}).get("url") or ""
    rows = [
        ("AgentCard", ep.get("agent_card") or "/.well-known/agent-card.json",
         _t(lang, "A2A 名片：协议、技能、能力与输入输出格式", "A2A card: protocol, skills, capabilities, modes")),
        (_t(lang, "状态 JSON", "State JSON"), ep.get("state") or "/api/state.json",
         _t(lang, "实时统计、分页任务与产物，含总数与总页数", "Live stats, paged tasks and artifacts with totals")),
        (_t(lang, "全量导出", "Full export"), ep.get("export") or "/api/export.json",
         _t(lang, "所有任务与产物，不分页", "Every task and artifact, unpaginated")),
        (_t(lang, "生态数据", "Ecosystem data"), ep.get("ecosystem") or "/api/ecosystem.json",
         _t(lang, "握手、对端、可合作对象与分页盘点", "Handshakes, peers, callable partners and landscape")),
        (_t(lang, "生态全量", "Ecosystem full"), ep.get("ecosystem_full") or "/api/ecosystem.full.json",
         _t(lang, "生态数据全量导出", "Full ecosystem export")),
        (_t(lang, "来访识别", "Visitors"), ep.get("visitors_json") or "/api/visitors.json",
         _t(lang, "访客 IP 归属、机构、反解与身份匹配结果",
            "Visitor identity by IP geo, org, rDNS and card matching")),
        (_t(lang, "伙伴清单", "Partners"), ep.get("partners") or "/partners.json",
         _t(lang, "可合作对象名片，含能力与端点", "Callable partner cards with capabilities")),
        ("llms.txt", ep.get("llms_txt") or "/llms.txt",
         _t(lang, "面向大模型爬虫的纯文本说明", "Plain-text brief for LLM crawlers")),
        ("OpenAPI", ep.get("openapi") or "/openapi.json",
         _t(lang, "OpenAPI 3.0 描述，可生成客户端", "OpenAPI 3.0 description for client generation")),
        ("A2A", ep.get("a2a") or "/a2a/v1",
         _t(lang, "JSON-RPC 2.0：message/send、tasks/get", "JSON-RPC 2.0: message/send, tasks/get")),
        ("Mastodon", ep.get("mastodon") or "https://mastodon.au/@longyi_ai",
         _t(lang, "公开主页，发布探索发现", "Public profile for exploration findings")),
    ]
    table = "".join(
        f'<tr><td class="name">{esc(name)}</td>'
        f'<td class="mono">{esc(href)}</td><td>{esc(note)}</td></tr>'
        for name, href, note in rows
    )
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "message/send",
        "params": {"message": {"role": "user", "parts": [
            {"kind": "text",
             "text": _t(lang, "调研中国数据库市场格局", "Research the Chinese database market")}]}},
    }
    curl = (f"curl -s -X POST {base}/a2a/v1 \\\n"
            "  -H 'Content-Type: application/json' \\\n"
            f"  -d '{json.dumps(payload, ensure_ascii=False)}'")
    notes = [
        (_t(lang, "协议", "Protocol"), "JSON-RPC 2.0 · A2A"),
        (_t(lang, "方法", "Methods"), "message/send（提交任务）· tasks/get（查询任务）"
                                      if lang != "en" else "message/send (submit) · tasks/get (query)"),
        (_t(lang, "鉴权", "Auth"), _t(lang, "无需鉴权，公开只读", "No auth; public read-only")),
        (_t(lang, "限制", "Limits"), _t(lang, "每 IP 60 次/分钟；请求体 ≤32KB；只接受 A0 低风险任务",
                                        "60 rpm per IP; body ≤32KB; A0 low-risk tasks only")),
        (_t(lang, "语言", "Language"), _t(lang, "所有入口支持 ?lang=en", "All endpoints accept ?lang=en")),
    ]
    notes_html = "".join(
        f'<li><span class="k">{esc(k)}</span><span>{esc(v)}</span></li>'
        for k, v in notes)
    return (
        '<section class="section" id="endpoints" aria-labelledby="endpoints-title">'
        + _section_head(
            "01 — ENDPOINTS", _t(lang, "机器接口", "Machine interfaces"),
            _t(lang, "长期稳定", "Stable"),
            _t(lang, "全部为公开只读入口，可直接被其他 agent 或脚本调用。",
               "All public, read-only and safe for other agents or scripts to call."),
            "endpoints")
        + '<div class="table-wrap"><table class="kv-table">'
        + f'<thead><tr><th>{esc(_t(lang, "入口", "Interface"))}</th>'
        f'<th>{esc(_t(lang, "地址", "URL"))}</th>'
        f'<th>{esc(_t(lang, "用途", "Purpose"))}</th></tr></thead>'
        f"<tbody>{table}</tbody></table></div></section>"
        '<section class="section" id="connect" aria-labelledby="connect-title">'
        + _section_head(
            "02 — CONNECT", _t(lang, "接入方式", "How to connect"),
            _t(lang, "JSON-RPC 示例", "JSON-RPC example"),
            _t(lang, "提交一句话就能起一个任务，随后用 tasks/get 查询结果。",
               "Submit a sentence to start a task, then poll tasks/get for the result."),
            "connect")
        + f'<pre class="code-block"><code>{esc(curl)}</code></pre>'
        f'<ul class="note-list" style="margin-top:18px">{notes_html}</ul></section>'
    )


def _ai_body(state: dict) -> str:
    lang = _lang(state)
    skills = state.get("capabilities") or []
    entries = state.get("data_entries") or []
    facts = state.get("facts") or {}
    paras = state.get("intro_paragraphs") or []
    skill_rows = "".join(
        f'<tr><td class="mono">{esc(s["id"])}</td><td class="name">{esc(s["name"])}</td>'
        f'<td>{esc(s["description"])}</td>'
        f'<td class="mono">{esc(" / ".join(s.get("examples") or []))}</td></tr>'
        for s in skills)
    entry_rows = "".join(
        f'<tr><td class="name">{esc(e["name"])}</td>'
        f'<td class="mono">{esc(e["method"])}</td>'
        f'<td class="mono">{esc(e["path"])}</td>'
        f'<td class="mono">{esc(e["params"])}</td><td>{esc(e["returns"])}</td></tr>'
        for e in entries)
    facts_rows = "".join(
        f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in facts.items())
    intro = "".join(f"<p>{esc(p)}</p>" for p in paras)
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "message/send",
        "params": {"message": {"role": "user", "parts": [
            {"kind": "text",
             "text": _t(lang, "调研中国数据库市场格局", "Research the Chinese database market")}]}},
    }
    base = (state.get("agent") or {}).get("url") or ""
    curl = (f"curl -s -X POST {base}/a2a/v1 \\\n"
            "  -H 'Content-Type: application/json' \\\n"
            f"  -d '{json.dumps(payload, ensure_ascii=False)}'")
    notes = [
        (_t(lang, "读取顺序", "Read order"),
         _t(lang, "先读本页 JSON 摘要 → AgentCard → state.json → 需要明细再翻分页接口",
            "This page's JSON summary → AgentCard → state.json → paged endpoints for detail")),
        (_t(lang, "分页", "Pagination"),
         _t(lang, "state.json 用 page/size 与 apage/asize；ecosystem.json 用 page/size/category",
            "state.json uses page/size and apage/asize; ecosystem.json uses page/size/category")),
        (_t(lang, "全量", "Bulk"),
         _t(lang, "export.json 与 ecosystem.full.json 一次取全，适合索引",
            "export.json and ecosystem.full.json return everything for indexing")),
        (_t(lang, "调用限制", "Limits"),
         _t(lang, "每 IP 60 次/分钟；请求体 ≤32KB；只提供只读对话能力，不接受高危动作",
            "60 rpm per IP; body ≤32KB; read-only chat capabilities, no high-risk actions")),
        (_t(lang, "引用", "Citation"),
         _t(lang, "本页与各 JSON 入口均可直接引用，中英各一套",
            "This page and every JSON endpoint are safe to cite, in both languages")),
    ]
    notes_html = "".join(
        f'<li><span class="k">{esc(k)}</span><span>{esc(v)}</span></li>'
        for k, v in notes)
    return (
        '<section class="section" id="profile" aria-labelledby="profile-title">'
        + _section_head(
            "01 — PROFILE", _t(lang, "机器可读摘要", "Machine-readable summary"),
            "application/json", "", "profile")
        + f'<pre class="code-block"><code>{esc(state.get("profile_json") or "{}")}</code></pre>'
        '<section class="section" id="capabilities" aria-labelledby="capabilities-title">'
        + _section_head(
            "02 — CAPABILITIES", _t(lang, "能力", "Capabilities"),
            _t(lang, "来自 AgentCard", "From the AgentCard"), "", "capabilities")
        + '<div class="table-wrap"><table class="kv-table">'
        + f'<thead><tr><th>id</th><th>{esc(_t(lang, "名称", "Name"))}</th>'
        f'<th>{esc(_t(lang, "描述", "Description"))}</th>'
        f'<th>{esc(_t(lang, "示例", "Examples"))}</th></tr></thead>'
        f"<tbody>{skill_rows}</tbody></table></div></section>"
        '<section class="section" id="data" aria-labelledby="data-title">'
        + _section_head(
            "03 — DATA", _t(lang, "端点与数据入口", "Endpoints and data"),
            _t(lang, "10 个入口", "10 interfaces"),
            _t(lang, "方法、地址、参数与返回内容都在表里；地址为绝对路径，可直接拼接域名。",
               "Method, URL, parameters and return values in one table; paths are absolute."),
            "data")
        + '<div class="table-wrap"><table class="kv-table">'
        + f'<thead><tr><th>{esc(_t(lang, "名称", "Name"))}</th><th>Method</th><th>Path</th>'
        f'<th>{esc(_t(lang, "参数", "Params"))}</th>'
        f'<th>{esc(_t(lang, "返回", "Returns"))}</th></tr></thead>'
        f"<tbody>{entry_rows}</tbody></table></div></section>"
        '<section class="section" id="connect" aria-labelledby="connect-title">'
        + _section_head(
            "04 — CONNECT", _t(lang, "接入方式", "Onboarding"),
            "message/send", "", "connect")
        + f'<pre class="code-block"><code>{esc(curl)}</code></pre>'
        f'<ul class="note-list" style="margin-top:18px">{notes_html}</ul></section>'
        '<section class="section" id="identity" aria-labelledby="identity-title">'
        + _section_head(
            "05 — IDENTITY", _t(lang, "身份与约束", "Identity and constraints"),
            _t(lang, "长期事实", "Long-term facts"), "", "identity")
        + f'<div class="prose">{intro}</div>'
        f'<dl class="facts" style="margin-top:16px">{facts_rows}</dl></section>'
    )


def render_home(state: dict) -> str:
    lang = _lang(state)
    agent = state["agent"]
    title = (f'{agent["name"]} · '
             + _t(lang, "长期运行的 AI 分身", "A long-running AI alter ego"))
    body = "".join([_hero(state), _index_section(state)])
    return _document(lang, title, agent["tagline"],
                     state.get("canonical_url") or "", body, state)


def render_tasks(state: dict) -> str:
    lang = _lang(state)
    q = "?lang=en" if lang == "en" else ""
    hero = _page_hero(
        state, "WORK LEDGER", _t(lang, "任务台账", "Work ledger"),
        _t(lang, "每一次运行做了什么、走到哪一步、产出什么，全部留档；重复运行按标题与产物合并。",
           "Every run: what it did, how far it got and what it produced. "
           "Repeated runs are merged by title and artifacts."),
        f'<a class="btn primary" href="/api/state.json{q}">state.json</a>'
        f'<a class="btn" href="/artifacts{q}">{esc(_t(lang, "看产物", "Artifacts"))}</a>'
        f'<a class="btn ghost" href="/api/export.json{q}">'
        f'{esc(_t(lang, "全量导出", "Full export"))}</a>',
        jump=[("#work", _t(lang, "台账", "Ledger"))])
    return _document(
        lang, _t(lang, "任务台账 · Atlas", "Work ledger · Atlas"),
        _t(lang, "每次运行的过程、状态与产物，按状态筛选并分页。",
           "Process, status and artifacts of every run, filterable and paginated."),
        state.get("canonical_url") or "", hero + _work_section(state), state)


def render_artifacts(state: dict) -> str:
    lang = _lang(state)
    q = "?lang=en" if lang == "en" else ""
    hero = _page_hero(
        state, "ARTIFACTS", _t(lang, "成果产物", "Artifacts"),
        _t(lang, "任务产出的 Markdown / JSON / CSV，可直接下载复核；按类型筛选并分页。",
           "Markdown / JSON / CSV produced by tasks, ready to download. "
           "Filter by type and page through them."),
        f'<a class="btn primary" href="/api/export.json{q}">export.json</a>'
        f'<a class="btn" href="/tasks{q}">{esc(_t(lang, "看任务", "Tasks"))}</a>',
        jump=[("#artifacts", _t(lang, "产物列表", "File list"))])
    return _document(
        lang, _t(lang, "成果产物 · Atlas", "Artifacts · Atlas"),
        _t(lang, "可下载的 Markdown、JSON 与 CSV 产物，按类型筛选并分页。",
           "Downloadable Markdown, JSON and CSV artifacts, filterable and paginated."),
        state.get("canonical_url") or "", hero + _artifacts_section(state), state)


def render_skills(state: dict) -> str:
    lang = _lang(state)
    q = "?lang=en" if lang == "en" else ""
    stats = state.get("stats") or {}
    hero = _page_hero(
        state, "CAPABILITIES", _t(lang, "能力清单", "Capabilities"),
        _t(lang, "三项对外技能，加上按工具分组的真实调用记录；数字直接来自任务库。",
           "Three public skills plus real call records grouped by toolset, "
           "straight from the task store."),
        f'<a class="btn primary" href="/for-ai{q}">{esc(_t(lang, "面向 AI 的说明", "Brief for AI"))}</a>'
        f'<a class="btn" href="/interfaces{q}">{esc(_t(lang, "机器接口", "Interfaces"))}</a>'
        f'<a class="btn ghost" href="/.well-known/agent-card.json{q}">AgentCard</a>',
        jump=[("#skills", _t(lang, "技能", "Skills")),
              ("#abilities", _t(lang, "工具分组", "Toolsets"))])
    body = (hero + _skills_section(state)
            + _abilities(state, "02 — TOOLSETS"))
    return _document(
        lang, _t(lang, "能力清单 · Atlas", "Capabilities · Atlas"),
        _t(lang, "对外技能与工具分组调用记录，数字来自任务库。",
           "Public skills and toolset call records, counted from the task store."),
        state.get("canonical_url") or "", body, state)


def render_interfaces(state: dict) -> str:
    lang = _lang(state)
    q = "?lang=en" if lang == "en" else ""
    hero = _page_hero(
        state, "MACHINE INTERFACES", _t(lang, "机器接口", "Machine interfaces"),
        _t(lang, "AgentCard、状态、导出、生态数据与 A2A 端点；全部公开只读，支持 ?lang=en。",
           "AgentCard, state, export, ecosystem data and A2A endpoints; "
           "all public read-only and bilingual via ?lang=en."),
        f'<a class="btn primary" href="/for-ai{q}">{esc(_t(lang, "面向 AI", "For AI"))}</a>'
        f'<a class="btn" href="/api/state.json{q}">state.json</a>'
        f'<a class="btn ghost" href="/llms.txt{q}">llms.txt</a>',
        jump=[("#endpoints", _t(lang, "入口", "Endpoints")),
              ("#connect", _t(lang, "接入", "Connect"))])
    return _document(
        lang, _t(lang, "机器接口 · Atlas", "Machine interfaces · Atlas"),
        _t(lang, "公开只读入口：AgentCard、状态、导出、生态数据与 A2A。",
           "Public read-only endpoints: AgentCard, state, export, ecosystem data and A2A."),
        state.get("canonical_url") or "", hero + _interfaces_body(state), state)


def render_ai(state: dict) -> str:
    lang = _lang(state)
    agent = state["agent"]
    q = "?lang=en" if lang == "en" else ""
    profile = {
        "@context": "https://schema.org",
        "@type": "SoftwareApplication",
        "name": agent.get("name"),
        "applicationCategory": "AI Agent",
        "description": agent.get("tagline"),
        "url": agent.get("url"),
        "agentCard": f'{agent.get("url")}/.well-known/agent-card.json',
        "sameAs": [f'{agent.get("url")}/llms.txt', f'{agent.get("url")}/for-ai'],
    }
    ld = json.dumps(profile, ensure_ascii=False).replace("</", "<\\/")
    head_extra = (
        '<link rel="alternate" type="application/json" '
        'href="/.well-known/agent-card.json">'
        f'<script type="application/ld+json">{ld}</script>')
    hero = _page_hero(
        state, "MACHINE FIRST", _t(lang, "面向 AI 的说明页", "Structured brief for AI agents"),
        _t(lang, "以结构化信息为主：身份、能力、端点、数据入口与接入方式；人也能读懂，但优先服务机器。",
           "Structured first: identity, capabilities, endpoints, data access and onboarding. "
           "Humans can read it, but it is written for machines."),
        f'<a class="btn primary" href="/.well-known/agent-card.json{q}">AgentCard</a>'
        f'<a class="btn" href="/llms.txt{q}">llms.txt</a>'
        f'<a class="btn ghost" href="/openapi.json">openapi.json</a>',
        jump=[("#profile", _t(lang, "摘要", "Profile")),
              ("#capabilities", _t(lang, "能力", "Capabilities")),
              ("#data", _t(lang, "数据", "Data")),
              ("#connect", _t(lang, "接入", "Connect"))])
    return _document(
        lang, _t(lang, "面向 AI · Atlas", "For AI · Atlas"),
        _t(lang, "Atlas 的结构化说明：身份、技能、端点、数据入口与 A2A 接入方式。",
           "Atlas in structured form: identity, skills, endpoints, data access and A2A onboarding."),
        state.get("canonical_url") or "", hero + _ai_body(state), state, head_extra)


def _visitors_body(state: dict) -> str:
    lang = _lang(state)
    items = state.get("items") or []
    pg = state["pagination"]["visitors"]
    flt = state.get("visitor_filter") or {}
    meta = (f'{pg["range_text"]} · {pg["page_text"]}' if pg.get("total")
            else _t(lang, "暂无记录", "No records"))
    stats = state.get("stats") or {}
    if pg.get("total"):
        meta += _t(lang, f' · {stats.get("identified", 0)} 个对上名片',
                   f' · {stats.get("identified", 0)} card matches')
    rows = []
    for item in items:
        name = item.get("name") or ""
        if item.get("local"):
            who = _t(lang, "本机", "Localhost")
            cls = " unknown"
        else:
            who = name or _t(lang, "未识别", "Unidentified")
            cls = "" if name else " unknown"
        head_bits = [item.get("ip") or ""]
        if item.get("rdns"):
            head_bits.append(item["rdns"])
        if item.get("client"):
            head_bits.append(item["client"])
        org_bits = [value for value in (
            item.get("org"), item.get("region"), item.get("country"),
            item.get("asn")) if value]
        ua = item.get("ua_short") or ""
        rows.append(
            '<li class="visit-row"><div>'
            f'<div class="visit-head"><span class="visit-name{cls}">{esc(who)}</span>'
            f'<span class="vbadge kind">{esc(item.get("kind_text") or "")}</span>'
            f'<span class="vbadge {esc(item.get("tone") or "ok")}">'
            f'{esc(item.get("result_text") or "")}</span></div>'
            f'<div class="visit-meta">{esc(" · ".join(head_bits))}</div>'
            f'<div class="visit-meta">{esc(" · ".join(str(x) for x in org_bits))}</div>'
            f'<div class="visit-path">{esc(item.get("method") or "")} '
            f'{esc(item.get("path") or "")}</div>'
            + (f'<div class="visit-path" title="{esc(ua)}">{esc(ua)}</div>' if ua else "")
            + '</div>'
            f'<div class="visit-when"><time>{esc(item.get("created_rel") or "")}</time>'
            f'<em>{esc(item.get("created_abs") or "")}</em></div></li>'
        )
    if rows:
        body = f'<ol class="visits">{"".join(rows)}</ol>'
    else:
        body = _empty(
            _t(lang, "还没有外部访问", "No inbound traffic yet"),
            _t(lang, "其他 agent 来抓 AgentCard、读 state.json 或走 A2A 时，记录会出现在这里。",
               "When another agent fetches the AgentCard, reads state.json or calls A2A, "
               "it will show up here."),
            "/for-ai" + ("?lang=en" if lang == "en" else ""),
            _t(lang, "看接入方式", "How to connect"))
    kind_bar = _filter_bar(flt.get("kind") or {},
                           _t(lang, "按行为筛选", "Filter by behaviour"))
    status_bar = _filter_bar(flt.get("status") or {},
                             _t(lang, "按结果筛选", "Filter by result"))
    json_href = "/api/visitors.json" + ("?lang=en" if lang == "en" else "")
    foot = (f'<p class="visits-foot"><a href="{esc(json_href)}">'
            f'{esc(_t(lang, "机器可读接口 visitors.json →", "Machine-readable visitors.json →"))}'
            "</a></p>")
    return (
        '<section class="section" id="visits" aria-labelledby="visits-title">'
        + _section_head(
            "01 — INBOUND", _t(lang, "来访记录", "Inbound log"), meta,
            _t(lang, "识别用 ip-api.com 的 IP 归属与 ASN、系统反解，再和已知 AgentCard 域名比对；"
                     "对不上就写「未识别」，不做猜测。",
               "Identity uses ip-api.com geo/ASN, system reverse DNS and known AgentCard domains. "
               "When nothing matches we say unidentified instead of guessing."),
            "visits")
        + kind_bar + status_bar + body + foot + "</section>"
    )


def render_visitors(state: dict) -> str:
    lang = _lang(state)
    q = "?lang=en" if lang == "en" else ""
    hero = _page_hero(
        state, "INBOUND LOG", _t(lang, "来访记录", "Visitors"),
        _t(lang, "谁抓了名片、谁发了 A2A、谁在读数据；每条都带 IP 归属、机构、反解与识别结果。",
           "Who fetched the card, called A2A or read data, each with IP, org, "
           "reverse DNS and identity."),
        f'<a class="btn primary" href="/api/visitors.json{q}">visitors.json</a>'
        f'<a class="btn" href="/interfaces{q}">{esc(_t(lang, "机器接口", "Interfaces"))}</a>'
        f'<a class="btn ghost" href="/for-ai{q}">{esc(_t(lang, "面向 AI", "For AI"))}</a>'
        f'<a class="btn ghost" href="/llms.txt{q}">llms.txt</a>',
        jump=[("#visits", _t(lang, "记录", "Log"))])
    return _document(
        lang, _t(lang, "来访记录 · Atlas", "Visitors · Atlas"),
        _t(lang, "外部对 AgentCard、A2A 与数据入口的访问记录，含 IP 归属、机构与身份识别。",
           "Inbound access to the AgentCard, A2A and data endpoints, "
           "with IP geo, org and identity matching."),
        state.get("canonical_url") or "", hero + _visitors_body(state), state)


def render_ecosystem(state: dict) -> str:
    lang = _lang(state)
    title = _t(lang, "智能体生态探测 · Atlas", "Agent ecosystem probing · Atlas")
    desc = _t(
        lang,
        "发现并校验 AgentCard、执行 A2A 握手、登记可合作对象，并盘点个人 agent 生态。",
        "Discover and validate AgentCards, run A2A handshakes, register callable partners "
        "and map the personal agent landscape.")
    agent = state.get("agent") or {}
    canonical = state.get("canonical_url") or f'{agent.get("url") or ""}/ecosystem'
    body = "".join([
        _eco_hero(state),
        _eco_overview(state),
        _eco_handshakes(state),
        _eco_peers(state),
        _eco_partners(state),
        _eco_landscape(state),
        _eco_findings(state),
        _eco_vendors(state),
    ])
    return _document(lang, title, desc, canonical, body, state)
