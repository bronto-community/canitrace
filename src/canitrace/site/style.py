"""The site's one stylesheet, inlined in every page (ADR-0014, ADR-0027).

The design tokens are generic (``--bg``, ``--surface``, ``--fg``, ``--muted``, ``--accent``,
``--chip``, ``--ring-base``, ``--ring-gain``, ``--ring-track``): dark by default, light under
``prefers-color-scheme: light``. The before-and-after illustration keeps its own dark tokens in
both schemes. Fonts are the vendored Radio Canada Big and Geist Mono (SIL OFL 1.1), served from
the site itself; ``style`` points their URLs at the page's depth.
"""

# ruff: noqa: E501 (CSS)

FONTS = (
    ("Radio Canada Big", "RadioCanadaBig-wght.woff2", "400 700"),
    ("Geist Mono", "GeistMono-wght.woff2", "100 900"),
)

CSS = r"""
:root{
--sans:"Radio Canada Big","Avenir Next","Segoe UI Variable Display","Segoe UI",system-ui,sans-serif;
--mono:"Geist Mono",ui-monospace,"SF Mono",Menlo,Consolas,monospace;
--bg:#141411;--bg-glow:#1e1e1a;--surface:#1d1d19;--surface-2:#24241f;--line:#2c2c27;
--fg:#f7f6f1;--muted:#afa896;--faint:#8c8676;--accent:#f8b93c;--on-accent:#151514;
--chip:#efece4;--on-chip:#151514;--ring-base:#8c8676;--ring-gain:#f8b93c;--ring-track:#2c2c27;
--note-bg:#2a2414;--note-line:#6b5420;--shadow:0 0 0 1px var(--line);
--c-span:#14b8a6;--c-call:#60a5fa;--c-usage:#f8b93c;--c-error:#f87171;--c-metric:#22d3ee;--c-content:#a78bfa;
--ok:#4ade80;--bad:#f87171;--warn:#fbbf24;--na:#8c8676;--err:#a78bfa;--flaky:#fb923c;
--band:#1b1a16;--container:75rem;--gutter:clamp(1rem,4vw,2.5rem);--measure:44rem;
color-scheme:dark}
@media (prefers-color-scheme:light){:root{
--bg:#f8f7f3;--bg-glow:#f8f7f3;--surface:#ffffff;--surface-2:#f4f3ef;--line:#e2decc;
--fg:#151513;--muted:#5b5b59;--faint:#787878;--accent:#b7791f;--on-accent:#ffffff;
--chip:#f1efe7;--on-chip:#2c2e25;--ring-base:#6b6a63;--ring-gain:#b7791f;--ring-track:#ece9df;
--note-bg:#fff6d6;--note-line:#e8c873;--band:#efece3;
--ok:#15803d;--bad:#dc2626;--warn:#b45309;--na:#787878;--err:#7c3aed;--flaky:#c2410c;
--c-span:#0f766e;--c-call:#2563eb;--c-usage:#b7791f;--c-error:#dc2626;--c-metric:#0e7490;--c-content:#7c3aed;
--shadow:0 0 0 1.5px #3d37290d,0 2px 4px #3d37290a,0 4px 12px -2px #3d37290f,0 12px 28px -12px #3d372914;
color-scheme:light}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;background:var(--bg)}
body{margin:0;min-height:100vh;color:var(--fg);font:17px/1.55 var(--sans);letter-spacing:-.005em;
background:radial-gradient(ellipse 80% 50% at 50% 0%,var(--bg-glow) 0%,var(--bg) 70%) no-repeat;
-webkit-font-smoothing:antialiased}
a{color:inherit;text-decoration-color:var(--faint);text-underline-offset:.2em}
a:hover{text-decoration-color:var(--accent)}
:focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:6px}
.wrap{max-width:calc(var(--container) + 2*var(--gutter));margin:0 auto;padding:0 var(--gutter)}
.measure{max-width:var(--measure)}
.i{width:1.05em;height:1.05em;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;vertical-align:-.17em}
.tile{display:inline-flex;align-items:center;justify-content:center;width:2.4rem;height:2.4rem;flex:none;border-radius:12px;background:var(--surface-2);color:var(--fg)}
.tile .i{width:1.25rem;height:1.25rem}
.ic-span{color:var(--c-span)}.ic-call{color:var(--c-call)}.ic-usage{color:var(--c-usage)}.ic-error{color:var(--c-error)}.ic-metric{color:var(--c-metric)}.ic-content{color:var(--c-content)}
.top{display:flex;justify-content:space-between;align-items:center;padding:1.4rem 0}
.brand{font-weight:700;font-size:1.15rem;letter-spacing:-.04em;text-decoration:none}
.top nav{display:flex;gap:1.5rem;font-size:.95rem;color:var(--muted)}
.top nav a{text-decoration:none}.top nav a:hover{color:var(--fg)}
.label{font:500 .75rem/1.2 var(--mono);text-transform:uppercase;letter-spacing:.12em;color:var(--muted)}
.label.accent{color:var(--accent)}
h1{font-weight:700;letter-spacing:-.045em;line-height:1.02;margin:0}
h2{font-weight:650;letter-spacing:-.03em;line-height:1.1;font-size:1.9rem;margin:0 0 .6rem}
h3{font-weight:600;letter-spacing:-.02em;font-size:1.15rem;margin:0 0 .4rem}
.muted{color:var(--muted)}
code,pre,kbd{font-family:var(--mono);font-size:.84em}
:not(pre)>code{background:var(--surface-2);padding:.08rem .35rem;border-radius:6px}
pre{background:var(--surface);box-shadow:var(--shadow);border-radius:12px;padding:1rem 1.15rem;
overflow-x:auto;margin:.6rem 0;line-height:1.6}
/* start page */
.intro{padding:3.2rem 0 2rem}
.intro h1{font-size:clamp(2.4rem,6vw,4.2rem);margin:.9rem 0 1rem}
.intro p{font-size:1.15rem;color:var(--muted);margin:0}
.tools{display:flex;flex-wrap:wrap;gap:.8rem;align-items:center;margin:0 0 1rem;padding:.5rem;
border-radius:20px;background:var(--surface);box-shadow:var(--shadow)}
.search{flex:1 1 20rem;display:none;position:relative}
.js .search{display:block}
.search .i{position:absolute;left:1rem;top:50%;transform:translateY(-50%);color:var(--faint)}
.search input{width:100%;height:3.1rem;font:inherit;font-size:1.05rem;color:var(--fg);background:var(--bg);
border:0;box-shadow:inset 0 0 0 1px var(--line);border-radius:14px;padding:0 1rem 0 2.8rem}
.search input:focus{outline:2px solid var(--accent);outline-offset:0}
.search input::placeholder{color:var(--faint)}
.filter{display:flex;gap:.5rem;flex-wrap:wrap;border:0;margin:0;padding:0}
.filter legend{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}
.filter input{position:absolute;opacity:0;pointer-events:none}
.filter label{cursor:pointer;font-size:.95rem;font-weight:500;height:3.1rem;padding:0 1.1rem;border-radius:14px;
color:var(--muted);display:inline-flex;align-items:center;gap:.5rem}
.filter label:hover{color:var(--fg)}
.filter input:checked+label{background:var(--chip);color:var(--on-chip)}
.filter input:focus-visible+label{outline:2px solid var(--accent);outline-offset:3px}
.key{display:flex;flex-wrap:wrap;gap:.4rem 1.3rem;align-items:center;font-size:.85rem;color:var(--muted);
margin:0 0 1.6rem}
.sw{display:inline-block;width:.8rem;height:.8rem;border-radius:3px;margin-right:.45rem;vertical-align:-.08rem}
.sw.base{background:var(--ring-base)}.sw.gain{background:var(--ring-gain)}.sw.track{background:var(--ring-track)}
.grid{list-style:none;margin:0;padding:0;display:grid;gap:1rem;
grid-template-columns:repeat(auto-fill,minmax(16.5rem,1fr))}
.card{display:flex;align-items:center;justify-content:space-between;gap:1rem;min-height:7.6rem;
padding:1.15rem 1.15rem 1.15rem 1.35rem;border-radius:20px;background:var(--surface);box-shadow:var(--shadow);
text-decoration:none;color:inherit;transition:transform .25s cubic-bezier(.2,.8,.2,1),box-shadow .25s}
a.card:hover{transform:translateY(-2px);box-shadow:var(--shadow),0 0 0 1.5px var(--accent)}
.card .what{display:flex;flex-direction:column;gap:.45rem;min-width:0}
.card .name{font-size:1.25rem;font-weight:650;letter-spacing:-.03em;line-height:1.12}
.meta{display:flex;flex-wrap:wrap;gap:.3rem .9rem}
.meta .label{display:inline-flex;align-items:center;gap:.4rem}
html{overflow-x:clip}
/* hero: before/after, always on its own dark, glowing panel */
.hero-band{--bg:#121210;--surface:#1f1e19;--surface-2:#26251f;--line:#3a382f;--fg:#f7f6f1;--muted:#bdb6a3;--faint:#948d7c;
--accent:#f8b93c;--on-accent:#151514;--ring-base:#948d7c;--ring-gain:#f8b93c;--ring-track:#34332c;
--c-span:#2dd4bf;--c-call:#60a5fa;--c-content:#a78bfa;--shadow:0 0 0 1px var(--line);color-scheme:dark;
position:relative;color:var(--fg);margin:0 0 2.8rem;padding:clamp(1.3rem,3vw,2.4rem);border-radius:28px;overflow:hidden;
background:radial-gradient(60% 90% at 100% 0%,#f8b93c33 0%,transparent 62%),radial-gradient(55% 80% at 0% 100%,#2dd4bf17 0%,transparent 60%),
linear-gradient(180deg,#1d1c17 0%,#121210 100%);
box-shadow:0 0 0 1px #f8b93c38,0 40px 90px -40px #f8b93c55}
.hero-band h2{font-size:clamp(1.5rem,2.6vw,2.1rem);margin:.8rem 0 1.6rem;max-width:var(--measure)}
.tag{display:inline-flex;align-items:center;gap:.45rem;padding:.38rem .7rem;border-radius:999px;font:500 .72rem/1 var(--mono);
text-transform:uppercase;letter-spacing:.1em;color:var(--muted);background:#ffffff0a;box-shadow:inset 0 0 0 1px #ffffff1c;align-self:flex-start}
.tag .i{width:.95rem;height:.95rem}
.tag.accent{color:var(--accent);background:#f8b93c14;box-shadow:inset 0 0 0 1px #f8b93c55}
.story{margin:0;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr) minmax(0,1fr);gap:2rem;align-items:stretch}
.story .pane{position:relative;display:flex;flex-direction:column;gap:.8rem;min-width:0}
.story .pane:not(.after)::after{content:"";position:absolute;right:-1.3rem;top:58%;width:.6rem;height:.6rem;
border-top:2px solid var(--accent);border-right:2px solid var(--accent);opacity:.7;transform:translate(0,-50%) rotate(45deg)}
.hb-cap{margin:1.6rem 0 0;font-size:.98rem;color:var(--muted)}
.app{flex:1;border-radius:18px;padding:1rem 1.1rem;display:flex;flex-direction:column;justify-content:center}
.before .app{background:#ffffff05;box-shadow:inset 0 0 0 1px var(--line)}
.before .app .head{color:var(--muted)}
.after .app{background:linear-gradient(180deg,#f8b93c1c,#f8b93c06);box-shadow:inset 0 0 0 1px #f8b93c70,0 0 50px -14px #f8b93c80}
.app .head{display:flex;align-items:center;gap:.55rem;margin-bottom:.8rem}
.app .head b{font-weight:650;letter-spacing:-.02em}
.app .mini{margin-left:auto;line-height:0}
.app ul{list-style:none;margin:0;padding:0;display:grid;gap:.6rem}
.sig{display:grid;grid-template-columns:auto 4.2rem 1fr 2.6rem;align-items:center;gap:.6rem;font-size:.9rem}
.sig .st{font:500 .7rem/1 var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--faint);text-align:right}
.wire{display:block;height:2px;border-radius:2px}
.before .sig{color:var(--faint)}
.before .wire{background:repeating-linear-gradient(90deg,var(--line) 0 6px,transparent 6px 11px)}
.after .s-span .i{color:var(--c-span)}.after .s-metric .i{color:var(--c-call)}.after .s-logs .i{color:var(--c-content)}
.after .sig .st{color:var(--accent)}
.after .wire{height:3px;background:linear-gradient(90deg,#f8b93ca0 0 35%,#ffd98a 50%,#f8b93ca0 65% 100%);background-size:200% 100%;
box-shadow:0 0 10px #f8b93c90}
.term{flex:1;border-radius:18px;background:#0c0c0a;box-shadow:inset 0 0 0 1px var(--line),0 18px 40px -18px #000;
display:flex;flex-direction:column;overflow:hidden}
.term .bar{display:flex;align-items:center;gap:.6rem;padding:.6rem .9rem;font:500 .72rem/1 var(--mono);
text-transform:uppercase;letter-spacing:.1em;color:var(--faint);border-bottom:1px solid var(--line)}
.dots{display:inline-flex;gap:.3rem}.dots i{width:.55rem;height:.55rem;border-radius:50%;background:var(--line)}
.term .prompt{display:flex;gap:.6rem;margin:.9rem .9rem .7rem;padding:.85rem 1rem;border-radius:12px;background:#ffffff08;
box-shadow:inset 0 0 0 1px #f8b93c66,0 0 0 4px #f8b93c12;font-size:.9rem;line-height:1.6;white-space:pre-wrap;overflow:visible}
.term .prompt code{font-size:inherit;color:var(--fg);overflow-wrap:anywhere;min-width:0;user-select:all;-webkit-user-select:all}
.term .prompt code::after{content:"";display:inline-block;width:.5em;height:1.05em;margin-left:.2em;vertical-align:-.2em;background:var(--accent);opacity:.85}
.term .p{color:var(--accent)}
.send{display:flex;align-items:center;justify-content:space-between;gap:.8rem;flex-wrap:wrap;margin:auto .9rem .9rem}
.send .hint{font-size:.82rem;color:var(--faint)}
.copy{display:inline-flex;align-items:center;gap:.45rem;font:600 .9rem/1 var(--sans);color:var(--on-accent);background:var(--accent);
border:0;border-radius:10px;padding:.6rem .95rem;cursor:pointer;box-shadow:0 6px 20px -6px #f8b93c99}
.copy[hidden]{display:none}
.copy:hover{background:#ffc95e}
.copy:focus-visible{outline:2px solid var(--fg);outline-offset:3px}
.copy .i{width:1rem;height:1rem}
.copy .i:nth-child(2),.copy.ok .i:first-child{display:none}
.copy.ok .i:nth-child(2){display:inline}
.story .via{display:flex;gap:.5rem;align-items:flex-start;margin:0;font-size:.85rem;color:var(--muted);line-height:1.45}
.story .via .i{margin-top:.1rem;color:var(--accent)}
@keyframes blink{50%{opacity:0}}
@keyframes lit{from{opacity:.15;filter:saturate(0)}to{opacity:1;filter:none}}
@keyframes flow{from{background-position:100% 0}to{background-position:-100% 0}}
@keyframes glow{from{box-shadow:inset 0 0 0 1px var(--line)}}
@media (prefers-reduced-motion:no-preference){
.term .prompt code{animation:lit .8s ease-out .7s both}
.term .prompt code::after{animation:blink 1.1s step-end infinite}
.after .app{animation:glow 1s ease-out 2s both}
.after .sig{animation:lit .7s ease-out both;animation-delay:calc(2.1s + var(--k)*.25s)}
.after .mini .gain{animation:lit .9s ease-out 2.9s both}
.after .wire{animation:flow 4.5s linear calc(2.8s + var(--k)*.4s) infinite}
.after .tag{animation:lit .7s ease-out 2s both}}
@media (max-width:52rem){.story{grid-template-columns:minmax(0,1fr);gap:2.2rem}
.story .pane:not(.after)::after{right:auto;left:50%;top:auto;bottom:-1.5rem;transform:translate(-50%,0) rotate(135deg)}}
/* how it works: full-bleed band, numbered steps on one line */
.band{margin:4rem calc(50% - 50vw) 0;padding:3.6rem calc(50vw - 50%) 4rem;border-block:1px solid var(--line);
background:radial-gradient(50% 120% at 0% 0%,color-mix(in srgb,var(--accent) 9%,transparent),transparent 70%),var(--band)}
.how h2{margin:0 0 .4rem}.how>p{margin:0;color:var(--muted)}
.line-steps{list-style:none;margin:2.2rem 0 0;padding:0;display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:1.5rem;counter-reset:n}
.line-steps li{position:relative;counter-increment:n;display:flex;flex-direction:column;gap:.4rem}
.line-steps li::before{content:counter(n);display:inline-flex;align-items:center;justify-content:center;width:2.4rem;height:2.4rem;
border-radius:999px;font:600 .9rem/1 var(--mono);color:var(--accent);background:var(--band);box-shadow:inset 0 0 0 2px var(--accent);
margin-bottom:.6rem;position:relative;z-index:1}
.line-steps li:not(:last-child)::after{content:"";position:absolute;top:1.15rem;left:2.4rem;right:-1.5rem;height:2px;
background:linear-gradient(90deg,var(--accent),color-mix(in srgb,var(--accent) 30%,transparent))}
.line-steps b{display:flex;align-items:center;gap:.5rem;font-size:1.05rem;font-weight:650;letter-spacing:-.02em}
.line-steps b .i,.line-steps b .donut{color:var(--accent);flex:none}
.line-steps .t{font-size:.9rem;color:var(--muted);line-height:1.45}
@media (max-width:52rem){.line-steps{grid-template-columns:1fr;gap:1.5rem}
.line-steps li{padding-left:3.4rem;min-height:2.4rem}
.line-steps li::before{position:absolute;left:0;top:-.3rem;margin:0}
.line-steps li:not(:last-child)::after{left:1.15rem;right:auto;top:2.1rem;bottom:-1.6rem;width:2px;height:auto;
background:linear-gradient(180deg,var(--accent),color-mix(in srgb,var(--accent) 30%,transparent))}}
.empty{color:var(--muted);padding:2rem 0;display:none}
.grid>li[hidden]{display:none}
.donut{flex:none;display:block;overflow:visible}
.donut .track{stroke:var(--ring-track)}.donut .base{stroke:var(--ring-base)}.donut .gain{stroke:var(--ring-gain)}
.donut text{fill:var(--fg);font-family:var(--sans);font-weight:700;letter-spacing:-.04em}
@keyframes rise{from{opacity:0;transform:translateY(14px);filter:blur(6px)}to{opacity:1;transform:none;filter:none}}
.rise{animation:rise .7s cubic-bezier(.2,.8,.2,1) both;animation-delay:calc(var(--i,0)*45ms)}
@media (prefers-reduced-motion:reduce){.rise{animation:none}.card{transition:none}}
.foot{margin-top:0;padding:1.4rem 0 3rem;border-top:1px solid var(--line);font-size:.88rem;color:var(--muted)}
.foot p{margin:.3rem 0}
/* subject page */
.crumbs{font-size:.9rem;color:var(--muted);margin:.6rem 0 0}
.hero{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:2rem;
padding:2.6rem 0 3rem}
.hero .meta{margin-bottom:.2rem}
.hero h1{font-size:clamp(2.6rem,7vw,4.6rem);margin:.7rem 0 .7rem}
.hero .pkg{font:.95rem var(--mono);color:var(--muted)}
.go{display:inline-flex;align-items:center;gap:.5rem;margin-top:1.6rem;font-weight:600;text-decoration:none;
background:var(--chip);color:var(--on-chip);border-radius:999px;padding:.6rem 1.15rem}
.go:hover{filter:brightness(1.05)}
section.block{padding:2.6rem 0;border-top:1px solid var(--line)}
.lead{font-size:1.2rem;max-width:var(--measure);margin:0 0 1.6rem}
.lead b{font-weight:650}
.lead .hl{color:var(--accent);font-weight:700}
.panel{background:var(--surface);box-shadow:var(--shadow);border-radius:20px;padding:1.6rem 1.6rem .6rem}
.panel+.panel{margin-top:1rem}
.panel-head{display:flex;flex-wrap:wrap;align-items:center;gap:.6rem 1rem;margin-bottom:1.2rem}
.panel-head h3{margin:0;font-size:1.35rem}
.chip{font-size:.8rem;font-weight:500;padding:.18rem .65rem;border-radius:8px;background:var(--surface-2);
color:var(--muted)}
ol.steps{list-style:none;counter-reset:s;margin:0;padding:0}
ol.steps>li{counter-increment:s;display:grid;grid-template-columns:2.4rem 1fr;gap:0 .8rem;padding:0 0 1.5rem}
ol.steps>li::before{content:counter(s);font:600 .85rem/1 var(--mono);width:2rem;height:2rem;border-radius:999px;
display:flex;align-items:center;justify-content:center;background:var(--chip);color:var(--on-chip);margin-top:-.1rem}
ol.steps>li>div{min-width:0}
ol.steps p{margin:.2rem 0}
ol.steps h3{display:flex;align-items:center;gap:.55rem}
ol.steps h3 .i{color:var(--muted)}
@media (max-width:30rem){ol.steps>li{grid-template-columns:1fr}ol.steps>li::before{display:none}}
.small{font-size:.88rem}
.note{background:var(--note-bg);box-shadow:inset 0 0 0 1px var(--note-line);border-radius:12px;
padding:.65rem .9rem;margin:.7rem 0;font-size:.92rem}
.note b{font-weight:650}
table.env{border-collapse:collapse;width:100%;font-size:.92rem;margin:.4rem 0}
.env th,.env td{border-bottom:1px solid var(--line);padding:.55rem .6rem .55rem 0;text-align:left;vertical-align:top}
.env thead th{font:500 .72rem var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}
.env th[scope=row] code{overflow-wrap:anywhere}
.yours{font:500 .7rem var(--mono);text-transform:uppercase;letter-spacing:.08em;color:var(--accent);margin-left:.4rem}
.gets{display:grid;grid-template-columns:repeat(auto-fit,minmax(14rem,1fr));gap:.4rem 2rem}
.gets .label{display:inline-flex;align-items:center;gap:.5rem}
.gets .label .i{width:1.15rem;height:1.15rem}
.gets ul{list-style:none;margin:.4rem 0 1rem;padding:0}
.gets li{padding:.15rem 0 .15rem 1.5rem;position:relative}
.gets li::before{content:"";position:absolute;left:.1rem;top:.62rem;width:.6rem;height:.6rem;border-radius:999px;
background:var(--ring-gain)}
.gets li.gap::before{background:none;box-shadow:inset 0 0 0 1.5px var(--ring-base)}
.gets li small{display:block;color:var(--muted);font-size:.84rem}
details{border-top:1px solid var(--line)}
details:last-of-type{border-bottom:1px solid var(--line)}
summary{cursor:pointer;list-style:none;padding:1.1rem 0;font-size:1.15rem;font-weight:600;letter-spacing:-.02em;
display:flex;justify-content:space-between;align-items:center}
summary::-webkit-details-marker{display:none}
summary::after{content:"+";font:400 1.4rem var(--mono);color:var(--muted)}
details[open] summary::after{content:"\2212"}
details>div{padding:0 0 1.6rem}
.opts{list-style:none;margin:0;padding:0}
.opts li{display:grid;grid-template-columns:minmax(12rem,17rem) 1fr;gap:.25rem 1.2rem;align-items:center;
padding:.7rem 0;border-bottom:1px solid var(--line)}
.opts li:last-child{border-bottom:0}
.opts .n{font-weight:600}.opts .n small{display:block;font:400 .8rem var(--mono);color:var(--muted)}
.bar{display:flex;align-items:center;gap:.8rem}
.bar .b{flex:1;max-width:24rem;height:.5rem;border-radius:99px;background:var(--ring-track);overflow:hidden}
.bar .b span{display:block;height:100%;border-radius:99px;background:var(--ring-base)}
.opts li.win .bar .b span{background:var(--ring-gain)}
.bar .v{font-weight:700;min-width:2.4rem;text-align:right;font-variant-numeric:tabular-nums}
.opts .why{grid-column:2;font-size:.88rem;color:var(--muted)}
@media (max-width:44rem){.opts li{grid-template-columns:1fr}.opts .why{grid-column:1}
table.env,.env tbody,.env tr,.env th,.env td{display:block}.env thead{display:none}
.env tr{padding:.5rem 0;border-bottom:1px solid var(--line)}.env th,.env td{border:0;padding:.1rem 0}
.panel{padding:1.2rem 1.1rem .4rem}}
.scroll{overflow-x:auto}
table.m{border-collapse:collapse;font-size:.88rem;min-width:36rem}
.m th,.m td{border-bottom:1px solid var(--line);padding:.4rem .7rem .4rem 0;text-align:left;white-space:nowrap}
.m thead th{font:500 .72rem var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}
.m td{font-family:var(--mono);font-size:.82rem}.m td.y{color:var(--fg)}.m td.n{color:var(--faint)}
.m th[scope=rowgroup]{padding-top:1rem;font:500 .72rem var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}
dl.facts{display:grid;grid-template-columns:max-content 1fr;gap:.35rem 1.4rem;margin:0;font-size:.92rem}
dl.facts dt{color:var(--muted)}dl.facts dd{margin:0;overflow-wrap:anywhere}
.content{display:flex;gap:.5rem;align-items:flex-start}
@media (forced-colors:active){.donut .base{stroke:GrayText}.donut .gain{stroke:Highlight}.donut .track{stroke:Canvas}}
/* two panes when the agent prompt is not published yet */
.story.two{grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:3rem}
.story.two .pane:not(.after)::after{right:-1.8rem}
.track.dashed{stroke-dasharray:1.6 2.4}
.foot a{color:inherit}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.hero .ring-none{font-size:.95rem;color:var(--muted);max-width:14rem}
.prose{max-width:var(--measure)}
.prose p{margin:.5rem 0}
.why a{color:inherit}
.opts .n a{text-decoration:none}.opts .n a:hover{text-decoration:underline}
.m thead th a{text-decoration:none}.m thead th a:hover{text-decoration:underline}
.m td.na{color:var(--faint)}
.keyline{display:flex;flex-wrap:wrap;gap:.3rem 1.2rem;font-size:.85rem;color:var(--muted);margin:.4rem 0 1rem;padding:0;list-style:none}
.links{list-style:none;margin:.4rem 0;padding:0;display:flex;flex-wrap:wrap;gap:.5rem}
.links a{display:inline-flex;align-items:center;gap:.4rem;text-decoration:none;font-size:.92rem;background:var(--surface-2);
border-radius:10px;padding:.4rem .75rem}
.links a:hover{box-shadow:0 0 0 1.5px var(--accent)}
/* level 4: a setup's checks by scenario, with badges */
section.check{border-top:1px solid var(--line);padding:1rem 0 .5rem}
section.check h4{margin:.2rem 0 .6rem;font-size:1.02rem;font-weight:600}
:target{scroll-margin-top:1rem}
tr:target,section:target{outline:2px solid var(--accent);outline-offset:-2px}
table.x{border-collapse:collapse;font-size:.9rem;margin:.2rem 0}
.x th,.x td{border-bottom:1px solid var(--line);padding:.5rem .9rem .5rem 0;text-align:left;vertical-align:top}
.x thead th{font:500 .72rem var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}
.x th[scope=rowgroup]{padding-top:1.1rem;font:500 .72rem var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}
.x th[scope=row]{font-weight:400}
caption{text-align:left;color:var(--muted);font-size:.85rem;padding:.2rem 0 .6rem}
.cell{display:flex;flex-direction:column;align-items:flex-start;gap:.3rem;text-decoration:none;color:inherit}
.cell:hover .o{text-decoration:underline}
.o{--o:var(--na);display:inline-block;padding:.05rem .45rem;border-radius:7px;font-size:.82rem;white-space:nowrap;color:var(--fg);
background:color-mix(in srgb,var(--o) 18%,transparent);box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--o) 60%,transparent)}
.o abbr{text-decoration:none;font:500 .68rem var(--mono);text-transform:uppercase;letter-spacing:.06em;color:var(--muted)}
.o-pass{--o:var(--ok)}.o-fail{--o:var(--bad)}.o-missing{--o:var(--warn)}.o-error{--o:var(--err)}.o-flaky{--o:var(--flaky)}
.absent{color:var(--faint)}
.obs{display:block;font-size:.84rem;color:var(--muted);overflow-wrap:anywhere}
.digest{word-break:break-all}
dl.legend{display:grid;grid-template-columns:max-content 1fr;gap:.45rem 1.2rem;margin:.6rem 0;font-size:.92rem}
dl.legend dd{margin:0;color:var(--muted)}
ul.plain{list-style:none;padding:0;margin:0}
.layer-head h1{font-size:clamp(2rem,5vw,3.2rem);margin:.7rem 0 .6rem}
.layer-head{padding:2rem 0 1.6rem}
.layer-head p{max-width:var(--measure);color:var(--muted);margin:.3rem 0}
.counts{list-style:none;margin:.8rem 0 0;padding:0;display:flex;flex-wrap:wrap;gap:.5rem}
.counts li{background:var(--surface);box-shadow:var(--shadow);border-radius:12px;padding:.5rem .8rem;font-size:.9rem}
.counts b{font-weight:600}
footer.prov{border-top:1px solid var(--line);margin-top:2.6rem;padding-top:1rem;font-size:.92rem}
footer.prov h2{font-size:1.4rem;margin:1rem 0 .6rem}
footer.prov h3{font-size:1rem;margin:1.2rem 0 .4rem}
footer.prov details>div,footer.prov details>dl{padding-bottom:1rem}
@media (max-width:40rem){dl.facts,dl.legend{grid-template-columns:1fr}dl.facts dd{margin-left:.8rem}}
"""


def style(root: str, extra: str = "") -> str:
    """The stylesheet for a page whose way back to the site root is ``root`` ("" or "../../"),
    with ``extra`` rules of that page."""
    faces = "".join(
        f'@font-face{{font-family:"{family}";src:url({root}fonts/{file}) format("woff2");'
        f"font-weight:{weights};font-style:normal;font-display:swap}}\n"
        for family, file, weights in FONTS
    )
    return faces + CSS + extra
