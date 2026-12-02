/* fishkit_panel.js —— 鱼力max 9 个插件共用的面板外壳（fishkit 1.3.0，统一做法十.2、十一）
 *
 * 主副本：astrbot_plugins/_fishkit/panel_shell.js。sync_fishkit.py 把它同步成每个插件的 views/panel/fishkit_panel.js，
 * 9 份逐字节一样；插件里不改这个文件（要改就改主副本再同步，插件自己的东西写在 index.html 里）。
 *
 * ── 怎么用（index.html 里）──────────────────────────────────────────────────────────────────
 *   <body>
 *   <script src="fishkit_panel.js"></script>            ← 相对路径：两个版本都按带 token 的路径发页面，相对路径直接能用
 *   <script>
 *     FishPanel.mount({
 *       name: "群管说了算",                                       // 必填：插件中文名（顶栏「鱼力max · 群管说了算」）
 *       plugin: "astrbot_plugin_fatfish_groupadmin",               // 插件目录名（页脚「复制直达地址」直接弹出本插件配置用）
 *       repo: "github.com/Vegra85/astrbot_plugin_fatfish_groupadmin",  // 页脚的仓库地址（纯文字，能复制）
 *       stats: function (st, P) { return ["2 个群在安静", "1 个群在静音"]; },   // 状态块第二行的两三个数（花费、「临时 N 条」外壳自己加）
 *       holds: { buttons: [{ label: "安静", kind: "quiet" }] },     // 「这一阵」块（1.3.0，见下面）
 *       main: { title: "有状态的群", render: function (el, st, P) { el.innerHTML = "…"; } },  // 「最有用的那一块」
 *       folds: [{ key: "groups", title: function (st) { return "各个群（3 个）"; }, render: function (el, st, P) {} }]
 *     });
 *   </script>
 *   </body>
 *   AstrBot 会在 </body> 前面自己插桥（bridge-sdk.js）：外壳最多等它 5 秒，等不到就说「这个页面要在 AstrBot 的插件页面里打开」。
 *
 * ── opts 每一项 ─────────────────────────────────────────────────────────────────────────────
 *   name      必填。插件中文名，不带「鱼力max · 」。
 *   plugin    插件目录名（astrbot_plugin_fatfish_xxx）。不给就从 repo 的最后一截猜。页脚「配置：…卡片底部的齿轮」后面的
 *             「复制直达地址」用它拼 #/extension?open_config=<目录名>（两版都会直接弹出本插件的配置弹窗）。
 *   repo      页脚的仓库地址（纯文字：沙箱 iframe 里链接打不开新窗口，让人复制）。
 *   poll      轮询 state 的间隔（秒），夹到 10～20，默认 15。标签页不在前台、正在操作、正在输入时不刷。
 *   openParams  第一次读 state 带的参数（比如 {open: 1}：打开面板时才去 QQ 取一次群列表）。
 *   version / astrbot / enabled   function (st) → 值；不给就读 st.version、st.astrbot、st.enabled（enabled === false 时顶栏加「· 已停用」）。
 *   stats     function (st, P) → [字符串…]：状态块第二行的两三个数（「今天补了 1 次」「等着补的 0 个」）；空的不写。
 *             后面外壳自己加：「临时 N 条」（有 holds、现在有临时设置时）、「额外调模型 n / 上限 次（约 ¥x）」/「默认不额外调模型」。
 *   banner    function (st, P) → 字符串：要另外挂一条黄条时给（比如「排障中：日志正在写完整号码」），没有给 ""。
 *   holds     （1.3.0）「这一阵」块：总览第一屏、状态块下面，平时就看得见、点得到。不给就不画。
 *             { title: 小标题（默认「这一阵（临时，到点自己恢复）」）,
 *               help: 「这是什么 ▸」里的一句说明（可选）,
 *               scopes: function (st, P) → [{ref, show, name}]：范围下拉（默认：「所有群」(*) + st.seen 里见过的群；
 *                       private: true 时最后加「私聊」(p)）；只有全局、不选群的插件给 false（不画范围下拉，scope 一律 "*"）,
 *               private: true（默认范围里加「私聊」）, scope: 默认选哪个（默认 "*"）,
 *               person: { list: function (st, P) → [{ref, show, name}], placeholder: "选一个人…", empty: "没人时那句",
                         need: "没选人就点了按钮时那句" }：要选「人」的（认 AI 的「人 + 群」、群管说了算的「别理他」）,
 *               hours: [1, 2, 4, 8, 24, "morning"]（默认这几档；"morning" = 到明早 8 点；小于 1 的写成分钟）或 function (st, P) → 同样的数组,
               hoursDefault: 默认选哪档（或 function (st, P)：时长默认跟配置走的插件用）,
 *               buttons: [{label, kind, op（默认 "hold"）, body: {…另带的参数}, who: true（要带选的人）, noScope: true（不带范围）,
                         noHours: true（不带时长）, ask: {title, lines, ok} 或
 *                         function (body, 范围的字) → 同样的东西 / null（先在页面里问一句）, why: "灰着，点了说原因", cls}]
 *                        或 function (st, P) → 同样的数组,
 *               rows: function (st, P) → [行]（默认 st.holds.rows：fishkit Holds.view() 的写法）,
 *               note: 字符串或 function (st, P)：按钮下面的小字,
 *               empty: 没有临时设置时那句（默认「现在没有临时设置，全按配置走。」） }
 *             点按钮 → POST action {op: "hold", kind, scope, hours | until: "morning", who?, …body}；列表每行「撤销」→ 那一行的 undo
 *             （默认 {op: "unhold", id}）。
 *   main      「最有用的那一块」：{ title: 字符串 / function (st)（可选，小标题）, render: function (el, st, P) }。
 *             空的时候自己写一句话（「还没有没回的 @」），别画一屏的 0。
 *   folds     插件自己的折叠块，按顺序画在「最有用的那一块」下面：
 *             [{ key, title: 字符串 / function (st) → 带数字的标题（「各个群现在（3 个群）」）, render: function (el, st, P),
 *                when: function (st) → false 时这一块不画（可选）, open: true（可选，默认收着） }]。
 *             只有点开的折叠块才画（点开那一下、之后每次 state 更新都重画）。
 *   tabs      插件自己的页签（「总览」永远是第一个，外壳自己画；只有总览时不画页签栏）：
 *             [{ key, title, render: function (el, st, P) }]。只画看得见的那一个。
 *   debug     「排查用」折叠块（花了多少下面、页脚上面）：{ title（默认「排查用」）, render: function (el, st, P)（可选）,
 *             export: { endpoint: "export", params: {}, filename: "xxx.json", label: "导出排障信息" }（可选：走桥的 download） }。
 *             不给 debug 就不画这一块。
 *   isState   function (d) → true：action 接口回的就是新的 state（直接拿来画，不再读一次）。不给：d.state 是对象就用它，否则重读 state。
 *   confirmField  确认码回传用的键（默认 "confirm"；法庭是 "code"）。
 *   onClick   function (ev, P) → true 表示这次点击插件自己处理了（外壳不再管）。插件自己的按钮优先用 P.btn（下面）。
 *   onState   function (st, P)：每次读到新的 state 后调一下（可选）。
 *   root      挂到哪个元素里（选择器或元素，默认 document.body）。
 *
 * ── 给插件画内容用的小工具（render 的第三个参数 P，也挂在 window.FishPanel 上）────────────────
 *   P.st / P.doc / P.spend   最近一次 state / doctor / spend 接口的数据（还没读到是 null）
 *   P.full                   「显示完整号码」开着没有（开着时 state 带 full=1，后端在同一条里加 raw_id / raw_name）
 *   P.api                    AstrBot 的桥（window.AstrBotPluginView）
 *   P.esc(s)                 转义成 HTML
 *   P.fmt(n)                 数字：812 / 3.4千 / 1.2万（不出现 5 位以上的连续数字）
 *   P.ago(t)                 「3 分钟前」（t 是秒级时间戳）；P.left(秒) →「1 小时 5 分钟」
 *   P.until(x)               （1.3.0）「到 21:00（还有 1 小时 5 分）」：x = {until_text, until, left}（fishkit Holds 一行的写法：
 *                            钟点按 AstrBot 的时区，后端写好）或者秒级时间戳（退回浏览器的钟点）
 *   P.table(head, rows, o)   表格 HTML（外面套横向滚动，窄屏能看）：head = ["群", "状态", …]；rows = [[格, 格…], …]；
 *                            格是字符串 / 数字（自动转义）或 {html: "…"}（原样放）；o.empty = 没有行时那一句；o.cls = 表格 class；
 *                            （1.3.0）o.more = function (行号) → 这一行的详情 HTML（"" = 没有）：「关键几列 + 点开看详情」，
 *                            每行最后多一格「详情 ▸」，点开在下面展开一整行（代替横着滚）；o.moreKey = 记开没开用的前缀
 *   P.fold(key, title, html, open)  折叠块 HTML（<details data-key>）：重画以后点开的照样开着（按 key 记，只在这一页里）
 *   P.btn(label, body, o)    按钮 HTML：点了就 POST action（body = {op, …}，开着完整号码时自动带 full=1）。
 *                            o.ask = {title, lines, ok}：先在页面里问一句（插件页没有弹窗权限，不能用浏览器自带的确认框）；
 *                            o.cls = "danger" / "mini" / "link"；o.disabled = true；
 *                            （1.3.0）o.why = "为什么点不了"：按钮画成灰的，点了不调后端、只说这一句
 *   P.menu(html, o)          （1.3.0）一行按钮太多时收进「更多 ▾」：html = 收进去的那几个按钮；o.label（默认「更多 ▾」）、o.key（重画后照样开着）
 *   P.help(text, o)          （1.3.0）页签 / 块开头的说明默认收成「这是什么 ▸」：o.html = true 时 text 原样放；o.key；o.title
 *   P.copyLink(hash, o)      （1.3.0）「复制直达地址」按钮 + 地址（能全选）：hash = "#/…" 那一截（"/config"、"/extension?open_config=…"），
 *                            前面拼 WebUI 地址（面板里拿得到就拼上：location.ancestorOrigins / document.referrer / location.origin，
 *                            拿不到就只复制 # 后面那截、说清粘在哪）。复制先试 navigator.clipboard，再试 execCommand('copy')，
 *                            都不行就把地址选中、叫人按 Ctrl+C。o.label；o.short = true 不显示地址本身
 *   P.modelPicker(models, value, o)  （1.3.0）选模型的下拉 HTML：models = doctor 接口的 models（fishkit model_choices），
 *                            每项标「能看图 / 不能看图 / 能用工具 / 对话模型，往往最贵 / 现在找不到」；o.key；o.empty（「不选」那项的字）
 *   P.groupPick(list, o)     （1.3.0）选群的下拉 HTML：list = [{ref, show, name}]（st.seen）；o.all（默认 true：「所有群」*）、
 *                            o.private（「私聊」p）、o.value、o.cls
 *   P.act(body, el)          直接调 action（P.btn 点了就是走它）。后端回 {confirm: {…}}（预览 + 60 秒确认码，统一做法一.4）时
 *                            自动问一句、确认了带上确认码再调一次；认得的写法：confirm = {code / token, title / text / what,
 *                            lines, sec / expires_in / ttl}、confirm = "确认码"（配 what、expires）、need_confirm = true。
 *                            做完提示 d.msg（没有就「好了。」）；（1.3.0）d.undo = {op, …} 时提示条里带「撤销」按钮。按 isState 更新页面 → Promise(d)
 *   P.ask({title, lines, ok, cancel, sec})  页面里的确认框 → Promise(true / false)；sec 给了就倒计时，到点不能点「确定」
 *   P.toast(text, bad, undo) 页面上方一行提示（bad = 红的；undo = {op, …} 时带「撤销」）；P.oops(前缀, 错误) 写进红色错误行
 *   P.reload()               马上重读 state 并重画；P.recheck() 马上重新体检（不用缓存）
 *   P.once(el, html)         el 第一次画时放进 html → true；之后不动它 → false（放输入框、下拉框这种不该每次重画的）
 *   P.who(x)                 人：「阿* 人#9c1e」；完整号码开着且有 raw_id →「阿木（号码）」
 *   P.group(x)               群：「群#k3fa 高三…」；完整号码开着且有 raw_id →「群 号码 完整群名」
 *
 * ── 外壳会调的后端接口（统一做法四.2，路由 /<插件名>/xxx，返回 {"status": "ok", "data": …}，出错 {"status": "error",
 *    "message": "一句人话"}：桥会拆出 data、把 message 当错误抛给页面；要给页面看的那句话、撤销都放进 data）──────────
 *   GET state  （每 poll 秒；带 full=1 / fresh=1 / openParams）：插件自己的数据，外壳只读：version、astrbot、enabled
 *              （用 opts 的同名函数可以改）、at（服务器的秒级时间：算「还剩多久」）、holds（{rows, n}：fishkit Holds.view()）、
 *              seen（[{ref, show, name}]：fishkit SeenGroups.view()，「这一阵」默认的选群）、conf_overridden（fishkit
 *              ConfEdit.overridden()：面板改过、又被配置弹窗盖回去的，顶上挂一条黄条带「再改一次」「知道了」）；
 *              其余全交给插件的 stats / main / folds / tabs。
 *   GET doctor （打开时、之后每 60 秒、点「重新检查」时带 refresh=1；改了配置以后也读一次）：
 *              { name, version, astrbot, at,
 *                headline: "正常" / "有 1 件事要处理：… → …"（fishkit check_headline，跟 /短名 第一行同一句；没给外壳照同样的规则自己算）,
 *                summary: {error, warn, info, ok, skip}（没给外壳自己数）,
 *                items: [{id, status: error / warn / info / ok / skip, title, now, why, fix, where, faq: {q, a}, first: true（新手先做）,
 *                         go: fishkit check_go 的结果（「去改」：kind=conf 画控件，kind=link 给复制地址 + 点法）}],
 *                models: [fishkit model_choices]（有「选模型」的控件时）,
 *                peers: {known: ["认得的同类插件名", …], installed: ["装了的", …]}（可选：「同类插件：认得 N 个，现在装了 M 个」） }
 *   GET spend  （打开时、之后每 60 秒）：
 *              { brief: {calls, cap, money: "¥0.02" / "", off: true / false}（状态块第二行最后那一项；off = 默认不额外调模型、现在也没开）,
 *                note: "表上面那句（可选，默认「只算本插件自己调的模型……」）",
 *                rows: [{use, today_text: "3 / 100", paused: "14:30" / "", tokens_text, d7_text, after_cap, model, where（去哪改）}],
 *                money: "约 ¥0.02"（填了价格才有：合计那一行）, notes: ["表下面的小字", …] }
 *   POST action（P.btn / P.act）：{op, …}；回 d.msg、d.undo（可选）、新的 state（isState）或 confirm（见 P.act）。外壳自己会发的 op：
 *              set_conf {key, value} → 改本插件配置（fishkit ConfEdit.set：白名单 + 校验 + save_config，不重载插件）；
 *                        回 msg、undo（{op: "set_conf", key, value: 原来的}）；外壳接着重读 doctor
 *              conf_ack {key}        → 「知道了」：不再提示这一项被配置弹窗盖回去（ConfEdit.ack）
 *              hold {kind, scope, hours | until: "morning", who?, …} → 「这一阵」设一条（fishkit Holds.add）；回 msg、undo（{op: "unhold", id}）
 *              unhold {id}           → 撤销一条（Holds.undo）；回 msg
 *   GET export （只在 opts.debug.export 给了时，走桥的 download）。
 *
 * 不引外网资源；不用浏览器存储（插件页在沙箱 iframe 里，一碰就抛错）：开关、点开了哪块都只在这一页里记，刷新就回到默认。
 * 面板跳不出 iframe（沙箱没有 allow-top-navigation / allow-popups）：一律「复制直达地址 → 粘到浏览器地址栏」，别在面板里打开 WebUI 的地址。
 * 主题跟 AstrBot（桥在 <html> 上设 data-theme="dark"），颜色全是 CSS 变量。
 */
