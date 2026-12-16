# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michael Taxis
"""IO-Check auf Smartphone/Tablet: Seite /io des Webservers (HTML, CSS und JavaScript in einer Datei).

Die Seite liest /api/io (Signale, Werte, Status, letzte Wechsel) und sendet Prüfstatus, Bemerkungen und
Analog-Prüfpunkte an /api/io/cmd, Fotos (mit der Kamera, im Browser auf höchstens 1600 Pixel verkleinert) an
/api/io/foto. Prüfer ist der Anmeldename im Webserver. Mehrere Geräte können gleichzeitig prüfen;
das IO-Check-Fenster am PC übernimmt die Änderungen und speichert sie.
"""

IO_HTML = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{{T:IO-Check}} – PLC Datenlogger</title>
<style>
:root{--bg:#10151b;--card:#18202a;--fg:#dfe6ee;--mute:#8b98a7;--line:#2a3544;--accent:#4aa3ff;--in:#2ecc71;--out:#f5a623;
 --off:#5d6875;--nan:#e5484d;--okbg:#1d3b24;--errbg:#47201f;--skbg:#2a2f36;--rpbg:#4a3313;--fl:#fbc02d;color-scheme:dark}
@media (prefers-color-scheme:light){:root{--bg:#f2f4f7;--card:#fff;--fg:#1b2430;--mute:#5b6878;--line:#d5dbe3;
 --accent:#0a6fd6;--off:#b7c0ca;--okbg:#c8e6c9;--errbg:#ffcdd2;--skbg:#e0e0e0;--rpbg:#ffe0b2;color-scheme:light}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.35 system-ui,"Segoe UI",Roboto,Arial,sans-serif;
 padding-bottom:calc(var(--sheet,0px) + env(safe-area-inset-bottom))}
header{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--line);padding:8px 10px 0}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
h1{font-size:17px;margin:0;font-weight:600}
.sub{color:var(--mute);font-size:13px;flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lnk{color:var(--mute);text-decoration:none;font-size:13px;border:1px solid var(--line);border-radius:6px;padding:3px 7px}
button.lnk{background:none;font:inherit;font-size:13px;cursor:pointer}
.bar{height:16px;border-radius:8px;background:var(--bg);border:1px solid var(--line);overflow:hidden;margin:7px 0 3px;
 position:relative}
.bar i{display:block;height:100%;background:var(--in);width:0}
.bar span{position:absolute;inset:0;font-size:11px;line-height:14px;text-align:center;color:var(--fg)}
.plcs{font-size:12px;color:var(--mute);display:flex;gap:10px;flex-wrap:wrap}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;background:var(--off);margin-right:4px}
.dot.ok{background:var(--in)}.dot.fehler{background:var(--nan)}.dot.verbinde{background:var(--fl)}
nav{display:flex;gap:4px;margin-top:6px}
nav button{flex:1;background:none;border:0;border-bottom:3px solid transparent;color:var(--mute);padding:8px 4px;
 font:inherit;font-weight:600}
nav button.on{color:var(--accent);border-color:var(--accent)}
#swap{display:none;position:sticky;top:var(--hh,120px);z-index:4;background:#c62828;color:#fff;font-weight:700;
 padding:10px 12px}
main{padding:8px}
.filt{display:flex;gap:6px;margin-bottom:8px;flex-wrap:wrap}
.filt input,.filt select{flex:1;min-width:110px;background:var(--card);color:var(--fg);border:1px solid var(--line);
 border-radius:6px;padding:8px;font:inherit}
.r{display:flex;align-items:center;gap:10px;background:var(--card);border:1px solid var(--line);border-radius:8px;
 padding:8px 10px;margin-bottom:5px;cursor:pointer}