(function () {
  "use strict";
  if (window.FishPanel && window.FishPanel.mount) return;

  var SHELL_VERSION = "1.3.0";
  var FULL_SEC = 5 * 60;       // 「显示完整号码」开 5 分钟自动关
  var SLOW_MS = 60 * 1000;     // doctor / spend 多久重读一次
  var LEVELS = ["error", "warn", "info", "ok", "skip"];
  var LEVEL_NAME = { error: "要处理", warn: "建议", info: "提示", ok: "正常", skip: "查不了" };
  var SPEND_NOTE = "只算本插件自己调的模型，不含正常回话（正常回话的 token 在 WebUI 左侧「数据与日志」→「统计」）。";
  var HOLD_HOURS = [1, 2, 4, 8, 24, "morning"];
  var HOLD_EMPTY = "现在没有临时设置，全按配置走。";

  var CSS = [
    ":root{color-scheme:light;--fp-bg:#ffffff;--fp-fg:#1f2328;--fp-muted:#656d76;--fp-line:#e5e7eb;--fp-card:#f6f8fa;--fp-acc:#2563eb;",
    "--fp-good:#0ca30c;--fp-warn:#d99a06;--fp-bad:#d03b3b;--fp-badfg:#b42318;--fp-wash-good:rgba(12,163,12,.10);",
    "--fp-wash-warn:rgba(250,178,25,.18);--fp-wash-bad:rgba(208,59,59,.10);--fp-wash-acc:rgba(37,99,235,.08);--fp-dim:#9aa4b2}",
    "@media (prefers-color-scheme:dark){:root:not([data-theme=\"light\"]){color-scheme:dark;--fp-bg:#16181d;--fp-fg:#e6e6e6;--fp-muted:#9aa4b2;",
    "--fp-line:#2c313a;--fp-card:#1e2128;--fp-acc:#60a5fa;--fp-badfg:#f87171;--fp-warn:#fab219;--fp-wash-good:rgba(12,163,12,.18);",
    "--fp-wash-warn:rgba(250,178,25,.16);--fp-wash-bad:rgba(208,59,59,.20);--fp-wash-acc:rgba(96,165,250,.12);--fp-dim:#6b7280}}",
    "html[data-theme=\"dark\"]{color-scheme:dark;--fp-bg:#16181d;--fp-fg:#e6e6e6;--fp-muted:#9aa4b2;--fp-line:#2c313a;--fp-card:#1e2128;",
    "--fp-acc:#60a5fa;--fp-badfg:#f87171;--fp-warn:#fab219;--fp-wash-good:rgba(12,163,12,.18);--fp-wash-warn:rgba(250,178,25,.16);",
    "--fp-wash-bad:rgba(208,59,59,.20);--fp-wash-acc:rgba(96,165,250,.12);--fp-dim:#6b7280}",
    ".fp,.fp *{box-sizing:border-box}.fp [hidden]{display:none!important}",
    "body{margin:0;background:var(--fp-bg);color:var(--fp-fg)}",
    ".fp{padding:12px 16px 20px;font:14px/1.6 system-ui,-apple-system,\"Segoe UI\",\"PingFang SC\",\"Microsoft YaHei\",sans-serif;",
    "background:var(--fp-bg);color:var(--fp-fg);max-width:1200px}",
    ".fp-muted{color:var(--fp-muted)}.fp-small{font-size:12px}.fp b{font-weight:600}",
    ".fp button{font:inherit;font-size:12px;padding:3px 9px;border-radius:6px;border:1px solid var(--fp-line);background:var(--fp-bg);",
    "color:var(--fp-fg);cursor:pointer;margin:0 4px 3px 0;white-space:nowrap}",
    ".fp button:hover{border-color:var(--fp-acc);color:var(--fp-acc)}.fp button:disabled{opacity:.5;cursor:default}",
    ".fp button.mini{padding:0 6px;margin:0 0 0 4px}.fp button.link{border:none;padding:0;margin:0 0 0 6px;color:var(--fp-acc);background:none}",
    ".fp button.danger{border-color:var(--fp-bad);color:var(--fp-badfg)}.fp button.fp-dis{opacity:.5;cursor:help}",
    ".fp button.pri{border-color:var(--fp-acc);color:var(--fp-acc)}",
    ".fp input,.fp select,.fp textarea{font:inherit;font-size:13px;padding:3px 8px;border-radius:6px;border:1px solid var(--fp-line);",
    "background:var(--fp-bg);color:var(--fp-fg);max-width:100%}",
    ".fp-top{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:6px 16px;padding-bottom:8px;",
    "border-bottom:1px solid var(--fp-line)}",
    ".fp-name{font-size:16px;font-weight:600}.fp-off{color:var(--fp-badfg);font-weight:600}",
    ".fp-right{display:flex;align-items:center;gap:12px;flex-wrap:wrap}",
    ".fp-switch{display:inline-flex;align-items:center;gap:6px;cursor:pointer;user-select:none}.fp-switch input{width:16px;height:16px;margin:0}",
    ".fp-ybar{margin:10px 0 0;padding:7px 12px;border-radius:8px;border:1px solid var(--fp-warn);background:var(--fp-wash-warn)}",
    ".fp-ybar button{margin:0 0 0 8px}.fp-ybar>div+div{margin-top:4px}",
    ".fp-err{color:var(--fp-badfg);margin:8px 0 0}.fp-err:empty{display:none}",
    ".fp-msg{margin:8px 0 0;padding:6px 10px;border-radius:8px;border:1px solid var(--fp-line);background:var(--fp-wash-acc)}",
    ".fp-msg.bad{background:var(--fp-wash-bad);border-color:var(--fp-bad)}",
    ".fp-status{margin:12px 0 0;padding:10px 14px;border-radius:10px;border:1px solid var(--fp-line);border-left-width:4px;background:var(--fp-card)}",
    ".fp-status.lv-error{border-left-color:var(--fp-bad)}.fp-status.lv-warn{border-left-color:var(--fp-warn)}",
    ".fp-status.lv-ok{border-left-color:var(--fp-good)}",
    ".fp-line1{font-size:15px}.fp-line2{margin-top:2px;color:var(--fp-muted)}",
    ".fp-dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:7px;vertical-align:1px;background:var(--fp-dim)}",
    ".lv-error .fp-dot,.fp-dot.error{background:var(--fp-bad)}.lv-warn .fp-dot,.fp-dot.warn{background:var(--fp-warn)}",
    ".lv-ok .fp-dot,.fp-dot.ok{background:var(--fp-good)}.fp-dot.info,.fp-dot.skip{background:var(--fp-dim)}",
    ".fp details{margin:6px 0 0}.fp summary{cursor:pointer;user-select:none;padding:3px 0}",
    ".fp summary::marker{color:var(--fp-muted)}",
    ".fp-doc>summary{color:var(--fp-acc)}",
    ".fp-docbody{margin:6px 0 4px;padding:8px 12px;border-radius:8px;background:var(--fp-bg);border:1px solid var(--fp-line)}",
    ".fp-h{font-weight:600;margin:8px 0 4px}.fp-h:first-child{margin-top:0}",
    ".fp-item{margin:4px 0 10px;padding:0 0 0 12px;border-left:3px solid var(--fp-line)}",
    ".fp-item.error{border-left-color:var(--fp-bad)}.fp-item.warn{border-left-color:var(--fp-warn)}",
    ".fp-item .k{color:var(--fp-muted)}.fp-faq{margin-top:2px;padding:4px 8px;border-radius:6px;background:var(--fp-wash-acc);font-size:13px}",
    ".fp-go{margin-top:4px;padding:6px 10px;border-radius:6px;border:1px dashed var(--fp-line);font-size:13px}",
    ".fp-go .fp-conf{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px}.fp-go .fp-conf button{margin:0}",
    ".fp-steps{margin:2px 0 0;padding-left:22px}.fp-steps li{margin:1px 0}",
    ".fp-link{display:inline-flex;flex-wrap:wrap;align-items:center;gap:4px 8px;max-width:100%}.fp-link button{margin:0}",
    ".fp-url{font-family:ui-monospace,Consolas,monospace;font-size:12px;user-select:all;overflow-wrap:anywhere;word-break:break-all;",
    "padding:1px 6px;border-radius:4px;border:1px dashed var(--fp-line);background:var(--fp-card);color:var(--fp-fg)}",
    ".fp-list{margin:4px 0 6px;padding-left:18px}.fp-list li{margin:2px 0;word-break:break-word}",
    ".fp-tabs{display:flex;flex-wrap:wrap;gap:6px;margin:14px 0 4px}",
    ".fp-tabs button{font-size:13px;padding:4px 14px;border-radius:16px;margin:0}",
    ".fp-tabs button.on{background:var(--fp-acc);border-color:var(--fp-acc);color:#fff}",
    ".fp-sec{margin-top:12px}",
    ".fp-mainh{font-size:15px;font-weight:600;margin:0 0 6px}",
    ".fp-holds{margin:0 0 14px;padding:10px 14px;border-radius:10px;border:1px solid var(--fp-line);background:var(--fp-card)}",
    ".fp-hbar{display:flex;flex-wrap:wrap;align-items:center;gap:6px 8px;margin:4px 0 2px}.fp-hbar select{max-width:280px}",
    ".fp-hbar button{margin:0}.fp-hlist{margin-top:6px}.fp-hlist .fp-list{margin:2px 0 0}",
    ".fp-fold{border-top:1px solid var(--fp-line);margin:0;padding:4px 0}.fp-fold>summary{font-weight:600;padding:6px 0}",
    ".fp-foldbody{padding:2px 0 10px}",
    ".fp-folds{margin-top:14px;border-bottom:1px solid var(--fp-line)}",
    ".fp-wrap{overflow-x:auto;border:1px solid var(--fp-line);border-radius:10px;margin:4px 0}",
    ".fp-wrap>table{border-collapse:collapse;width:100%;min-width:480px}",
    ".fp th,.fp td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--fp-line);vertical-align:top}",
    ".fp th{color:var(--fp-muted);font-weight:500;font-size:12px;background:var(--fp-card);white-space:nowrap}",
    ".fp tr:last-child td{border-bottom:none}.fp td.n{font-variant-numeric:tabular-nums;white-space:nowrap}",
    ".fp tr.fp-moretr td{background:var(--fp-card);font-size:13px}",
    ".fp-empty{color:var(--fp-muted);padding:6px 0}",
    ".fp-tag{display:inline-block;padding:0 6px;border-radius:6px;font-size:12px;border:1px solid var(--fp-line);white-space:nowrap;margin-right:4px}",
    ".fp-tag.first{border-color:var(--fp-acc);color:var(--fp-acc);margin:0 0 0 6px}",
    ".fp-menu{display:inline-block;margin:0;vertical-align:top}.fp-menu>summary{list-style:none;display:inline-block;font-size:12px;",
    "padding:3px 9px;border:1px solid var(--fp-line);border-radius:6px;margin:0 4px 3px 0}.fp-menu>summary::-webkit-details-marker{display:none}",
    ".fp-menubody{display:flex;flex-wrap:wrap;gap:4px;padding:4px 0}.fp-menubody button{margin:0}",
    ".fp-help>summary{font-size:12px;color:var(--fp-muted);padding:0}.fp-help>div{font-size:13px;color:var(--fp-muted);margin:2px 0 6px}",
    ".fp-ask{margin:10px 0 0;padding:10px 14px;border-radius:10px;border:1px solid var(--fp-bad);background:var(--fp-wash-bad)}",
    ".fp-ask ul{margin:4px 0 8px;padding-left:18px}",
    ".fp-foot{margin-top:22px;padding-top:10px;border-top:1px solid var(--fp-line);font-size:12px;color:var(--fp-muted)}",
    ".fp-foot>div{margin:2px 0}",
    ".fp-sel{user-select:all;overflow-wrap:anywhere;word-break:break-all;color:var(--fp-fg)}",
    "@media (max-width:600px){.fp{padding:10px 10px 16px}.fp-status{padding:8px 10px}.fp-holds{padding:8px 10px}.fp-hbar select{max-width:100%}}"
  ].join("\n");

  // ───────── 小工具 ─────────
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c];
    });
  }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function msgOf(e) { return e && e.message ? e.message : String(e || "出错了"); }
  function fmt(n) {
    var x = Number(n);
    if (!isFinite(x)) return "?";
    var sign = x < 0 ? "-" : "";
    x = Math.abs(x);
    if (x < 1000) return sign + String(Math.round(x));
    var units = [["亿", 1e8], ["万", 1e4], ["千", 1e3]];
    for (var i = 0; i < units.length; i++) {
      if (x >= units[i][1]) return sign + (x / units[i][1]).toFixed(1).replace(/\.0$/, "") + units[i][0];
    }
    return sign + String(Math.round(x));
  }
  function ago(t) {
    if (!t) return "";
    var s = Math.max(0, Math.floor(Date.now() / 1000 - Number(t)));
    if (s < 60) return s + " 秒前";
    if (s < 3600) return Math.floor(s / 60) + " 分钟前";
    if (s < 86400) return Math.floor(s / 3600) + " 小时前";
    return Math.floor(s / 86400) + " 天前";
  }
  function left(s) {
    s = Math.max(0, Number(s) || 0);
    if (s >= 3600) return Math.floor(s / 3600) + " 小时 " + Math.floor((s % 3600) / 60) + " 分钟";
    return Math.max(1, Math.ceil(s / 60)) + " 分钟";
  }
  function leftShort(s) {
    // 跟 fishkit.left_text 一样：「1 小时 5 分」「40 分」「不到 1 分」
    s = Math.max(0, Math.floor(Number(s) || 0));
    if (s < 60) return "不到 1 分";
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    if (h && m) return h + " 小时 " + m + " 分";
    return h ? h + " 小时" : m + " 分";
  }
  function serverNow() {
    // 按服务器的钟算「还剩多久」：state 带 at（秒），加上从读到它以后过了多久；没有就用浏览器的钟
    var st = S.st;
    if (st && Number(st.at) && S.lastOk) return Number(st.at) + (Date.now() - S.lastOk) / 1000;
    return Date.now() / 1000;
  }
  function hm(ts) {
    var d = new Date(Number(ts) * 1000);
    return ("0" + d.getHours()).slice(-2) + ":" + ("0" + d.getMinutes()).slice(-2);
  }
  function until(x) {
    // 「到 21:00（还有 1 小时 5 分）」：x = {until_text, until, left} 或者秒级时间戳
    if (x == null || x === "") return "";
    var txt = "", rest = null;
    if (typeof x === "object") {
      txt = String(x.until_text || (x.until ? hm(x.until) : ""));
      if (x.until) rest = Number(x.until) - serverNow();
      else if (x.left != null) rest = Number(x.left);
    } else {
      txt = hm(x);
      rest = Number(x) - Date.now() / 1000;
    }
    if (!txt) return "";
    var to = "到" + (/^[\x00-\x7f]/.test(txt) ? " " : "") + txt;
    if (rest == null || !isFinite(rest)) return to;
    return to + "（" + (rest > 0 ? "还有 " + leftShort(rest) : "马上") + "）";
  }
  function cell(c) {
    if (c && typeof c === "object" && "html" in c) return String(c.html == null ? "" : c.html);
    return esc(c);
  }
  function table(head, rows, o) {
    o = o || {};
    rows = rows || [];
    if (!rows.length) return '<div class="fp-empty">' + esc(o.empty || "没有。") + "</div>";
    var hasMore = typeof o.more === "function";
    var ncol = Math.max(head ? head.length : 0, rows.reduce(function (m, r) { return Math.max(m, (r || []).length); }, 0)) + (hasMore ? 1 : 0);
    return '<div class="fp-wrap"><table' + (o.cls ? ' class="' + esc(o.cls) + '"' : "") + ">" +
      (head && head.length ? "<tr>" + head.map(function (h) { return "<th>" + cell(h) + "</th>"; }).join("") + (hasMore ? "<th></th>" : "") + "</tr>" : "") +
      rows.map(function (r, ri) {
        var more = hasMore ? String(o.more(ri) || "") : "";
        var key = (o.moreKey || "row") + ":" + ri;
        var opened = more && S.opened[key] === true;
        return "<tr>" + (r || []).map(function (c, i) {
          var num = o.num && o.num.indexOf(i) >= 0;
          return "<td" + (num ? ' class="n"' : "") + ">" + cell(c) + "</td>";
        }).join("") + (hasMore ? "<td>" + (more ? '<button type="button" class="link" data-fp-more="' + esc(key) + '">' + (opened ? "收起 ▾" : "详情 ▸") +
          "</button>" : "") + "</td>" : "") + "</tr>" +
          (more ? '<tr class="fp-moretr" data-fp-morerow="' + esc(key) + '"' + (opened ? "" : " hidden") + '><td colspan="' + ncol + '">' + more + "</td></tr>" : "");
      }).join("") + "</table></div>";
  }
  function fold(key, title, html, open) {
    var k = String(key || "");
    var isOpen = S.opened.hasOwnProperty(k) ? S.opened[k] : !!open;
    return '<details class="fp-sub" data-key="' + esc(k) + '"' + (isOpen ? " open" : "") + "><summary>" + esc(title) +
      "</summary>" + (html || "") + "</details>";
  }
  function btn(label, body, o) {
    o = o || {};
    if (o.why) {
      return '<button type="button" class="fp-dis ' + esc(o.cls || "") + '" data-fp-why="' + esc(o.why) + '" title="' + esc(o.why) + '">' +
        esc(label) + "</button>";
    }
    var a = ' data-fp-act="' + esc(JSON.stringify(body || {})) + '"';
    if (o.ask) a += ' data-fp-ask="' + esc(JSON.stringify(o.ask)) + '"';
    return '<button type="button" class="' + esc(o.cls || "") + '"' + a + (o.disabled ? " disabled" : "") + ">" + esc(label) + "</button>";
  }
  function menu(html, o) {
    o = o || {};
    if (!html) return "";
    var k = o.key ? String(o.key) : "";
    var isOpen = k && S.opened[k] === true;
    return '<details class="fp-menu"' + (k ? ' data-key="' + esc(k) + '"' : "") + (isOpen ? " open" : "") + "><summary>" +
      esc(o.label || "更多 ▾") + '</summary><div class="fp-menubody">' + html + "</div></details>";
  }
  function help(text, o) {
    o = o || {};
    if (!text) return "";
    var k = o.key ? String(o.key) : "";
    return '<details class="fp-help"' + (k ? ' data-key="' + esc(k) + '"' : "") + (k && S.opened[k] ? " open" : "") + "><summary>" +
      esc(o.title || "这是什么 ▸") + "</summary><div>" + (o.html ? String(text) : esc(text)) + "</div></details>";
  }
  function once(el, html) {
    if (!el || el.getAttribute("data-fp-built") === "1") return false;
    el.innerHTML = html;
    el.setAttribute("data-fp-built", "1");
    return true;
  }
  function who(x) {
    x = x || {};
    if (S.full && x.raw_id) return esc(x.raw_name || "某人") + ' <span class="fp-muted">（' + esc(x.raw_id) + "）</span>";
    return esc(x.name || "") + (x.show ? ' <span class="fp-muted">' + esc(x.show) + "</span>" : "");
  }
  function group(x) {
    x = x || {};
    if (S.full && x.raw_id) {
      return "<b>群 " + esc(x.raw_id) + "</b>" + (x.raw_name ? " " + esc(x.raw_name) : "") +
        (x.show ? ' <span class="fp-muted fp-small">' + esc(x.show) + "</span>" : "");
    }
    return "<b>" + esc(x.show || "群#?") + "</b>" + (x.name ? " " + esc(x.name) : "");
  }
  function levelOf(x) {
    var s = String((x && x.status) || "");
    if (s === "ok" && x.tip) return "info";
    return LEVELS.indexOf(s) >= 0 ? s : "skip";
  }
  function countItems(items) {
    var c = { error: 0, warn: 0, info: 0, ok: 0, skip: 0 };
    (items || []).forEach(function (x) { c[levelOf(x)] += 1; });
    return c;
  }
  function headlineOf(doc) {
    // 跟 fishkit.check_headline 同一个规则（后端给了 headline 就用后端的）
    if (doc && doc.headline) return String(doc.headline);
    var items = (doc && doc.items) || [];
    var c = (doc && doc.summary) || countItems(items);
    var e = Number(c.error) || 0, w = Number(c.warn) || 0;
    if (!e && !w) return "正常";
    var lv = e ? "error" : "warn";
    var head = e ? "有 " + e + " 件事要处理" : "有 " + w + " 条建议";
    var first = null;
    for (var i = 0; i < items.length; i++) { if (levelOf(items[i]) === lv) { first = items[i]; break; } }
    if (!first) return head;
    var short = String(first.short || String(first.fix || "").split(/[。；;！!？?\n]/)[0] || "").trim();
    var t = String(first.title || "");
    if (t.length > 40) t = t.slice(0, 40) + "…";
    if (short.length > 30) short = short.slice(0, 30) + "…";
    return head + "：" + t + (short ? " → " + short : "");
  }
  function sumText(c) {
    var parts = [];
    if (c.error) parts.push(c.error + " 件要处理");
    if (c.warn) parts.push(c.warn + " 条建议");
    if (c.info) parts.push(c.info + " 条提示");
    if (c.ok) parts.push(c.ok + " 项正常");
    if (c.skip) parts.push(c.skip + " 项查不了");
    return parts.join("、");
  }
  function fixText(x) {
    var where = String(x.where || "").trim(), f = String(x.fix || "").trim();
    if (where && f) return where + (/[」）]$/.test(where) ? "→ " : " → ") + f;
    return where || f;
  }

  // ───────── 直达地址、复制（面板是沙箱 iframe，跳不出去：只能复制地址、粘到浏览器地址栏）─────────
  function webBase() {
    // WebUI 的地址（协议 + 主机 + 端口）：依次试 location.ancestorOrigins（Chromium 系）、document.referrer（父页面的地址）、
    // location.origin（插件页跟 WebUI 同一个主机）、location.href；都拿不到 → ""（只复制 # 后面那截）
    if (S.base != null) return S.base;
    var c = [];
    try { var ao = window.location.ancestorOrigins; if (ao && ao.length) c.push(["ancestorOrigins", String(ao[ao.length - 1])]); } catch (e) { /* 没有 */ }
    try { if (document.referrer) c.push(["referrer", String(document.referrer)]); } catch (e) { /* 没有 */ }
    try { c.push(["origin", String(window.location.origin)]); } catch (e) { /* 没有 */ }
    try { c.push(["href", String(window.location.href)]); } catch (e) { /* 没有 */ }
    S.base = "";
    S.baseFrom = "";
    for (var i = 0; i < c.length; i++) {
      var m = /^([a-z][a-z0-9+.\-]*:\/\/[^\/?#]+)/i.exec(c[i][1] || "");
      if (m && !/^(about|blob|data|file):/i.test(m[1])) { S.base = m[1]; S.baseFrom = c[i][0]; break; }
    }
    return S.base;
  }
  function fullUrl(hash) {
    var h = String(hash || "");
    if (h.charAt(0) !== "#") h = "#" + (h.charAt(0) === "/" ? "" : "/") + h;
    var b = webBase();
    return b ? b + "/" + h : h;
  }
  function copyLink(hash, o) {
    o = o || {};
    if (!hash && hash !== 0) return "";
    var u = fullUrl(hash);
    return '<span class="fp-link"><button type="button" class="pri" data-fp-copy="' + esc(u) + '">' + esc(o.label || "复制直达地址") + "</button>" +
      (o.short ? "" : '<span class="fp-url">' + esc(u) + "</span>") + "</span>";
  }
  function selectText(el) {
    try {
      var r = document.createRange();
      r.selectNodeContents(el);
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(r);
      return true;
    } catch (e) { return false; }
  }
  async function doCopy(b) {
    var u = b.getAttribute("data-fp-copy") || "";
    var ok = false, how = "", err = "";
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(u); ok = true; how = "clipboard"; }
      else err = "没有 navigator.clipboard（不是 https / localhost 打开的）";
    } catch (e) { ok = false; err = String((e && e.name ? e.name + "：" : "") + msgOf(e)).slice(0, 160); }
    if (!ok) {
      var ta = null;
      try {
        ta = document.createElement("textarea");
        ta.value = u;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.top = "0";
        ta.style.left = "0";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        ok = !!document.execCommand("copy");
        how = ok ? "execCommand" : "";
      } catch (e) { ok = false; }
      if (ta && ta.parentNode) ta.parentNode.removeChild(ta);
    }
    S.copied = { ok: ok, how: how, url: u, clipboard_err: err };   // 实测用：哪条路成了、剪贴板那条为什么没成
    FishPanel.copied = S.copied;
    var rel = u.charAt(0) === "#";
    if (ok) {
      toast(rel ? "复制好了（只有 # 后面那截）：在浏览器地址栏里，把 WebUI 地址里 # 和后面的字换成它，回车。"
        : "复制好了：粘到浏览器地址栏回车（别在这个面板里打开，会被关在框里）。");
      return;
    }
    var span = b.parentNode && b.parentNode.querySelector(".fp-url");
    if (span) selectText(span);
    toast("这里复制不了：" + (span ? "地址已经选中了，" : "") + "按 Ctrl+C 复制，再粘到浏览器地址栏回车。", true);
  }

  // ───────── 状态 ─────────
  var S = {
    o: null, api: null, st: null, doc: null, spend: null, root: null,
    full: false, fullUntil: 0, freshFull: false, busy: false, asking: false, lastOk: 0, docAt: 0, spendAt: 0,
    tab: "", opened: {}, started: false, timer: null, base: null, baseFrom: "", copied: null
  };
  var $ = function (id) { return document.getElementById(id); };

  function showErr(t) { var e = $("fp-err"); if (e) e.textContent = t || ""; }
  function oops(prefix, e) { showErr((prefix || "") + msgOf(e)); }
  function toast(t, bad, undo) {
    var m = $("fp-msg");
    if (!m) return;
    if (!t) { m.hidden = true; return; }
    m.innerHTML = esc(t) + (undo && typeof undo === "object" && undo.op ? " " + btn("撤销", undo, { cls: "mini" }) : "");
    m.className = "fp-msg" + (bad ? " bad" : "");
    m.hidden = false;
  }

  // ───────── 骨架 ─────────
  function pluginDir(o) {
    if (o.plugin) return String(o.plugin);
    var m = /([A-Za-z0-9_]+)\/?$/.exec(String(o.repo || ""));
    return m ? m[1] : "";
  }
  function skeleton(o) {
    var root = document.createElement("div");
    root.className = "fp";
    root.id = "fp-root";
    var tabs = (o.tabs || []).filter(function (t) { return t && t.key && t.render; });
    var dir = pluginDir(o);
    root.innerHTML =
      '<header class="fp-top"><div><span class="fp-name">鱼力max · ' + esc(o.name || "") + '</span> <span id="fp-ver" class="fp-muted"></span>' +
      '<span id="fp-off" class="fp-off" hidden> · 已停用</span></div>' +
      '<div class="fp-right"><label class="fp-switch" title="打开后 5 分钟自动关"><input type="checkbox" id="fp-full"> 显示完整号码</label>' +
      '<span id="fp-ago" class="fp-muted fp-small">还没读到</span></div></header>' +
      '<div id="fp-fullbar" class="fp-ybar" hidden>正在显示完整号码和群名，截图前记得关（<span id="fp-fullleft"></span> 后自动关）' +
      '<button type="button" id="fp-fulloff">现在关</button></div>' +
      '<div id="fp-banner" class="fp-ybar" hidden></div>' +
      '<div id="fp-cbar" class="fp-ybar" hidden></div>' +
      '<div id="fp-err" class="fp-err" role="alert"></div>' +
      '<div id="fp-msg" class="fp-msg" role="status" hidden></div>' +
      '<div id="fp-ask" class="fp-ask" hidden></div>' +
      '<section id="fp-status" class="fp-status"><div class="fp-line1"><span class="fp-dot"></span><b id="fp-head">正在读……</b></div>' +
      '<div id="fp-line2" class="fp-line2"></div>' +
      '<details id="fp-doc" class="fp-doc"><summary id="fp-docsum">体检明细</summary><div id="fp-docbody" class="fp-docbody">正在读……</div></details>' +
      "</section>" +
      '<nav id="fp-tabs" class="fp-tabs" role="tablist"' + (tabs.length ? "" : " hidden") + ">" +
      '<button type="button" role="tab" data-fp-tab="" class="on">总览</button>' +
      tabs.map(function (t) { return '<button type="button" role="tab" data-fp-tab="' + esc(t.key) + '">' + esc(t.title || t.key) + "</button>"; }).join("") +
      "</nav>" +
      '<section id="fp-sec-" class="fp-sec">' +
      (o.holds ? '<section id="fp-holds" class="fp-holds" hidden></section>' : "") +
      (o.main ? '<div id="fp-mainh" class="fp-mainh" hidden></div><div id="fp-main"></div>' : "") +
      '<div class="fp-folds">' +
      (o.folds || []).map(function (f) {
        return '<details class="fp-fold" data-fold="' + esc(f.key) + '"' + (f.open ? " open" : "") + "><summary></summary>" +
          '<div class="fp-foldbody"></div></details>';
      }).join("") +
      '<details class="fp-fold" data-fold="_spend"><summary>花了多少（细账）</summary><div class="fp-foldbody"></div></details>' +
      (o.debug ? '<details class="fp-fold" data-fold="_debug"><summary>' + esc(o.debug.title || "排查用") +
        '</summary><div class="fp-foldbody"></div></details>' : "") +
      "</div></section>" +
      tabs.map(function (t) { return '<section id="fp-sec-' + esc(t.key) + '" class="fp-sec" hidden></section>'; }).join("") +
      '<footer class="fp-foot"><div>配置：左侧「插件」→「鱼力max · ' + esc(o.name || "") + "」卡片底部的齿轮（插件配置）" +
      (dir ? " " + copyLink("/extension?open_config=" + dir, { short: true }) : "") + " · 常见问题：README「常见问题」</div>" +
      "<div>面板跳不到 WebUI 的别的页：点「复制直达地址」，粘到浏览器地址栏回车</div>" +
      "<div>号码和群名默认打码；面板只给 AstrBot 管理员看</div>" +
      (o.repo ? '<div>仓库：<span class="fp-sel">' + esc(o.repo) + "</span>（复制到浏览器里打开）</div>" : "") +
      "</footer>";
    return root;
  }

  // ───────── 画 ─────────
  function keepOpen(el, fn) {
    // 重画前记下 el 里点开的 <details data-key>，重画后照样开着（只在这一页里记）
    if (!el) return;
    Array.prototype.forEach.call(el.querySelectorAll("details[data-key]"), function (d) { S.opened[d.getAttribute("data-key")] = d.open; });
    try {
      fn();
    } catch (e) {
      el.innerHTML = '<div class="fp-err">这一块画不出来：' + esc(msgOf(e)) + "</div>";
    }
  }
  function call(fn, a, b) {
    try { return fn(a, b); } catch (e) { return undefined; }
  }
  function getv(name, st) {
    var f = S.o[name];
    if (typeof f === "function") return call(f, st, FishPanel);
    return st ? st[name] : undefined;
  }
  function renderTop() {
    var st = S.st || {};
    var v = getv("version", st), a = getv("astrbot", st);
    v = v ? String(v) : "";
    if (v && v.charAt(0) !== "v") v = "v" + v;
    $("fp-ver").textContent = [v, a ? "AstrBot " + a : ""].filter(Boolean).join(" · ");
    $("fp-off").hidden = getv("enabled", st) !== false;
    var b = S.o.banner ? call(S.o.banner, st, FishPanel) : "";
    $("fp-banner").hidden = !b;
    $("fp-banner").textContent = b || "";
    var co = Array.isArray(st.conf_overridden) ? st.conf_overridden : [];
    var cb = $("fp-cbar");
    cb.hidden = !co.length;
    cb.innerHTML = co.map(function (c) {
      return "<div>面板上把「" + esc(c.label || c.key) + "」改成了" + esc(c.want_text) + "，现在配置里是" + esc(c.now_text) +
        "（多半是配置弹窗先开着、后来点了保存，把面板改的盖回去了）" +
        btn("再改成" + c.want_text, { op: "set_conf", key: c.key, value: c.want }, { cls: "mini" }) +
        btn("知道了", { op: "conf_ack", key: c.key }, { cls: "mini" }) + "</div>";
    }).join("");
  }
  function spendBrief() {
    var sp = S.spend;
    if (!sp) return "";
    var b = sp.brief;
    if (!b) {
      var calls = 0, cap = 0;
      (sp.rows || []).forEach(function (r) { calls += Number(r.today) || 0; cap += Number(r.cap) || 0; });
      b = { calls: calls, cap: cap, money: "", off: !(sp.rows || []).length };
    }
    if (b.off && !Number(b.calls)) return "默认不额外调模型";
    return "额外调模型 " + fmt(b.calls || 0) + " / " + (Number(b.cap) ? fmt(b.cap) : "不限") + " 次" + (b.money ? "（约 " + b.money + "）" : "");
  }
  function renderStatus() {
    var doc = S.doc, box = $("fp-status");
    var lv = "skip", head;
    if (doc && doc._err) {
      head = "体检结果拿不到（" + doc._err + "）";
    } else if (!doc) {
      head = "正在体检……";
    } else {
      var c = doc.summary || countItems(doc.items);
      lv = c.error ? "error" : c.warn ? "warn" : "ok";
      head = headlineOf(doc);
    }
    box.className = "fp-status lv-" + lv;
    $("fp-head").textContent = head;
    var bits = [];
    if (S.st && S.o.stats) {
      var got = call(S.o.stats, S.st, FishPanel);
      (got || []).forEach(function (x) { if (x) bits.push(String(x)); });
    }
    var hn = holdRows(S.st).length;
    if (hn) bits.push("临时 " + hn + " 条");
    var sb = spendBrief();
    if (sb) bits.push(sb);
    $("fp-line2").textContent = bits.join(" · ");
    $("fp-line2").hidden = !bits.length;
    var sum = doc && !doc._err ? sumText(doc.summary || countItems(doc.items)) : "";
    $("fp-docsum").textContent = "体检明细" + (sum ? "（" + sum + "）" : "");
    if ($("fp-doc").open) renderDoc();
  }

  // ── 体检项的「去改」（1.3.0）：kind=conf 就地画控件（调 set_conf），kind=link 给复制直达地址 + 点法 ──
  function modelPicker(models, value, o) {
    o = o || {};
    var list = Array.isArray(models) ? models : [];
    var v = value == null ? "" : String(value);
    var opts = ['<option value=""' + (v ? "" : " selected") + ">" + esc(o.empty || "不选（留空：按这一项说明里的默认）") + "</option>"];
    var seen = false;
    list.forEach(function (m) {
      if (!m || !m.id) return;
      var tags = [];
      if (m.image === true) tags.push("能看图"); else if (m.image === false) tags.push("不能看图");
      if (m.tools === true) tags.push("能用工具");
      if (m.image == null && m.tools == null && !m.missing) tags.push("没标能力");
      if (m.chat) tags.push("对话模型，往往最贵");
      if (m.missing) tags.push("现在找不到，要重选");
      if (String(m.id) === v) seen = true;
      opts.push('<option value="' + esc(m.id) + '"' + (String(m.id) === v ? " selected" : "") + ">" +
        esc(m.id + (m.model && m.model !== m.id ? "（" + m.model + "）" : "") + (tags.length ? " · " + tags.join(" · ") : "")) + "</option>");
    });
    if (v && !seen) opts.push('<option value="' + esc(v) + '" selected>' + esc(v + " · 现在找不到，要重选") + "</option>");
    if (!list.length && !v) return '<span class="fp-muted">（读不到模型列表：去配置页选）</span>';
    return '<select class="fp-model"' + (o.key ? ' data-fp-conf-input="' + esc(o.key) + '"' : "") + ">" + opts.join("") + "</select>";
  }
  function groupPick(list, o) {
    o = o || {};
    var v = o.value == null ? (o.all === false ? "" : "*") : String(o.value);
    var opts = [];
    if (o.all !== false) opts.push(["*", "所有群"]);
    (list || []).forEach(function (g) { if (g && g.ref) opts.push([g.ref, (g.show || "群#?") + (g.name ? " " + g.name : "")]); });
    if (o.private) opts.push(["p", "私聊"]);
    return '<select class="' + esc(o.cls || "fp-gpick") + '">' + opts.map(function (x) {
      return '<option value="' + esc(x[0]) + '"' + (x[0] === v ? " selected" : "") + ">" + esc(x[1]) + "</option>";
    }).join("") + "</select>";
  }
  function stepsHtml(g, landed) {
    var st = (g.steps || []).filter(Boolean);
    var out = "";
    if (g.hash) {
      out += "<div>" + copyLink(g.hash) + "</div>";
      if (st.length) out += '<div class="fp-small fp-muted">粘到浏览器地址栏回车，' + esc(landed || "到了以后") + "：</div>";
    } else if (g.nav) {
      out += "<div>" + esc(g.nav) + (st.length ? "，然后：" : "") + "</div>";
    }
    if (st.length) out += '<ol class="fp-steps">' + st.map(function (s) { return "<li>" + esc(s) + "</li>"; }).join("") + "</ol>";
    if (g.hash && g.nav) out += '<div class="fp-small fp-muted">不想复制：' + esc(g.nav) + (st.length ? "，再照上面点" : "") + "。</div>";
    return out;
  }
  function confControl(g) {
    var k = String(g.key || ""), v = g.value, lab = "<b>" + esc(g.label || k) + "</b>", h;
    if (g.type === "bool") {
      h = lab + ' <span class="fp-muted">现在：' + (v === true ? "开" : "关") + "</span>" +
        '<button type="button" class="pri" data-fp-conf="' + esc(k) + '" data-fp-val="' + (v === true ? "false" : "true") + '">' +
        (v === true ? "关掉" : "打开") + "</button>";
    } else if (String(g.special || "").indexOf("select_provider") === 0) {
      var models = S.doc && S.doc.models;
      h = lab + " " + modelPicker(models, v, { key: k }) + (Array.isArray(models) && models.length || v ?
        '<button type="button" class="pri" data-fp-conf="' + esc(k) + '">改成这个</button>' : "");
    } else if (Array.isArray(g.options)) {
      var labels = g.labels || g.options;
      h = lab + ' <select data-fp-conf-input="' + esc(k) + '">' + g.options.map(function (o, i) {
        return '<option value="' + esc(o) + '"' + (o === v ? " selected" : "") + ">" + esc(labels[i] == null ? o : labels[i]) + "</option>";
      }).join("") + '</select><button type="button" class="pri" data-fp-conf="' + esc(k) + '">改</button>';
    } else if (g.type === "int" || g.type === "float") {
      h = lab + ' <input type="number" data-fp-conf-input="' + esc(k) + '" value="' + esc(v == null ? "" : v) + '"' +
        (g.min != null ? ' min="' + esc(g.min) + '"' : "") + (g.max != null ? ' max="' + esc(g.max) + '"' : "") +
        ' step="' + esc(g.step != null ? g.step : g.type === "int" ? 1 : "any") + '" style="width:110px">' +
        '<button type="button" class="pri" data-fp-conf="' + esc(k) + '">改</button>' +
        (g.min != null || g.max != null ? '<span class="fp-small fp-muted">（' + esc(g.min != null ? g.min : "…") + "～" + esc(g.max != null ? g.max : "…") + "）</span>" : "");
    } else {
      h = lab + ' <input type="text" data-fp-conf-input="' + esc(k) + '" value="' + esc(v == null ? "" : v) + '" style="width:200px">' +
        '<button type="button" class="pri" data-fp-conf="' + esc(k) + '">改</button>';
    }
    return '<div class="fp-conf" data-fp-conf-box="' + esc(k) + '"><span class="fp-small fp-muted">在这里直接改：</span>' + h + "</div>";
  }
  function goHtml(x) {
    var g = x && x.go;
    if (!g || typeof g !== "object") return "";
    if (g.kind === "conf") {
      return '<div class="fp-go">' + confControl(g) +
        (g.hash || g.nav ? fold("_go:" + (x.id || g.key), "也可以去配置页改", stepsHtml(g, "会直接弹出本插件的配置")) : "") + "</div>";
    }
    if (g.kind === "link" && (g.hash || g.nav || (g.steps || []).length)) {
      return '<div class="fp-go"><span class="fp-small fp-muted">去改：</span>' + stepsHtml(g) + "</div>";
    }
    return "";
  }
  function itemHtml(x, brief) {
    var lv = levelOf(x);
    var h = '<div class="fp-item ' + esc(lv) + '"><b>' + esc(x.title || "") + "</b>" + (x.first ? '<span class="fp-tag first">新手先做</span>' : "");
    if (x.now) h += '<div><span class="k">现在：</span>' + esc(x.now) + "</div>";
    if (x.why) h += '<div><span class="k">影响：</span>' + esc(x.why) + "</div>";
    if (!brief) {
      if (x.fix) h += '<div><span class="k">怎么改：</span>' + esc(x.fix) + "</div>";
      if (x.where) h += '<div><span class="k">去哪改：</span>' + esc(x.where) + "</div>";
    } else {
      var fx = fixText(x);
      if (fx) h += '<div><span class="k">改：</span>' + esc(fx) + "</div>";
    }
    h += goHtml(x);
    if (x.faq && x.faq.q) {
      h += '<div class="fp-faq">常见问题「' + esc(x.faq.q) + "」" + (x.faq.a ? "：" + esc(x.faq.a) : "") + "</div>";
    }
    return h + "</div>";
  }
  function renderDoc() {
    var body = $("fp-docbody"), doc = S.doc;
    if (!doc) { body.textContent = "正在读……"; return; }
    keepOpen(body, function () {
      if (doc._err) {
        body.innerHTML = '<div class="fp-err">体检结果拿不到：' + esc(doc._err) + "</div>" + recheckRow();
        return;
      }
      var items = doc.items || [];
      var by = { error: [], warn: [], info: [], ok: [], skip: [] };
      items.forEach(function (x) { by[levelOf(x)].push(x); });
      by.info = by.info.filter(function (x) { return x.first; }).concat(by.info.filter(function (x) { return !x.first; }));
      var h = "";
      if (!by.error.length && !by.warn.length) {
        h += '<div class="fp-h">没有要处理的事，也没有建议。</div>';
      }
      if (by.error.length) h += '<div class="fp-h">要处理（' + by.error.length + "）</div>" + by.error.map(function (x) { return itemHtml(x); }).join("");
      if (by.warn.length) h += '<div class="fp-h">建议（' + by.warn.length + "）</div>" + by.warn.map(function (x) { return itemHtml(x); }).join("");
      // 没有要处理、也没有建议（全新安装多半是这样）：提示默认展开，「新手先做」那几条点开体检明细就看得到（12-02 真点一遍时发现要点两下）
      if (by.info.length) h += fold("_doc_info", "提示（" + by.info.length + "）", by.info.map(function (x) { return itemHtml(x, true); }).join(""),
        !by.error.length && !by.warn.length);
      if (by.ok.length) {
        h += fold("_doc_ok", "另有 " + by.ok.length + " 项正常", '<ul class="fp-list">' + by.ok.map(function (x) {
          return "<li>" + esc(x.title || "") + (x.now ? ' <span class="fp-muted">· ' + esc(x.now) + "</span>" : "") + "</li>";
        }).join("") + "</ul>");
      }
      if (by.skip.length) {
        h += fold("_doc_skip", by.skip.length + " 项查不了", '<ul class="fp-list">' + by.skip.map(function (x) {
          return "<li>" + esc(x.title || "") + (x.now ? ' <span class="fp-muted">· ' + esc(x.now) + "</span>" : "") + "</li>";
        }).join("") + "</ul>");
      }
      var pe = doc.peers;
      if (pe && (pe.known || []).length) {
        var inst = pe.installed || [], miss = (pe.known || []).filter(function (n) { return inst.indexOf(n) < 0; });
        h += fold("_doc_peers", "同类插件：认得 " + (pe.known || []).length + " 个，现在装了 " + inst.length + " 个",
          (inst.length ? "<div>装了：" + esc(inst.join("、")) + '<span class="fp-muted">（一起装会怎样、要不要去它哪项关，写在上面对应的那一条里）</span></div>' : "") +
          (miss.length ? '<div class="fp-muted">没装：' + esc(miss.join("、")) + "</div>" : ""));
      }
      body.innerHTML = h + recheckRow();
    });
  }
  function recheckRow() {
    var at = S.doc && S.doc.at ? ago(S.doc.at) + "查的 · " : "";
    return '<div class="fp-small fp-muted" style="margin-top:8px">' + esc(at) + "只读：不调模型、不连外网、不改任何设置 " +
      '<button type="button" id="fp-recheck">重新检查</button></div>';
  }

  // ── 「这一阵」（1.3.0）──
  function holdsOpt() { var h = S.o && S.o.holds; return h && typeof h === "object" ? h : null; }
  function holdRows(st) {
    var h = holdsOpt();
    if (!h || !st) return [];
    var r = typeof h.rows === "function" ? call(h.rows, st, FishPanel) : (st.holds && st.holds.rows);
    return Array.isArray(r) ? r : [];
  }
  function holdScopes(st) {
    var h = holdsOpt();
    if (!h || h.scopes === false) return null;
    var list = typeof h.scopes === "function" ? call(h.scopes, st, FishPanel) : null;
    if (!Array.isArray(list)) {
      list = [{ ref: "*", show: "所有群" }].concat((st.seen || []).filter(function (g) { return g && g.ref; }));
      if (h.private) list.push({ ref: "p", show: "私聊" });
    }
    return list;
  }
  function hourLabel(x) {
    if (x === "morning") return "到明早 8 点";
    var n = Number(x);
    return n < 1 ? Math.round(n * 60) + " 分钟" : n + " 小时";
  }
  function holdButtons(st) {
    var h = holdsOpt();
    var b = h && (typeof h.buttons === "function" ? call(h.buttons, st, FishPanel) : h.buttons);
    return Array.isArray(b) ? b : [];
  }
  function fillSelect(sel, opts, def, empty) {
    // 选项变了才重填，选着的那个照样选着（轮询重画不冲掉）
    if (!sel) return;
    var list = opts.length ? opts : [["", empty || "（没有）"]];
    var sig = JSON.stringify(list);
    if (sel.getAttribute("data-fp-sig") === sig) return;
    var cur = sel.getAttribute("data-fp-sig") ? sel.value : (def == null ? "" : String(def));
    sel.innerHTML = list.map(function (x) {
      return '<option value="' + esc(x[0]) + '"' + (String(x[0]) === cur ? " selected" : "") + ">" + esc(x[1]) + "</option>";
    }).join("");
    if (sel.value !== cur && list.length) sel.value = String(list.some(function (x) { return String(x[0]) === cur; }) ? cur : list[0][0]);
    sel.setAttribute("data-fp-sig", sig);
  }
  function renderHolds() {
    var box = $("fp-holds"), h = holdsOpt();
    if (!box || !h || !S.st) return;
    var st = S.st;
    box.hidden = false;
    var scopes = holdScopes(st), hours = typeof h.hours === "function" ? call(h.hours, st, FishPanel) : h.hours;
    hours = (hours && hours.length) ? hours : HOLD_HOURS;
    var hdef = typeof h.hoursDefault === "function" ? call(h.hoursDefault, st, FishPanel) : h.hoursDefault;
    var built = once(box, '<div class="fp-mainh">' + esc(h.title || "这一阵（临时，到点自己恢复）") + "</div>" +
      (h.help ? help(h.help, { key: "_holds_help" }) : "") +
      '<div class="fp-hbar">' + (scopes ? '<select class="fp-hscope" aria-label="范围"></select>' : "") +
      (h.person ? '<select class="fp-hwho" aria-label="谁"></select>' : "") +
      '<select class="fp-hhours" aria-label="多久">' + hours.map(function (x) {
        return '<option value="' + esc(x) + '">' + esc(hourLabel(x)) + "</option>";
      }).join("") + '</select><span class="fp-hbtns"></span></div>' +
      '<div class="fp-small fp-muted fp-hnote"></div><div class="fp-hlist"></div>');
    if (built && hdef != null) box.querySelector(".fp-hhours").value = String(hdef);
    if (scopes) fillSelect(box.querySelector(".fp-hscope"), scopes.map(function (s) { return [s.ref, (s.show || "") + (s.name ? " " + s.name : "")]; }), h.scope || "*");
    if (h.person) {
      var ppl = (typeof h.person.list === "function" ? call(h.person.list, st, FishPanel) : null) || [];
      var po = ppl.map(function (p) { return [p.ref, (p.show || "") + (p.name ? " · " + p.name : "")]; });
      fillSelect(box.querySelector(".fp-hwho"), po.length ? [["", h.person.placeholder || "选一个人…"]].concat(po) : po, "",
        h.person.empty || "（这次运行还没见过人）");
    }
    var bs = holdButtons(st);
    var bh = bs.map(function (b, i) {
      return b.why ? btn(b.label, null, { why: b.why, cls: b.cls }) :
        '<button type="button"' + (b.cls ? ' class="' + esc(b.cls) + '"' : "") + ' data-fp-hold="' + i + '">' + esc(b.label) + "</button>";
    }).join("");
    var hb = box.querySelector(".fp-hbtns");
    if (hb.getAttribute("data-fp-sig") !== bh) { hb.innerHTML = bh; hb.setAttribute("data-fp-sig", bh); }
    var note = typeof h.note === "function" ? call(h.note, st, FishPanel) : h.note;
    var ne = box.querySelector(".fp-hnote");
    ne.textContent = note || "";
    ne.hidden = !note;
    var rows = holdRows(st);
    box.querySelector(".fp-hlist").innerHTML = rows.length ?
      '<div class="fp-small fp-muted">现在临时生效的：</div><ul class="fp-list">' + rows.map(function (r) {
        return "<li><b>" + esc(r.where || r.show || "") + "</b> " + esc(r.what || "") + " · " + esc(until(r)) + "自己恢复" +
          (r.by ? ' <span class="fp-muted fp-small">· ' + esc(r.by) + "设的</span>" : "") +
          btn("撤销", r.undo || { op: "unhold", id: r.id }, { cls: "mini" }) + "</li>";
      }).join("") + "</ul>" : '<div class="fp-empty">' + esc(h.empty || HOLD_EMPTY) + "</div>";
  }
  async function holdClick(b) {
    var h = holdsOpt(), box = $("fp-holds");
    var spec = holdButtons(S.st)[Number(b.getAttribute("data-fp-hold"))];
    if (!h || !box || !spec) return;
    var sc = box.querySelector(".fp-hscope"), hr = box.querySelector(".fp-hhours"), wh = box.querySelector(".fp-hwho");
    var body = Object.assign({ op: spec.op || "hold", kind: spec.kind }, spec.body || {});
    if (!spec.noScope) body.scope = sc ? sc.value : (body.scope || "*");
    if (spec.who) {
      if (!wh || !wh.value) { toast((h.person && h.person.need) || "先在下拉里选一个人。", true); if (wh) wh.focus(); return; }
      body.who = wh.value;
    }
    if (hr && !spec.noHours) {
      if (hr.value === "morning") body.until = "morning";
      else body.hours = Number(hr.value);
    }
    var scopeText = sc && sc.selectedIndex >= 0 ? sc.options[sc.selectedIndex].text : "所有群";
    var q = typeof spec.ask === "function" ? call(spec.ask, body, scopeText) : spec.ask;
    if (q && !(await ask(q))) { toast("算了：什么都没动。"); return; }
    act(body, b);
  }
  async function confClick(b) {
    var key = b.getAttribute("data-fp-conf") || "", val;
    if (b.hasAttribute("data-fp-val")) {
      val = b.getAttribute("data-fp-val") === "true";
    } else {
      var box = b.closest("[data-fp-conf-box]") || b.parentNode;
      var inp = box && box.querySelector("[data-fp-conf-input]");
      if (!inp) return;
      val = inp.value;
      if (inp.type === "number") {
        if (String(val).trim() === "") { toast("要填一个数。", true); return; }
        val = Number(val);
      }
    }
    await act({ op: "set_conf", key: key, value: val }, b);
  }

  function renderMain() {
    var o = S.o;
    if (!o.main || !S.st) return;
    var t = typeof o.main.title === "function" ? call(o.main.title, S.st, FishPanel) : o.main.title;
    var mh = $("fp-mainh");
    if (mh) { mh.hidden = !t; mh.textContent = t || ""; }
    var el = $("fp-main");
    keepOpen(el, function () { o.main.render(el, S.st, FishPanel); });
  }
  function foldEl(key) { return S.root.querySelector('details[data-fold="' + key + '"]'); }
  function renderFold(f) {
    var d = foldEl(f.key);
    if (!d || !S.st) return;
    var show = !f.when || call(f.when, S.st, FishPanel) !== false;
    d.hidden = !show;
    if (!show) return;
    var t = typeof f.title === "function" ? call(f.title, S.st, FishPanel) : f.title;
    d.querySelector("summary").textContent = t || f.key;
    if (!d.open) return;
    var el = d.querySelector(".fp-foldbody");
    keepOpen(el, function () { f.render(el, S.st, FishPanel); });
  }
  function renderSpend() {
    var d = foldEl("_spend");
    if (!d || !d.open) return;
    var el = d.querySelector(".fp-foldbody"), sp = S.spend;
    if (!sp) { el.textContent = "正在读……"; return; }
    if (sp._err) { el.innerHTML = '<div class="fp-err">花费读不到：' + esc(sp._err) + "</div>"; return; }
    var rows = (sp.rows || []).map(function (r) {
      var use = "<b>" + esc(r.use || "") + "</b>" + (r.model ? '<div class="fp-small fp-muted">' + esc(r.model) + "</div>" : "");
      var ac = String(r.after_cap || "");
      if (ac) use += '<div class="fp-small fp-muted">' + esc(/^到上限以后/.test(ac) ? ac : "到上限以后：" + ac) + "</div>";
      if (r.where) use += '<div class="fp-small fp-muted">去哪改：' + esc(r.where) + "</div>";
      var today = esc(r.today_text != null ? r.today_text : fmt(r.today || 0) + (r.cap != null ? " / " + fmt(r.cap) : ""));
      if (r.paused) today += '<div class="fp-small">（连续失败，暂停到 ' + esc(r.paused) + "）</div>";
      return [{ html: use }, { html: today }, r.tokens_text != null ? r.tokens_text : fmt(r.tokens || 0),
        r.d7_text != null ? r.d7_text : fmt(r.d7 || 0) + " 次"];
    });
    if (sp.money) rows.push([{ html: "<b>合计</b>" }, "", sp.money, ""]);
    el.innerHTML = '<div class="fp-small fp-muted">' + esc(SPEND_NOTE) + "</div>" +
      (sp.note ? "<div>" + esc(sp.note) + "</div>" : "") +
      table(["用途", "今天 次数 / 上限", "今天 token", "近 7 天次数"], rows, { empty: "这个插件不额外调模型。", num: [1, 2, 3] }) +
      (sp.notes || []).map(function (x) { return '<div class="fp-small fp-muted">' + esc(x) + "</div>"; }).join("");
  }
  function renderDebug() {
    var o = S.o, d = foldEl("_debug");
    if (!o.debug || !d || !d.open) return;
    var el = d.querySelector(".fp-foldbody");
    var ex = o.debug.export;
    once(el, '<div class="fp-dbg"></div>' + (ex ? '<div style="margin-top:6px"><button type="button" id="fp-export">' +
      esc(ex.label || "导出排障信息") + '</button> <span class="fp-small fp-muted">（打过码）</span></div>' : ""));
    var inner = el.querySelector(".fp-dbg");
    keepOpen(inner, function () { if (o.debug.render && S.st) o.debug.render(inner, S.st, FishPanel); });
  }
  function renderTabs() {
    var tabs = S.o.tabs || [];
    Array.prototype.forEach.call(S.root.querySelectorAll("[data-fp-tab]"), function (b) {
      var on = b.getAttribute("data-fp-tab") === S.tab;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    $("fp-sec-").hidden = S.tab !== "";
    tabs.forEach(function (t) {
      var el = $("fp-sec-" + t.key);
      if (!el) return;
      el.hidden = S.tab !== t.key;
      if (!el.hidden && S.st) keepOpen(el, function () { t.render(el, S.st, FishPanel); });
    });
  }
  function render() {
    if (!S.root) return;
    renderTop();
    renderStatus();
    if (S.tab === "") {
      try { renderHolds(); } catch (e) { var hb = $("fp-holds"); if (hb) hb.innerHTML = '<div class="fp-err">「这一阵」画不出来：' + esc(msgOf(e)) + "</div>"; }
      renderMain();
      (S.o.folds || []).forEach(renderFold);
      renderSpend();
      renderDebug();
    }
    renderTabs();
  }

  // ───────── 读接口 ─────────
  async function loadState(extra) {
    var params = Object.assign({}, S.full ? { full: 1 } : {}, S.full && S.freshFull ? { fresh: 1 } : {}, extra || {});
    S.freshFull = false;
    var d = await S.api.apiGet("state", params);
    if (!d || typeof d !== "object") throw new Error("插件回的东西看不懂");
    S.st = d;
    FishPanel.st = d;
    S.lastOk = Date.now();
    showErr("");
    if (S.o.onState) call(S.o.onState, d, FishPanel);
    return d;
  }
  async function loadDoctor(refresh) {
    try {
      S.doc = await S.api.apiGet("doctor", refresh ? { refresh: 1 } : {});
      if (!S.doc || typeof S.doc !== "object") S.doc = { _err: "回的东西看不懂" };
    } catch (e) {
      S.doc = { _err: msgOf(e) };
    }
    FishPanel.doc = S.doc;
    S.docAt = Date.now();
  }
  async function loadSpend() {
    try {
      S.spend = await S.api.apiGet("spend", {});
      if (!S.spend || typeof S.spend !== "object") S.spend = { _err: "回的东西看不懂" };
    } catch (e) {
      S.spend = { _err: msgOf(e) };
    }
    FishPanel.spend = S.spend;
    S.spendAt = Date.now();
  }
  function editing() {
    var a = document.activeElement;
    if (!a || !S.root || !S.root.contains(a) || a.id === "fp-full") return false;
    var t = (a.tagName || "").toUpperCase();
    if (t === "TEXTAREA" || t === "SELECT") return true;
    return t === "INPUT" && /^(text|search|number|email|url|tel|password|)$/i.test(a.type || "");
  }
  async function tick(force) {
    if (!S.api) return;
    if (!force && (S.busy || S.asking || document.visibilityState === "hidden" || editing())) return;
    var jobs = [loadState().catch(function (e) { oops("读不到插件状态：", e); })];
    if (force || Date.now() - S.docAt > SLOW_MS) jobs.push(loadDoctor(false));
    if (force || Date.now() - S.spendAt > SLOW_MS) jobs.push(loadSpend());
    await Promise.all(jobs);
    render();
  }
  async function reload() {
    try { await loadState(); } catch (e) { oops("读不到插件状态：", e); }
    render();
  }
  async function recheck() {
    var b = $("fp-recheck");
    if (b) b.disabled = true;
    await loadDoctor(true);
    renderStatus();
    renderDoc();
  }

  // ───────── 确认框、按钮 ─────────
  function ask(q) {
    q = q || {};
    return new Promise(function (resolve) {
      var box = $("fp-ask");
      if (!box) { resolve(false); return; }
      var secLeft = Number(q.sec || 0), timer = null;
      S.asking = true;
      box.innerHTML = "<div><b>" + esc(q.title || "确定吗？") + "</b></div>" +
        ((q.lines || []).length ? "<ul>" + q.lines.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul>" : "") +
        '<div><button type="button" class="danger" id="fp-ask-ok">' + esc(q.ok || "确定") + '</button>' +
        '<button type="button" id="fp-ask-no">' + esc(q.cancel || "算了") + '</button> <span id="fp-ask-left" class="fp-small fp-muted"></span></div>';
      box.hidden = false;
      function done(v) {
        if (timer) clearInterval(timer);
        box.hidden = true;
        box.innerHTML = "";
        S.asking = false;
        document.removeEventListener("keydown", key);
        resolve(v);
      }
      function key(ev) { if (ev.key === "Escape") done(false); }
      function show() { var l = $("fp-ask-left"); if (l && secLeft) l.textContent = "确认码 " + secLeft + " 秒内有效"; }
      $("fp-ask-ok").onclick = function () { done(true); };
      $("fp-ask-no").onclick = function () { done(false); };
      document.addEventListener("keydown", key);
      if (secLeft) {
        show();
        timer = setInterval(function () {
          secLeft -= 1;
          if (secLeft <= 0) {
            clearInterval(timer);
            timer = null;
            var ok = $("fp-ask-ok"), l = $("fp-ask-left");
            if (ok) ok.disabled = true;
            if (l) l.textContent = "确认码过期了：点「算了」，再点一次按钮。";
          } else show();
        }, 1000);
      }
      try { box.scrollIntoView({ block: "nearest" }); } catch (e) { /* 老浏览器 */ }
      $("fp-ask-no").focus();
    });
  }
  function challenge(d) {
    // 后端要确认码（统一做法一.4：预览 + 60 秒确认码）的几种写法 → {code, title, lines, sec, field}；不要 → null
    if (!d || typeof d !== "object") return null;
    var c = d.confirm;
    if (c && typeof c === "object") {
      var code = c.code != null ? c.code : c.token;
      if (code == null) return null;
      return { code: code, title: c.title || c.text || c.what || d.what || "确定吗？", lines: c.lines || [],
        sec: Number(c.sec || c.expires_in || c.ttl || 60), field: c.field || S.o.confirmField || "confirm", ok: c.ok };
    }
    if (typeof c === "string" && c) {
      return { code: c, title: d.what || d.msg || "确定吗？", lines: d.lines || [], sec: Number(d.expires || 60),
        field: S.o.confirmField || "confirm" };
    }
    if (d.need_confirm) {
      return { code: true, title: d.what || d.msg || "确定吗？", lines: d.lines || [], sec: 0, field: S.o.confirmField || "confirm" };
    }
    return null;
  }
  function applied(d) {
    var next = null;
    if (S.o.isState && call(S.o.isState, d, FishPanel)) next = d;
    else if (d && d.state && typeof d.state === "object") next = d.state;
    if (next) {
      S.st = next;
      FishPanel.st = next;
      S.lastOk = Date.now();
      if (S.o.onState) call(S.o.onState, next, FishPanel);
      render();
      return Promise.resolve();
    }
    return reload();
  }
  async function act(body, el) {
    if (!S.api || S.busy) return null;
    S.busy = true;
    if (el) el.disabled = true;
    var d = null;
    try {
      d = await S.api.apiPost("action", Object.assign({}, body, S.full ? { full: 1 } : {}));
      var ch = challenge(d);
      if (ch) {
        S.busy = false;
        var ok = await ask({ title: ch.title, lines: ch.lines, ok: ch.ok, sec: ch.sec });
        if (!ok) { toast("算了：什么都没动。"); return d; }
        S.busy = true;
        var b2 = Object.assign({}, body, S.full ? { full: 1 } : {});
        b2[ch.field] = ch.code;
        d = await S.api.apiPost("action", b2);
      }
      toast((d && d.msg) || "好了。", false, d && d.undo);
      showErr("");
      if (body && (body.op === "set_conf" || body.op === "conf_ack")) await loadDoctor(false);
      await applied(d);
    } catch (e) {
      toast("没成：" + msgOf(e), true);
      try { await loadState(); render(); } catch (e2) { /* 页面过期了（插件重启过）：上面那句已经说了 */ }
    } finally {
      S.busy = false;
      if (el) el.disabled = false;
    }
    return d;
  }
  async function onClick(ev) {
    var t = ev.target;
    if (!t || !t.closest) return;
    if (S.o.onClick && call(S.o.onClick, ev, FishPanel) === true) return;
    var tb = t.closest("[data-fp-tab]");
    if (tb) { S.tab = tb.getAttribute("data-fp-tab") || ""; render(); return; }
    if (t.closest("#fp-fulloff")) { setFull(false); return; }
    if (t.closest("#fp-recheck")) { recheck(); return; }
    if (t.closest("#fp-export")) { doExport(t.closest("#fp-export")); return; }
    var wb = t.closest("[data-fp-why]");
    if (wb) { toast(wb.getAttribute("data-fp-why") || "现在点不了。"); return; }
    var cp = t.closest("[data-fp-copy]");
    if (cp) { doCopy(cp); return; }
    var mo = t.closest("[data-fp-more]");
    if (mo) {
      var k = mo.getAttribute("data-fp-more"), tr = S.root.querySelector('tr[data-fp-morerow="' + k.replace(/["\\]/g, "") + '"]');
      if (tr) { tr.hidden = !tr.hidden; S.opened[k] = !tr.hidden; mo.textContent = tr.hidden ? "详情 ▸" : "收起 ▾"; }
      return;
    }
    var hb = t.closest("[data-fp-hold]");
    if (hb && !hb.disabled) { holdClick(hb); return; }
    var cb = t.closest("[data-fp-conf]");
    if (cb && !cb.disabled) { confClick(cb); return; }
    var b = t.closest("button[data-fp-act]");
    if (!b || b.disabled) return;
    var body = {}, q = null;
    try { body = JSON.parse(b.getAttribute("data-fp-act") || "{}"); } catch (e) { return; }
    try { q = b.hasAttribute("data-fp-ask") ? JSON.parse(b.getAttribute("data-fp-ask")) : null; } catch (e) { q = null; }
    if (q && !(await ask(q))) { toast("算了：什么都没动。"); return; }
    act(body, b);
  }
  async function doExport(b) {
    var ex = S.o.debug && S.o.debug.export;
    if (!ex || !S.api) return;
    if (b) b.disabled = true;
    try {
      await S.api.download(ex.endpoint || "export", ex.params || {}, ex.filename || "export.json");
      toast("导出了（打过码）。");
    } catch (e) {
      toast("没导出来：" + msgOf(e), true);
    } finally {
      if (b) b.disabled = false;
    }
  }

  // ───────── 「显示完整号码」、每秒那几样 ─────────
  async function setFull(on) {
    S.full = !!on;
    S.freshFull = S.full;
    $("fp-full").checked = S.full;
    $("fp-fullbar").hidden = !S.full;
    S.fullUntil = S.full ? Date.now() + FULL_SEC * 1000 : 0;
    FishPanel.full = S.full;
    everySecond();
    if (!S.api) return;
    try { await loadState(); } catch (e) { oops("读不到插件状态：", e); }
    render();
  }
  function everySecond() {
    var a = $("fp-ago");
    if (a) a.textContent = S.lastOk ? Math.max(0, Math.floor((Date.now() - S.lastOk) / 1000)) + " 秒前更新" : "还没读到";
    if (S.full) {
      var ms = S.fullUntil - Date.now();
      if (ms <= 0) { setFull(false); return; }
      $("fp-fullleft").textContent = Math.floor(ms / 60000) + ":" + ("0" + Math.floor((ms % 60000) / 1000)).slice(-2);
    }
  }

  // ───────── 开始 ─────────
  async function start() {
    if (S.started) return;
    S.started = true;
    var o = S.o;
    if (!document.getElementById("fp-style")) {
      var style = document.createElement("style");
      style.id = "fp-style";
      style.textContent = CSS;
      (document.head || document.documentElement).appendChild(style);
    }
    S.root = skeleton(o);
    (o.root ? (typeof o.root === "string" ? document.querySelector(o.root) : o.root) : document.body).appendChild(S.root);
    document.addEventListener("click", function (ev) { onClick(ev); });
    $("fp-full").addEventListener("change", function () { setFull($("fp-full").checked); });
    S.root.addEventListener("toggle", function (ev) {
      var d = ev.target;
      if (!d || d.tagName !== "DETAILS") return;
      if (d.hasAttribute("data-key")) { S.opened[d.getAttribute("data-key")] = d.open; return; }
      if (!d.open) return;
      if (d.id === "fp-doc") { renderDoc(); return; }
      var k = d.getAttribute("data-fold");
      if (k === "_spend") renderSpend();
      else if (k === "_debug") renderDebug();
      else (o.folds || []).forEach(function (f) { if (f.key === k) renderFold(f); });
    }, true);
    document.addEventListener("visibilitychange", function () { if (document.visibilityState === "visible") tick(); });
    for (var i = 0; i < 50 && !window.AstrBotPluginView && !window.AstrBotPluginPage; i++) await sleep(100);   // 等桥最多 5 秒
    S.api = window.AstrBotPluginView || window.AstrBotPluginPage || null;
    FishPanel.api = S.api;
    if (!S.api) {
      showErr("这个页面要在 AstrBot 的插件页面里打开。");
      $("fp-head").textContent = "读不到插件状态";
      return;
    }
    try { await Promise.race([S.api.ready(), sleep(5000)]); } catch (e) { /* 拿不到主题也照样读 */ }
    await Promise.all([
      loadState(o.openParams || {}).catch(function (e) { oops("读不到插件状态：", e); }),
      loadDoctor(false),
      loadSpend()
    ]);
    render();
    var poll = Math.min(20, Math.max(10, Number(o.poll) || 15));
    S.timer = setInterval(tick, poll * 1000);
    setInterval(everySecond, 1000);
  }

  function mount(opts) {
    if (S.o) return FishPanel;   // 一页只挂一次
    S.o = opts || {};
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
    else start();
    return FishPanel;
  }

  var FishPanel = {
    version: SHELL_VERSION,
    mount: mount,
    st: null, doc: null, spend: null, full: false, api: null, copied: null,
    esc: esc, fmt: fmt, ago: ago, left: left, until: until, table: table, fold: fold, btn: btn, menu: menu, help: help, once: once,
    who: who, group: group, copyLink: copyLink, modelPicker: modelPicker, groupPick: groupPick,
    act: act, ask: ask, toast: toast, oops: oops, reload: reload, recheck: recheck,
    levelOf: levelOf, headline: headlineOf,
    where: function () { return { base: webBase(), from: S.baseFrom }; }
  };
  window.FishPanel = FishPanel;
})();