.r.st-ok{background:var(--okbg)}.r.st-fehler{background:var(--errbg)}.r.st-uebersprungen{background:var(--skbg)}.r.st-wiederholen{background:var(--rpbg)}
.r.sel{outline:2px solid var(--accent)}
.r.fl .v{background:var(--fl);color:#000;border-radius:4px}
.led{flex:none;width:18px;height:18px;border-radius:50%;background:var(--off);box-shadow:0 0 0 1px rgba(0,0,0,.3) inset}
.led.in{background:var(--in);box-shadow:0 0 8px var(--in)}.led.out{background:var(--out);box-shadow:0 0 8px var(--out)}
.led.nan{background:transparent;border:2px solid var(--nan)}.led.an{border-radius:4px;background:var(--accent);opacity:.6}
.t{flex:1;min-width:0}.t b{font-weight:600}
.c{color:var(--mute);font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.v{flex:none;font-variant-numeric:tabular-nums;padding:0 4px;min-width:2ch;text-align:right}
.st{flex:none;width:22px;text-align:center;font-weight:700;font-size:17px}
.st.ok{color:#2e9d4b}.st.fehler{color:#e5484d}.st.uebersprungen{color:var(--mute)}.st.wiederholen{color:#e65100}
.sec{font-weight:700;margin:12px 0 4px}
.grid{display:grid;grid-template-columns:58px repeat(8,minmax(0,46px));gap:4px;align-items:center}
.grid .lb{font-size:12.5px;color:var(--mute);text-align:right;padding-right:4px}
.grid .hd{font-size:11px;color:var(--mute);text-align:center}
.cell{aspect-ratio:1;border:1px solid var(--line);border-radius:6px;background:var(--card);position:relative;
 display:flex;align-items:center;justify-content:center;cursor:pointer}
.cell .led{width:58%;height:58%}
.cell.st-ok{background:var(--okbg)}.cell.st-fehler{background:var(--errbg)}.cell.st-uebersprungen{background:var(--skbg)}.cell.st-wiederholen{background:var(--rpbg)}
.cell b{position:absolute;right:2px;bottom:0;font-size:11px}
.cell.seen::after{content:"";position:absolute;right:3px;top:3px;width:6px;height:6px;border-radius:50%;background:#1e88e5}
.cell.fl{box-shadow:0 0 0 3px var(--fl) inset}.cell.sel{outline:2px solid var(--accent);outline-offset:1px}
.big{font-size:24px;font-weight:700;margin:6px 0 2px}
.ch{display:flex;gap:10px;padding:7px 4px;border-bottom:1px solid var(--line);cursor:pointer}
.ch .tm{color:var(--mute);font-variant-numeric:tabular-nums;flex:none;width:52px}
.ch .nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ch.swap{background:var(--errbg)}
.msg{padding:40px 16px;text-align:center;color:var(--mute)}
#sheet{display:none;position:fixed;left:0;right:0;bottom:0;z-index:6;background:var(--card);border-top:2px solid var(--accent);
 padding:10px 12px calc(10px + env(safe-area-inset-bottom));max-height:70vh;overflow:auto;box-shadow:0 -6px 20px rgba(0,0,0,.35)}
#sheet .x{float:right;background:none;border:0;color:var(--mute);font-size:22px;line-height:1;padding:0 4px}
.sv{font-size:28px;font-weight:700;margin:4px 0}
.btns{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;margin:8px 0}
.btns button{font-size:13.5px!important;padding:10px 2px!important;white-space:nowrap}
.btns button,.pt button,.rm button{font:inherit;font-weight:600;border-radius:8px;border:1px solid var(--line);
 background:var(--bg);color:var(--fg);padding:12px 4px;min-height:46px}
.btns .ok{background:#2e7d32;color:#fff;border-color:#2e7d32}.btns .fehler{background:#c62828;color:#fff;border-color:#c62828}
.rm{display:flex;gap:6px}.rm input{flex:1;min-width:0;background:var(--bg);color:var(--fg);border:1px solid var(--line);
 border-radius:8px;padding:10px;font:inherit}
.pt{display:grid;grid-template-columns:44px 1.3fr 1fr 22px auto;gap:6px;align-items:center;margin-top:6px;font-size:14px}
.pt button{padding:8px 4px;min-height:38px}
.fault{color:var(--nan);font-weight:700}
.wb{margin:8px 0 2px;padding:8px 10px;border:1px solid var(--line);border-radius:8px;line-height:1.7}
.out{margin:8px 0 2px;padding:8px 10px;border:2px solid #c62828;border-radius:8px}
.out .rm{margin-top:6px}.out .rm button,.out .o1,.out .o0{background:#c62828;color:#fff;border-color:#c62828}
.out .two{display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px;margin-top:6px}
.out .two button{font:inherit;font-weight:700;border-radius:8px;border:1px solid var(--line);padding:10px 4px;min-height:46px;
 background:var(--bg);color:var(--fg)}
.forced{color:#c62828;font-weight:700}
.okm{color:#2e9d4b;font-weight:700}
.muted{color:var(--mute);font-size:12.5px}
.ph{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:8px}
.ph .th{position:relative;width:64px;height:64px;border-radius:6px;overflow:hidden;border:1px solid var(--line)}
.ph .th img{width:100%;height:100%;object-fit:cover;display:block}
.ph .th button{position:absolute;right:0;top:0;border:0;background:rgba(0,0,0,.55);color:#fff;font-size:14px;
 width:22px;height:22px;padding:0;line-height:22px;border-radius:0 0 0 6px}
.ph .add{font:inherit;font-weight:600;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--fg);
 min-height:46px;padding:0 12px}
</style>
</head>
<body>
<header id="hdr">
 <div class="row"><h1>{{T:IO-Check}}</h1><span class="sub" id="title"></span>
  <button class="lnk" id="tone" onclick="toneToggle()" title="{{T:Signalton für das gewählte Signal: aus – bei richtigem Wechsel (0→1→0) – Dauerton bei 1}}">🔕</button>
  <a class="lnk" id="pdf" href="api/io/protokoll.pdf" target="_blank" title="{{T:Abnahmeprotokoll als PDF}}">PDF</a>__LOGOUT__</div>
 <div class="bar"><i id="barv"></i><span id="bart"></span></div>
 <div class="plcs" id="plcs"></div>
 <nav><button data-t="list" class="on">{{T:Liste}}</button><button data-t="matrix">{{T:Matrix}}</button>
  <button data-t="moved">{{T:Bewegt}}</button></nav>
</header>
<div id="swap"></div>
<main>
 <section id="list">
  <div class="filt"><input id="q" type="search" placeholder="{{T:Suchen …}}" autocomplete="off">
   <select id="fg"></select><select id="fs"><option value="">{{T:Alle Status}}</option><option value="offen">{{T:offen}}</option>
   <option value="ok">{{T:OK}}</option><option value="fehler">{{T:Fehler}}</option><option value="uebersprungen">{{T:übersprungen}}</option>
   <option value="wiederholen">{{T:wiederholen}}</option></select></div>
  <div id="rows"><div class="msg">{{T:Verbinde …}}</div></div>
 </section>
 <section id="matrix" hidden><div id="mx"></div></section>
 <section id="moved" hidden><div class="muted">{{T:Zuletzt gewechselt}}</div><div class="big" id="last">–</div>
  <div class="muted" id="lastc"></div><div id="chs" style="margin-top:10px"></div></section>
</main>
<div id="sheet"><button class="x" onclick="pick(-1)" aria-label="{{T:Schließen}}">×</button><div id="sh"></div></div>
<input type="file" id="cam" accept="image/*" capture="environment" hidden><input type="file" id="gal" accept="image/*" hidden>
<script>
var TOKEN=new URLSearchParams(location.search).get('token')||'';
function api(u){return TOKEN?u+(u.indexOf('?')<0?'?':'&')+'token='+encodeURIComponent(TOKEN):u;}
document.getElementById('pdf').href=api('api/io/protokoll.pdf');
var SWAPS={},S=null,VER=-1,D=[],SEL=-1,TAB='list',lastSeq=-1,TOL=1,rowEl=[],cellEl=[],swapUntil=0,remarkDirty=false,
 lastSheet='',camFor=-1,UP=0,WR=true,OUTW=false,WAY='direkt';
var ST={offen:'{{J:offen}}',ok:'{{J:OK}}',fehler:'{{J:Fehler}}',uebersprungen:'{{J:übersprungen}}',wiederholen:'{{J:wiederholen}}'},
 MK={offen:'',ok:'✓',fehler:'✗',uebersprungen:'–',wiederholen:'↻'};
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function bin(i){var k=S.sig[i][5];return k=='DI'||k=='DO';}
function isIn(i){var k=S.sig[i][5];return k=='DI'||k=='AI';}
function lbl(i){return S.sig[i][1]||S.sig[i][0];}
function scale(i,raw){var s=S.sig[i],sp=s[10]-s[9];if(raw==null||!sp)return null;return s[7]+(raw-s[9])*(s[8]-s[7])/sp;}
function fmt(x){if(x==null)return '–';var a=Math.abs(x);return a>=1000?x.toFixed(0):a>=100?x.toFixed(1):a>=10?x.toFixed(2):x.toFixed(3);}
function vtext(i){var d=D[i],m=d[11]?'✋ ':'';if(d[1]==null)return m+(d[2]?'⚠':'–');if(bin(i))return m+(d[1]?'1':'0');
 var u=S.sig[i][6];return m+fmt(scale(i,d[1]))+(u?' '+u:'');}
function ledcls(i){var d=D[i];if(bin(i)){if(d[1]==null)return d[2]?'led nan':'led';return d[1]?(isIn(i)?'led in':'led out'):'led';}
 return d[1]==null&&d[2]?'led nan':'led an';}
function target(i,p){var s=S.sig[i];return s[7]+(s[8]-s[7])*p/100;}
function inTol(i,p,v){var s=S.sig[i];return v!=null&&Math.abs(v-target(i,p))<=Math.abs(s[8]-s[7]||1)*TOL/100;}
function fault(i,raw){var s=S.sig[i];if(raw==null)return '';if(s[10]==27648&&(s[9]==0||s[9]==-27648)){
 if(raw>=32767)return '{{J:Überlauf bzw. Drahtbruch (32767)}}';if(raw<=-32768)return '{{J:Unterlauf bzw. Drahtbruch (-32768)}}';
 if(raw>32511)return '{{J:Überlauf}}';if(raw>27648)return '{{J:Übersteuerungsbereich (> 100 %)}}';
 if(s[9]==0&&raw<-4864)return '{{J:Unterlauf (Drahtbruch bei 4 … 20 mA?)}}';if(s[9]==0&&raw<0)return '{{J:Untersteuerungsbereich (< 0 %)}}';return '';}
 var sp=s[10]-s[9];return sp&&(raw>s[10]+.176*sp||raw<s[9]-.176*sp)?'{{J:Außerhalb des Messbereichs}}':'';}

function build(){
 var h='';S.sig.forEach(function(s,i){h+='<div class="r" id="r'+i+'" onclick="pick('+i+')"><span class="led"></span><div class="t"><b>'+esc(s[0])+
  '</b> '+esc(s[1])+'<div class="c">'+esc(s[2])+(s[3]?' · '+esc(s[3]):'')+(s[12]?' · '+esc(s[12]):'')+'</div></div><div class="v"></div><div class="st"></div></div>';});
 document.getElementById('rows').innerHTML=h||'<div class="msg">{{J:Keine Signale – im Programm eine IO-Liste importieren.}}</div>';
 rowEl=S.sig.map(function(_s,i){var e=document.getElementById('r'+i);return {e:e,led:e.children[0],v:e.children[2],st:e.children[3],k:''};});
 var fg=document.getElementById('fg'),cur=fg.value;fg.innerHTML='<option value="">{{J:Alle Gruppen}}</option>'+S.groups.map(function(g){return '<option>'+esc(g)+'</option>';}).join('');
 fg.value=cur;
 var m='',last=null;S.matrix.forEach(function(r){if(r[0]!==last){if(last!==null)m+='</div>';last=r[0];
   m+='<div class="sec">'+esc(r[0])+'</div><div class="grid"><span></span>';for(var b=0;b<r[2].length;b++)m+='<span class="hd">'+b+'</span>';}
  m+='<span class="lb">'+esc(r[1])+'</span>';r[2].forEach(function(i){m+=i<0?'<span></span>':'<div class="cell" id="m'+i+'" onclick="pick('+i+')"><span class="led"></span><b></b></div>';});});
 if(last!==null)m+='</div>';
 document.getElementById('mx').innerHTML=m||'<div class="msg">{{J:Keine Binärsignale.}}</div>';
 cellEl=[];S.sig.forEach(function(_s,i){var e=document.getElementById('m'+i);if(e)cellEl[i]={e:e,led:e.children[0],b:e.children[1],k:''};});
 filter();}

function filter(){if(!S)return;var q=document.getElementById('q').value.toLowerCase().split(/\s+/).filter(Boolean),
 g=document.getElementById('fg').value,st=document.getElementById('fs').value;
 S.sig.forEach(function(s,i){var ok=(!g||s[4]==g)&&(!st||(D[i]&&D[i][0]==st));if(ok&&q.length){var hay=(s[0]+' '+s[1]+' '+s[2]+' '+s[3]+' '+(s[12]||'')).toLowerCase();
  ok=q.every(function(w){return hay.indexOf(w)>=0;});}rowEl[i].e.style.display=ok?'':'none';});}

function update(){
 var now=Date.now();S.sig.forEach(function(_s,i){var d=D[i];if(!d)return;var fl=d[3]>=0&&d[3]<1.5,
  k=d[0]+'|'+d[1]+'|'+d[2]+'|'+fl+'|'+(SEL==i)+'|'+d[4]+'|'+d[11];var r=rowEl[i];
  if(r.k!==k){r.k=k;r.e.className='r st-'+d[0]+(SEL==i?' sel':'')+(fl?' fl':'');r.led.className=ledcls(i);
   r.v.textContent=vtext(i);r.st.textContent=MK[d[0]];r.st.className='st '+d[0];}
  var c=cellEl[i];if(c){var kc=k;if(c.k!==kc){c.k=kc;c.e.className='cell st-'+d[0]+(d[0]=='offen'&&(d[4]&1)?' seen':'')+(fl?' fl':'')+(SEL==i?' sel':'');
   c.led.className=ledcls(i);c.b.textContent=MK[d[0]];}}});
 var st=document.getElementById('fs').value;if(st)filter();}

function moved(chs){
 var box=document.getElementById('chs'),h='';chs.forEach(function(c){var i=c[2];
  h+='<div class="ch'+(SWAPS[c[0]]?' swap':'')+'" onclick="pick('+i+')"><span class="tm">-'+c[1].toFixed(1)+' s</span><span class="nm"><b>'+esc(S.sig[i][0])+'</b> '+esc(S.sig[i][1])+
   '</span><span>'+esc(chg(c))+'</span></div>';});box.innerHTML=h||'<div class="msg">{{J:Noch keine Wechsel.}}</div>';
 if(chs.length){var c=chs[0];document.getElementById('last').innerHTML=esc(lbl(c[2]))+': '+esc(chg(c));
  document.getElementById('lastc').textContent=S.sig[c[2]][2];}}
function chg(c){var i=c[2];if(bin(i))return (c[3]?1:0)+' → '+(c[4]?1:0);var u=S.sig[i][6];return fmt(scale(i,c[3]))+' → '+fmt(scale(i,c[4]))+(u?' '+u:'');}

function swapCheck(chs){var fresh=chs.filter(function(c){return c[0]>lastSeq;});
 if(lastSeq<0){lastSeq=chs.length?chs[0][0]:0;return;}if(chs.length)lastSeq=Math.max(lastSeq,chs[0][0]);
 if(SEL<0||!bin(SEL))return;var selAge=D[SEL]?D[SEL][3]:-1;
 fresh.forEach(function(c){if(c[2]!=SEL&&S.sig[c[2]][5]=='DI'&&(selAge<0||selAge>3)){SWAPS[c[0]]=1;
  var b=document.getElementById('swap');b.textContent='⚠ '+'{{J:Vertauschung? Erwartet {0}, gekommen {1}}}'.replace('{0}',lbl(SEL)).replace('{1}',lbl(c[2]));
  b.style.display='block';swapUntil=Date.now()+10000;if(navigator.vibrate)navigator.vibrate([200,100,200]);}});
 if(Date.now()>swapUntil)document.getElementById('swap').style.display='none';}

function sheet(){var sh=document.getElementById('sheet');if(SEL<0||!S||!S.sig[SEL]){sh.style.display='none';
  document.body.style.setProperty('--sheet','0px');return;}
 var s=S.sig[SEL],d=D[SEL]||[],h='<div><b>'+esc(s[0])+'</b> '+esc(s[1])+' <span class="muted">'+esc(s[5])+(s[3]?' · '+esc(s[3]):'')+(s[12]?' · '+esc(s[12]):'')+'</span></div>'+
  '<div class="muted">'+esc(s[2])+'</div><div class="sv"><span class="'+ledcls(SEL)+'" style="display:inline-block;vertical-align:-2px"></span> '+esc(vtext(SEL))+'</div>';
 if(!bin(SEL)){var f=fault(SEL,d[1]);h+='<div class="muted">{{J:Rohwert}} '+(d[1]==null?'–':d[1])+(f?' · <span class="fault">'+esc(f)+'</span>':'')+'</div>';
  if(isIn(SEL)){var sn=d[4]||0;h+='<div class="wb"><b>{{J:Drahtbruchprüfung}}</b><div>'+(sn&4?'<span class="okm">✓</span>':'○')+' {{J:1. Verdrahtung öffnen → Fehlerwert erkannt}}</div><div>'+
   (sn&8?'<span class="okm">✓</span>':'○')+' {{J:2. Wieder schließen → Wert gültig}}</div></div><div class="muted" style="margin-top:8px"><b>{{J:Prüfpunkte}}</b> {{J:(optional, z. B. mit Kalibrator)}}</div>';}
  var eng=scale(SEL,d[1]),u=s[6]?' '+esc(s[6]):'',pts=d[8]||{};
  [0,50,100].forEach(function(p){var got=pts[p];h+='<div class="pt"><b>'+p+' %</b><span>{{J:Soll}} '+fmt(target(SEL,p))+u+'</span><span>'+
   (got==null?(inTol(SEL,p,eng)?'<i class="muted">{{J:in Toleranz …}}</i>':''):fmt(got)+u)+'</span><span>'+(got==null?'':(inTol(SEL,p,got)?'✓':'✗'))+
   '</span>'+(WR?'<button onclick="cmd(\'point\',{pct:'+p+'})">{{J:Übernehmen}}</button>':'<span></span>')+'</div>';});
  if(WR)h+='<div class="muted" style="margin-top:6px">'+'{{J:Wert 1 s lang in Toleranz (±{0} %) → Messpunkt wird automatisch übernommen.}}'.replace('{0}',TOL)+'</div>';}
 h+=outBox(s,d);
 if(WR)h+='<div class="btns"><button class="ok" onclick="setst(\'ok\')">✓ {{J:OK}}</button><button class="fehler" onclick="setst(\'fehler\')">✗ {{J:Fehler}}</button>'+
  '<button onclick="setst(\'uebersprungen\')">– {{J:Übersprungen}}</button><button onclick="setst(\'wiederholen\')">↻ {{J:Wiederholen}}</button>'+
  '<button onclick="setst(\'offen\')">↺ {{J:Zurück}}</button></div>';
 h+='<div class="muted"'+(WR?'':' style="margin-top:8px"')+'>{{J:Status}}: <b>'+ST[d[0]||'offen']+'</b>'+(d[5]?' · '+esc(d[5])+' · '+esc(d[6]):'')+'</div>';
 if(!WR)h+=(d[7]?'<div style="margin-top:6px">'+esc(d[7])+'</div>':'')+'<div class="muted" style="margin-top:6px">{{J:Nur Leserecht – Status, Bemerkung und Fotos können nicht geändert werden.}}</div>';
 else h+='<div class="rm" style="margin-top:6px"><input id="rmk" placeholder="{{J:Bemerkung}}" value="'+esc(d[7])+'" oninput="remarkDirty=true">'+
  '<button onclick="cmd(\'remark\',{remark:document.getElementById(\'rmk\').value});remarkDirty=false">{{J:Speichern}}</button></div>';
 h+='<div class="ph">'+(d[9]||[]).map(function(n){var u=api('api/io/foto/'+SEL+'/'+encodeURIComponent(n));
  return '<div class="th"><img src="'+esc(u)+'" alt="" onclick="window.open(this.src)">'+(WR?'<button onclick="delPhoto(\''+esc(n)+'\')" aria-label="{{J:Foto entfernen}}">×</button>':'')+'</div>';}).join('')+
  (WR?'<button class="add" onclick="shoot(1)">📷 {{J:Foto}}</button><button class="add" onclick="shoot(0)">🖼 {{J:Bild wählen}}</button>':'')+
  (UP?'<span class="muted">{{J:Foto wird gesendet …}}</span>':'')+'</div>';
 var active=document.activeElement&&(document.activeElement.id=='rmk'||document.activeElement.id=='aov');
 if(!active&&h!==lastSheet){lastSheet=h;document.getElementById('sh').innerHTML=h;}
 sh.style.display='block';document.body.style.setProperty('--sheet',sh.offsetHeight+'px');}

function shoot(capture){camFor=SEL;var e=document.getElementById(capture?'cam':'gal');e.value='';e.click();}
function delPhoto(n){if(SEL<0||!confirm('{{J:Foto entfernen? Die Datei wird gelöscht.}}'))return;cmd('photo_del',{name:n});}
function shrink(file,cb){var MAX=1600;function draw(src,w,h){var k=Math.min(1,MAX/Math.max(w,h)),c=document.createElement('canvas');
  c.width=Math.round(w*k);c.height=Math.round(h*k);c.getContext('2d').drawImage(src,0,0,c.width,c.height);
  c.toBlob(function(b){cb(b||file);},'image/jpeg',0.85);}
 if(window.createImageBitmap){createImageBitmap(file,{imageOrientation:'from-image'}).then(function(bm){draw(bm,bm.width,bm.height);})
  .catch(function(){viaImg();});}else viaImg();
 function viaImg(){var im=new Image(),u=URL.createObjectURL(file);im.onload=function(){URL.revokeObjectURL(u);draw(im,im.naturalWidth,im.naturalHeight);};
  im.onerror=function(){URL.revokeObjectURL(u);cb(null);};im.src=u;}}
function upload(ev){var f=ev.target.files&&ev.target.files[0],i=camFor;if(!f||i<0)return;UP++;sheet();
 shrink(f,function(b){if(!b){UP--;alert('{{J:Bild nicht lesbar.}}');return;}
  fetch(api('api/io/foto?ver='+VER+'&i='+i),{method:'POST',headers:{'Content-Type':b.type=='image/png'?'image/png':'image/jpeg','X-Token':TOKEN},body:b})
  .then(function(r){if(r.status==401){location.href='login';throw 0;}if(r.status==409)VER=-1;return r.json();})
  .then(function(j){if(j&&j.error&&j.error!='version')alert(j.error);}).catch(function(){})
  .then(function(){UP--;sheet();});});}
document.getElementById('cam').addEventListener('change',upload);document.getElementById('gal').addEventListener('change',upload);
function pick(i){SEL=i;remarkDirty=false;contCheck();if(i>=0&&rowEl[i]&&TAB=='list')rowEl[i].e.scrollIntoView({block:'nearest'});
 update();sheet();}
function setst(st){var extra={status:st};if(st=='fehler'){var r=prompt('{{J:Bemerkung (z. B. Verdrahtung, Sensor defekt):}}',(D[SEL]||[])[7]||'');
 if(r===null)return;extra.remark=r;}cmd('status',extra);}
// Ausgang setzen (nur mit Schreibrecht und Freigabe „Ausgänge schreiben“ am PC); Rückfrage hier, Protokoll am PC
function outBox(s,d){if(!WR||!OUTW||(s[5]!='DO'&&s[5]!='AO'))return '';
 var h='<div class="out"><b>✋ {{J:Ausgang setzen}}</b> <span class="muted">('+(WAY=='override'?'{{J:über Override}}':'{{J:direkt}}')+')</span>';
 if(d[11])h+='<div class="forced">{{J:Gesetzt:}} '+esc(d[11])+'</div>';
 if(s[5]=='DO')h+='<div class="two"><button class="o1" onclick="outSet(1)">1</button><button class="o0" onclick="outSet(0)">0</button>'+
  (WAY=='override'&&d[11]?'<button onclick="outRel()">{{J:Aufheben}}</button>':'<span></span>')+'</div>';
 else{var lo=Math.min(s[7],s[8]),hi=Math.max(s[7],s[8]),u=s[6]?' '+esc(s[6]):'';
  h+='<div class="muted">{{J:Wert in der Prozessgröße}} ('+fmt(lo)+' … '+fmt(hi)+u+')</div><div class="rm"><input id="aov" type="number" inputmode="decimal" step="any" min="'+lo+'" max="'+hi+'">'+
   '<button onclick="outSet(null)">{{J:Schreiben}}</button>'+(WAY=='override'&&d[11]?'<button onclick="outRel()">{{J:Aufheben}}</button>':'')+'</div>';}
 return h+'</div>';}
function outSet(v){var s=S.sig[SEL],extra,txt;
 if(v===null){var e=document.getElementById('aov'),x=parseFloat(String(e.value).replace(',','.'));
  if(isNaN(x)){e.focus();return;}extra={eng:x};txt=x+(s[6]?' '+s[6]:'');}else{extra={v:v};txt=String(v);}
 if(!confirm('{{J:Ausgang {0} auf {1} setzen?}}'.replace('{0}',s[0]+(s[1]?' ('+s[1]+')':'')).replace('{1}',txt)+'\n\n{{J:Achtung: Antriebe und Ventile können sich bewegen!}}'))return;
 cmd('out',extra);}
function outRel(){if(confirm('{{J:Override aufheben?}}'))cmd('out_rel',{});}
function cmd(c,extra){if(SEL<0)return;var body={ver:VER,cmd:c,i:SEL};for(var k in extra)body[k]=extra[k];
 fetch(api('api/io/cmd'),{method:'POST',headers:{'Content-Type':'application/json','X-Token':TOKEN},body:JSON.stringify(body)})
 .then(function(r){if(r.status==409)VER=-1;if(r.status==401)location.href='login';if(r.status==403){WR=false;sheet();}
  if(r.status==400&&(c=='out'||c=='out_rel'))r.json().then(function(j){alert(j.error=='outputs'?'{{J:Am PC ist „Ausgänge schreiben“ ausgeschaltet.}}':
   j.error=='range'?'{{J:Wert außerhalb des Messbereichs.}}':'{{J:Nicht geschrieben.}}');}).catch(function(){});});}

// Signalton bei vollständigem Impuls des gewählten Signals (Zähler d[10] vom Server); ein/aus wird im Browser gemerkt
// TONE: 0 = aus, 1 = bei richtigem Wechsel (🔔), 2 = Dauerton bei 1 wie ein Durchgangsprüfer (🔊)
var TONE=0,AC=null,PULSE={},OSC=null;
try{TONE=parseInt(localStorage.getItem('io_ton')||'0',10)||0;}catch(e){}
function toneShow(){document.getElementById('tone').textContent=['🔕','🔔','🔊'][TONE]||'🔕';}
function toneToggle(){TONE=(TONE+1)%3;try{localStorage.setItem('io_ton',String(TONE));}catch(e){}toneShow();
 if(TONE==1)beep();contCheck();}
function contTone(on){try{if(on&&!OSC){AC=AC||new(window.AudioContext||window.webkitAudioContext)();
  if(AC.state=='suspended')AC.resume();var g=AC.createGain();g.gain.value=0.2;OSC=AC.createOscillator();
  OSC.frequency.value=1600;OSC.connect(g);g.connect(AC.destination);OSC.start();}
 else if(!on&&OSC){OSC.stop();OSC.disconnect();OSC=null;}}catch(e){OSC=null;}}
function contCheck(){var s=SEL>=0&&D[SEL]&&S?S.sig[SEL]:null;
 contTone(TONE==2&&!!s&&(s[5]=='DI'||s[5]=='DO')&&D[SEL][1]==1);}
function beep(){try{AC=AC||new(window.AudioContext||window.webkitAudioContext)();if(AC.state=='suspended')AC.resume();
 [[880,0],[1320,0.12]].forEach(function(f){var o=AC.createOscillator(),g=AC.createGain(),t=AC.currentTime+f[1];
  o.frequency.value=f[0];o.connect(g);g.connect(AC.destination);g.gain.setValueAtTime(0.25,t);
  g.gain.exponentialRampToValueAtTime(0.001,t+0.11);o.start(t);o.stop(t+0.12);});}catch(e){}}
function pulseCheck(){if(SEL<0||!D[SEL])return;var n=D[SEL][10]||0,k=S?S.sig[SEL][0]:'';
 if(PULSE.k===k&&n>PULSE.n&&TONE==1)beep();PULSE={k:k,n:n};contCheck();}
function poll(){fetch(api('api/io?ver='+VER+'&sel='+SEL),{cache:'no-store'}).then(function(r){if(r.status==401){location.href='login';throw 0;}return r.json();})
 .then(function(j){if(!j.active){document.getElementById('rows').innerHTML='<div class="msg">{{J:Kein IO-Check geöffnet – am PC <b>Analyse › IO-Check</b> öffnen.}}</div>';VER=-1;S=null;return;}
  if(j.static){S=j.static;VER=j.ver;D=j.dyn;build();}D=j.dyn;TOL=j.tol;WR=j.write!==false;OUTW=!!j.outw;WAY=j.way||'direkt';
  document.getElementById('title').textContent=j.title+(j.user?' · '+j.user:'');
  var p=j.progress,done=p.ok+p.fehler+p.uebersprungen;document.getElementById('barv').style.width=(100*done/Math.max(1,p.gesamt))+'%';
  document.getElementById('bart').textContent='{{J:{0} / {1} geprüft · {2} OK · {3} Fehler}}'.replace('{0}',done).replace('{1}',p.gesamt).replace('{2}',p.ok).replace('{3}',p.fehler);
  document.getElementById('plcs').innerHTML=j.plcs.map(function(x){return '<span title="'+esc(x[2])+'"><span class="dot '+esc(x[1])+'"></span>'+esc(x[0])+'</span>';}).join('');
  swapCheck(j.changes);pulseCheck();update();if(TAB=='moved')moved(j.changes);else window._chs=j.changes;sheet();})
 .catch(function(){}).then(function(){setTimeout(poll,700);});}

document.querySelectorAll('nav button').forEach(function(b){b.onclick=function(){TAB=b.dataset.t;
 document.querySelectorAll('nav button').forEach(function(x){x.classList.toggle('on',x===b);});
 ['list','matrix','moved'].forEach(function(t){document.getElementById(t).hidden=t!==TAB;});
 if(TAB=='moved'&&window._chs&&S)moved(window._chs);};});
['q','fg','fs'].forEach(function(id){document.getElementById(id).addEventListener('input',filter);});
function hh(){document.documentElement.style.setProperty('--hh',document.getElementById('hdr').offsetHeight+'px');}
window.addEventListener('resize',hh);hh();
toneShow();poll();
</script>
</body>
</html>
"""
