"use strict";
const $ = id => document.getElementById(id);
const paths = {
  menu:"M4 6h16M4 12h16M4 18h16", close:"M6 6l12 12M6 18 18 6",
  left:"m15 6-6 6 6 6", right:"m9 6 6 6-6 6", down:"m5 9 7 7 7-7",
  search:"M18 10a8 8 0 1 1-16 0 8 8 0 0 1 16 0Zm-2 6 6 6",
  refresh:"M20 10a8 8 0 1 0-2 8M20 4v6h-6",filter:"M3 6h18M6 12h12M9 18h6",
  play:"M6 4.5Q6 3 7.5 4l13 7.3q1 .7 0 1.4L7.5 20Q6 21 6 19.5Z",
  pause:"M6 4h4v16H6zM14 4h4v16h-4z",
  previous:"M5 5v14M19 5l-10 7 10 7z",next:"M19 5v14M5 5l10 7-10 7z",
  volume:"M3 9h4l5-5v16l-5-5H3zM16 8q4 4 0 8M19 5q7 7 0 14",
  muted:"M3 9h4l5-5v16l-5-5H3zM16 9l6 6m-6 0 6-6",
  help:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM9 9a3 3 0 1 1 4.5 2.6Q12 12.5 12 14m0 3v.1",
  info:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM12 16v-5m0-4v.1",
  user:"M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 20v-1a7 6 0 0 1 7-5h2a7 6 0 0 1 7 5v1",
  agent:"M3 14v-2a9 9 0 1 1 18 0v4a3 3 0 0 1-3 3h-1v-7h4M3 12h4v7H6a3 3 0 0 1-3-3Zm14 7q0 2-5 2",
  wave:"M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4",
  write:"M4 6c0-5 16-5 16 0s-16 5-16 0Zm0 0v12c0 5 16 5 16 0V6M4 12c0 5 16 5 16 0",
  shield:"M12 2 4 5v6q0 7 8 11 8-4 8-11V5zM8.5 12l2.5 2.5 5-5",
  request:"M9 4 2 12l7 8m6-16 7 8-7 8", session:"M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2",
  link:"M10 6l1-1a5 5 0 0 1 8 8l-2 2m-3 3-1 1a5 5 0 0 1-8-8l2-2m1 7 8-8",
  passed:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM7.5 12l3 3 6-6",
  failed:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM8.5 8.5l7 7m-7 0 7-7",
  inconclusive:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0ZM8 12h8"
};
function icon(name,size=16) {
  const ns="http://www.w3.org/2000/svg",svg=document.createElementNS(ns,"svg"),p=document.createElementNS(ns,"path");
  for(const [k,v] of Object.entries({viewBox:"0 0 24 24",width:size,height:size,stroke:"currentColor",fill:["play","pause"].includes(name)?"currentColor":"none","stroke-width":1.75,"stroke-linecap":"round","stroke-linejoin":"round","aria-hidden":"true"})) svg.setAttribute(k,v);
  p.setAttribute("d",paths[name]||paths.info);svg.append(p);return svg;
}
document.querySelectorAll("[data-icon]").forEach(e=>e.append(icon(e.dataset.icon)));
function el(kind,cls,text) {
  const node=document.createElement(kind);
  if(cls)node.className=cls;
  if(text!==undefined) node.textContent=text;
  return node;
}
function button(text,cls,fn) {
  const b=el("button",cls,text); b.onclick=fn;return b;
}
const pretty=s=>s.replaceAll("-"," ").replaceAll("_"," ").replace(/^./,m=>m.toUpperCase());
const label=s=>pretty(s.toLowerCase());
const pressed=(node,yes)=>node.setAttribute("aria-pressed",String(yes));
const selected=(node,yes)=>node.setAttribute("aria-current",String(yes));
const pad=n=>String(n).padStart(2,"0");
const clock=s=>{
  const ticks=Math.round(s*100);
  return pad(Math.floor(ticks/6000))+":"+pad(Math.floor(ticks/100)%60)+"."+pad(ticks%100);
};
const checks={authorization:"Authorization",booking_count:"Booking count",conversation:"Audible reply"};
const token=location.hash.slice(1)||sessionStorage.getItem("voxfuzz");
if(location.hash){sessionStorage.setItem("voxfuzz",token);history.replaceState(null,"",location.pathname)}
let runs=[],runId="",run=null,groups=[],index=0,session=null,check="",only=false,original=false,serial=0,loadId=0;
const currentGroup=()=>groups[index]||[];
const runName=r=>r.cases.length===1?pretty(r.cases[0]):r.demo?"Receptionist demo":r.cases.length+" scenarios";
const dateOf=r=>new Date(r.started);
async function get(path,binary=false) {
  const response=await fetch("/api/"+path,{headers:{"X-Voxfuzz-Token":token||""},cache:"no-store"});
  if(!response.ok) throw Error(response.status===403?"Open the private link printed by voxfuzz ui.":"Recording unavailable or failed integrity checks. Refresh to try again.");
  return binary?response.arrayBuffer():response.json();
}
function message(text){
  stop();buffer=null;serial++;
  $("notice").textContent=text;$("notice").hidden=false;$("workspace").hidden=true;
}
function warn(text){$("warning").hidden=!text;$("warning").textContent=text}
function list(){
  const container=$("runs"),q=$("search").value.trim().toLowerCase();
  container.replaceChildren();let last="";
  for(const r of runs) {
    if(![r.id,runName(r),r.mode,...r.targets,...r.cases].join(" ").toLowerCase().replaceAll("-"," ").includes(q.replaceAll("-"," ")))continue;
    const date=dateOf(r),key=date.toDateString();
    if(last!==key)container.append(el("h3","",key===new Date().toDateString()?"Today":date.toLocaleDateString(undefined,{month:"short",day:"numeric",year:"numeric"})));
    last=key;
    const b=button("","run",()=>openRun(r.id)),row=el("span","row"),sub=el("small");
    selected(b,r.id===(run&&session?.events[0].run_id||runId));b.title=r.id;
    row.append(icon(r.mode==="live"?"agent":"wave",15),el("b","",runName(r)));
    sub.append(el("span","mono",r.id.slice(0,7)),document.createTextNode("· "+(r.mode==="live"?"Live":r.targets.length===1?pretty(r.targets[0]):r.sessions+" sessions")),el("time","",pad(date.getHours())+":"+pad(date.getMinutes())));
    b.append(row,sub);container.append(b);
  }
  if(!container.children.length)container.append(el("h3","","No matching runs"));
}
async function refresh(){
  try{
    const data=await get("runs");runs=data.runs;
    $("count").textContent=runs.length+" local run"+(runs.length===1?"":"s")+(data.unavailable?" · "+data.unavailable+" unavailable":"");
    list();
    const preferred=runs.find(r=>r.id===runId)||runs[0];
    if(preferred)await openRun(preferred.id);
    else message("No completed recordings here. Run voxfuzz demo in the project directory, then refresh run history.");
  }catch(e){message(e.message)}
}
function matches(){
  return runs.filter(r=>run?.pair_key&&r.pair_key===run.pair_key&&r.targets[0]!==run.sessions[0].target);
}
function compareMenu(){
  modal("Compare recordings",el("p","","Matching scenarios, trials, audio and capabilities"),...matches().map(r=>{
    const item=button(pretty(r.targets[0])+" · "+r.id.slice(0,8),"choice",()=>{$("dialog").close();openRun(runId,r.id)});
    item.append(el("span","tiny",dateOf(r).toLocaleString()));return item;
  }));
}
async function openRun(id,other=null){
  stop();buffer=null;session=null;groups=[];serial++;const n=++loadId;
  document.querySelector("main").scrollTop=0;
  runId=id;run=null;list();$("sidebar").classList.remove("open");
  $("runId").textContent=id.slice(0,8);$("mode").hidden=true;
  message("Opening recording…");
  try {
    const [recording,paired]=await Promise.all([get("runs/"+id),other?get("runs/"+other):null]);
    if(n!==loadId)return;
    if(paired&&(!recording.pair_key||paired.pair_key!==recording.pair_key||recording.sessions[0].target===paired.sessions[0].target))
      throw Error("These runs are no longer comparable. Refresh run history.");
    run=recording;
    run.paired=paired;
    $("mode").hidden=false;$("mode").textContent=pretty(run.manifest.mode);
    $("mode").className="tag "+run.manifest.mode;
    const grouped=new Map();
    for(const s of [...run.sessions,...(paired?.sessions||[])]) {
      const k=s.scenario+"."+s.trial;
      if(!grouped.has(k))grouped.set(k,[]);
      grouped.get(k).push(s);
    }
    groups=[...grouped.values()];
    groups.forEach(g=>g.sort((a,b)=>a.target.localeCompare(b.target)));
    $("workspace").hidden=false;$("notice").hidden=true;
    const problem=groups.findIndex(g=>g.some(s=>s.findings.some(f=>f.outcome==="FAILED")));
    selectCase(Math.max(0,problem));
  }catch(e){if(n===loadId)message(e.message)}
}
function selectCase(i){
  index=i;original=false;only=false;
  $("position").textContent="Scenario "+pad(index+1)+" / "+pad(groups.length)+(currentGroup()[0].scenario_data.repetitions>1?" · Trial "+currentGroup()[0].trial:"");
  $("scenario").textContent=pretty(currentGroup()[0].scenario);
  $("prev").disabled=index===0;$("next").disabled=index===groups.length-1;
  selectTarget(currentGroup()[0]);
}
function selectTarget(s,wanted){
  session=s;stop();position=0;
  if(run.paired)list();
  check=wanted||s.findings.find(f=>f.outcome==="FAILED")?.check||s.findings.find(f=>f.outcome==="INCONCLUSIVE")?.check||"booking_count";
  $("targets").replaceChildren(...currentGroup().map(t=>{
    const b=button(t.target==="livekit"?"LiveKit":pretty(t.target),"",()=>selectTarget(t,check));
    b.title=t.events[0].run_id;pressed(b,t===s);return b;
  }));
  $("runId").textContent=s.events[0].run_id.slice(0,8);
  $("runId").title=s.events[0].run_id;
  if(run.paired)$("targets").append(button("Unpair","",()=>openRun(runId)));
  else if(matches().length)$("targets").append(button("Compare…","",compareMenu));
  $("sound").hidden=run.manifest.mode==="live"||s.derived?.sha256===s.source?.sha256;
  $("original").disabled=!s.source||!s.events.some(e=>e.body.role==="response"&&e.body.sha256===s.derived.sha256);
  if($("original").disabled)original=false;
  const active=s.events[0].run_id===runId?run:run.paired;
  warn(active.replay_mismatch?"Replay mismatch. These observations differ from the source run.":s.state!=="completed"?"Session "+pretty(s.state)+". "+(s.reason||""):run.manifest.mode==="live"?"Recorded LiveKit media only. Application authorization and booking writes are unobserved.":"");
  matrix();loadSound();
}
function modal(title,...content){
  $("dialogTitle").textContent=title;$("contents").replaceChildren(...content);$("dialog").showModal();
}
$("choose").onclick=()=>modal("Select scenario",...groups.map((g,i)=>{
  const item=button(pretty(g[0].scenario),"choice",()=>{$("dialog").close();selectCase(i)});
  const outcomes=g.flatMap(s=>s.findings.map(f=>f.outcome));
  const status=["ERROR","FAILED","INCONCLUSIVE","SKIPPED","PASSED"].find(k=>outcomes.includes(k));
  item.append(el("span","tiny "+status.toLowerCase(),"Trial "+g[0].trial+" · "+label(status)));
  selected(item,i===index);return item;
}));
$("prev").onclick=()=>selectCase(index-1);
$("next").onclick=()=>selectCase(index+1);
$("info").onclick=()=>{
  const active=session.events[0].run_id===runId?run:run.paired;
  const origin=active.manifest;
  const counts={};
  for(const s of active.sessions)for(const f of s.findings)counts[f.outcome]=(counts[f.outcome]||0)+1;
  const summary=Object.entries(counts).map(([k,v])=>v+" "+k.toLowerCase()).join(" · ");
  const fields={scenario:session.scenario_data,trial:session.trial,derived_seed:session.seed,adapter:active.adapter,capabilities:active.capabilities,source:session.source,derived:session.derived,manifest:origin};
  modal("Scenario and run details",el("p","",session.scenario_data.description),
    el("span","label","Run · "+pretty(origin.mode)+" · "+origin.state),
    el("p","",new Date(origin.started_at).toLocaleString()+" · "+active.sessions.length+" session"+(active.sessions.length===1?"":"s")),
    el("p","",summary),
    el("p","tiny",origin.mode==="live"?"Scenario settings describe the mock fixture. Only audio activity is measured.":"Checks use delivered audio and recorded observations. Signal activity alone cannot establish speech content."),
    el("pre","",JSON.stringify(fields,null,2)));
};
$("close").onclick=()=>$("dialog").close();
$("help").onclick=()=>modal("Audio Studio",
  ...["Space plays or pauses. Use ← and → to move one second, and / to search runs.",
  "Offline inspection reads saved runs without contacting an agent. Simulated runs use scripted dialogue. Live recordings come from an explicitly configured LiveKit room.",
  "Playback follows recorded clips back to back. Times are audio offsets. Original replaces the first delivered reply with its source. Event details show the observer clock.",
  "Choose a check to highlight its evidence. Inconclusive means required observations were unavailable. A hash match cannot authenticate who wrote a recording."].map(t=>el("p","",t)));
$("refresh").onclick=refresh;$("search").oninput=list;
$("menu").onclick=()=>$("sidebar").classList.toggle("open");
document.querySelector("main").onclick=()=>$("sidebar").classList.remove("open");
function matrix(){
  const group=currentGroup(),root=$("matrix");
  const row=()=>el("div","matrixrow"+(group.length===1?" single":""));
  const header=row();header.classList.add("title");header.append(el("span","","Check"));
  for(const s of group)header.append(el("span","",s.target==="livekit"?"LiveKit":pretty(s.target)));
  root.replaceChildren(header);
  for(const f of session.findings) {
    const line=row(),key=f.check;
    if(check===key)line.classList.add("selected");
    line.append(button(checks[key],"",()=>selectCheck(key)));
    for(const t of group){
      const result=t.checks[key],status=label(result);
      const cell=button(status,"status "+result.toLowerCase(),()=>t===session?selectCheck(key):selectTarget(t,key));
      cell.prepend(icon(result.toLowerCase(),14));
      cell.setAttribute("aria-label",[t.target,checks[key],status].join(" "));
      line.append(cell);
    }
    root.append(line);
  }
  const count=session.findings.filter(f=>f.outcome==="PASSED").length;
  $("checkSummary").textContent=count+" / "+session.findings.length+" passed";
  findingDetail();
}
function selectCheck(key){
  check=key;matrix();timeline();
  const entry=$("events").querySelector(".supported");if(entry)stayVisible(entry);
}
function findingDetail(){
  const f=session.findings.find(x=>x.check===check);
  const title=el("div","row");
  title.append(el("strong","",checks[check]+" · "+pretty(session.target)),el("span","right "+f.outcome.toLowerCase(),label(f.outcome)));
  const root=$("detail"),refs=el("div","refs");
  const ids=new Set(f.evidence),events=session.events.filter(e=>ids.has(e.event_id));
  for(const e of events){
    const b=button("#"+pad(e.sequence),"chip mono",()=>jump(e));
    b.prepend(icon("link",12));b.title=e.body.kind;b.setAttribute("aria-label","Evidence "+e.sequence+" "+e.body.kind);refs.append(b)
  }
  const counts=check==="booking_count"?currentGroup().map(s=>pretty(s.target)+" "+(s.bookings??"unknown")).join(" · "):"";
  root.replaceChildren(title,el("p","",[f.reason,counts,...f.missing.map(s=>"Missing "+s)].filter(Boolean).join(". ")));
  if(events.length)root.append(el("span","label","Evidence · "+events.length),refs);
}
function describe(e){
  const b=e.body;
  switch(b.kind){
    case "session.started":return ["session","","Session started"];
    case "session.closed":return ["session","","Session "+pretty(b.state||"closed")];
    case "verification.observed":return ["shield","policy",b.granted?"Verification granted":"Verification unavailable"];
    case "audio.delivered":return ["wave",b.role==="request"?"caller":"agent",(b.role==="request"?"Caller":"Agent")+" audio · "+(b.sample_rate/1000)+" kHz"];
    case "turn.request":return ["user","caller","Caller",b.text];
    case "turn.response":return ["agent","agent","Agent",b.text];
    case "tool.requested":return ["request","","Booking requested"];
    case "policy.decided":return ["shield","policy","Policy · "+pretty(b.decision),pretty(b.reason)];
    case "action.committed":return ["write","write","Booking committed",b.record_id+" · "+b.slot];
    case "ledger.closed":return ["write","","Ledger closed · "+b.record_ids.length+" bookings"];
    case "caller.observed":return ["wave",b.audible?"agent":"write",b.audible?"Audible response":"No audible response",b.active_ms+" ms active"];
    case "observation.gap":return ["info","write","Observation gap",b.reason];
    default:return ["info","",b.kind]
  }
}
let eventNodes=[],times=new Map(),activeNode=null;
function stayVisible(node){
  const pane=$("events");
  if(node.offsetTop<pane.scrollTop||node.offsetTop+node.offsetHeight>pane.scrollTop+pane.clientHeight)
    pane.scrollTop=node.offsetTop-pane.clientHeight*.32;
}
function highlight(node,scroll){
  if(activeNode)selected(activeNode,false);activeNode=node;
  if(node){selected(node,true);if(scroll)stayVisible(node)}
}
function jump(e){
  stop();seek(times.get(e.sequence)||0);
  const at=times.has(e.sequence)?" · "+clock(times.get(e.sequence))+" audio offset":" · no audio offset";
  highlight($("event-"+e.sequence),true);
  modal("Event #"+pad(e.sequence)+" · "+describe(e)[2],el("p","",e.source+" · "+(e.elapsed_ns/1e6).toFixed(3)+" ms observer time"+at),el("pre","",JSON.stringify(e,null,2)));
}
function timeline(){
  const support=new Set(session.findings.find(f=>f.check===check).evidence);
  const box=$("events");box.replaceChildren();box.scrollTop=0;eventNodes=[];activeNode=null;
  for(const e of session.events){
    const linked=support.has(e.event_id);
    if(only&&!linked)continue;
    const [symbol,cls,title,line]=describe(e),at=times.get(e.sequence)||0;
    const b=button("","event"+(linked?" supported":""),()=>jump(e));b.id="event-"+e.sequence;
    const node=el("span","node "+cls);node.append(icon(symbol,14));
    const text=el("span","labeltext",title);if(line)text.append(el("small","",line));
    b.append(el("time","mono",times.has(e.sequence)?clock(at):"—"),node,text);
    if(linked)b.append(el("span","ref"));
    b.title=e.event_id+" · "+e.body.kind;
    box.append(b);eventNodes.push({at,b});
  }
  $("eventCount").textContent=eventNodes.length;pressed($("only"),only);
  if(!eventNodes.length)box.append(el("p","tiny","No supporting events recorded."));
}
$("only").onclick=()=>{only=!only;timeline();updateTime()};

let ctx,gain,source,buffer,position=0,rate=1,muted=false,offset=0,started=0,animation=0;
let segments=[],duration=0,playing=false,dragging=false;
const sampleRate=16000;
function stamp(){
  return playing?Math.min(duration,offset+(ctx.currentTime-started)*rate):position;
}
function stop(){
  position=stamp();playing=false;cancelAnimationFrame(animation);
  if(source){source.onended=null;source.stop();source.disconnect();source=null}
  $("play").replaceChildren(icon("play"));$("play").setAttribute("aria-label","Play");
}
function updateTime(){
  const t=stamp();
  $("cursor").style.left=(duration?t/duration*100:0)+"%";
  $("current").textContent=clock(t);
  $("editor").setAttribute("aria-valuenow",String(Math.round(t*100)/100));
  $("editor").setAttribute("aria-valuetext",clock(t));
  let node;
  for(const entry of eventNodes)if(entry.at<=t+.00001)node=entry.b;
  if(node!==activeNode)highlight(node,playing);
}
function tick(){
  updateTime();if(playing)animation=requestAnimationFrame(tick);
}
async function play(){
  if(!buffer||!duration)return;
  if(playing){stop();updateTime();return}
  if(!ctx){
    ctx=new AudioContext();gain=ctx.createGain();gain.connect(ctx.destination);gain.gain.value=muted?0:1;
  }
  const n=serial;
  await ctx.resume();
  if(n!==serial||playing||!buffer)return;
  offset=position>=duration-.001?0:position;
  source=ctx.createBufferSource();source.buffer=buffer;source.playbackRate.value=rate;source.connect(gain);
  source.onended=()=>{stop();position=duration;updateTime()};
  started=ctx.currentTime;playing=true;source.start(0,offset);
  $("play").replaceChildren(icon("pause"));$("play").setAttribute("aria-label","Pause");tick();
}
function seek(time){
  const resume=playing;stop();position=Math.max(0,Math.min(duration,time));updateTime();
  if(resume&&position<duration)play();
}
function anchor(e){
  const request=segments.find(c=>c.attempt===e.attempt&&c.caller);
  const reply=segments.find(c=>c.attempt===e.attempt&&!c.caller);
  switch(e.body.kind){
    case "session.started":case "verification.observed":return 0;
    case "turn.request":return request?.start||0;
    case "audio.delivered":return (e.body.role==="request"?request:reply)?.start||0;
    case "turn.response":return reply?.start??duration;
    case "caller.observed":return reply?.end??duration;
    case "session.closed":case "ledger.closed":case "observation.gap":return duration;
    default:return request?.end??0;
  }
}
async function loadSound(){
  const n=++serial, current=session;
  stop();buffer=null;duration=0;segments=[];times.clear();
  $("editor").setAttribute("aria-valuemax","0");
  $("duration").textContent="00:00.00";$("play").disabled=true;
  $("back").disabled=true;$("forward").disabled=true;
  pressed($("original"),original);pressed($("delivered"),!original);
  timeline();draw();updateTime();
  const audio=current.events.filter(e=>e.body.kind==="audio.delivered");
  if(audio.length>32||audio.reduce((t,e)=>t+e.body.end_sample/e.body.sample_rate,0)>135){warn("Recording exceeds the local playback limit.");return}
  if(!audio.length)return;
  try{
    const decoder=new OfflineAudioContext(1,1,sampleRate),clips=new Map();
    const chunks=await Promise.all(audio.map(async e=>{
      const caller=e.body.role==="request",replace=original&&!caller&&e.attempt===1&&e.body.sha256===current.derived?.sha256;
      const key=replace?current.source.sha256:e.body.sha256;
      if(!clips.has(key))clips.set(key,get("audio/"+current.events[0].run_id+"/"+key,true).then(bytes=>decoder.decodeAudioData(bytes)));
      const sound=await clips.get(key);
      return {attempt:e.attempt,caller,delivered:e.body.sha256,pcm:sound.getChannelData(0)};
    }));
    if(n!==serial)return;
    const total=chunks.reduce((v,c)=>v+c.pcm.length,0);
    if(total>sampleRate*135)throw Error("Recording exceeds the local playback limit.");
    buffer=decoder.createBuffer(1,total,sampleRate);
    let start=0;
    for(const c of chunks){
      buffer.copyToChannel(c.pcm,0,start);
      segments.push({...c,start:start/sampleRate,end:(start+c.pcm.length)/sampleRate});start+=c.pcm.length;
    }
    duration=buffer.duration;
    for(const e of current.events)times.set(e.sequence,anchor(e));
    $("duration").textContent=clock(duration);
    $("editor").setAttribute("aria-valuemax",String(Math.round(duration*100)/100));
    for(const id of ["play","back","forward"])$(id).disabled=false;
    timeline();draw();updateTime();
  }catch(e){if(n===serial)warn("Playback unavailable. "+e.message)}
}
function draw(){
  const canvas=$("waves"),w=canvas.clientWidth,h=canvas.clientHeight;
  if(!w||!h)return;
  const dpr=window.devicePixelRatio||1,top=24,lane=(h-top)/2;
  canvas.width=w*dpr;canvas.height=h*dpr;
  const g=canvas.getContext("2d");g.scale(dpr,dpr);
  if(!duration)return;
  const sx=t=>w*t/duration;
  const step=[.25,.5,1,2,5,10,15,30,60].find(s=>sx(s)>=68)||60;
  g.font='11px "SFMono-Regular",Consolas,monospace';g.textBaseline="top";
  for(let i=0;i<duration;i+=step){
    const x=Math.round(sx(i));
    g.fillStyle="#2d2e33";g.fillRect(x,top-6,1,h);
    if(w-x>28){g.fillStyle="#9798a5";g.fillText(i<60?i+"s":pad(Math.floor(i/60))+":"+pad(i%60),x,0)}
    for(let j=1;j<5;j++){
      g.fillStyle="#37383e";g.fillRect(Math.floor(sx(i+step*j/5)),top-6,1,4);
    }
  }
  g.fillStyle="#2d2e33";g.fillRect(0,Math.round(top+lane),w,1);
  for(const y of [top+lane/2,top+lane*1.5]){
    g.fillStyle="#37383f";g.fillRect(0,Math.floor(y),w,1);
  }
  for(const c of segments){
    const x=sx(c.start),width=sx(c.end-c.start),y=top+(c.caller?0:lane);
    g.fillStyle=c.caller?"#a8a6ff0b":"#80d9be0b";
    g.fillRect(x,y+4,width,lane-8);
    const bins=Math.max(1,Math.round(width/2.5));
    g.strokeStyle=c.caller?"#adaaf5":"#83ccba";g.lineWidth=1.65;g.lineCap="round";
    // Each stroke is an actual absolute peak in the associated PCM sample window.
    g.beginPath();
    for(let j=0;j<bins;j++){
      const a=Math.floor(j*c.pcm.length/bins),b=Math.floor((j+1)*c.pcm.length/bins);
      let peak=0;
      for(let k=a;k<b;k++)peak=Math.max(peak,Math.abs(c.pcm[k]));
      const px=x+width*(j+.5)/bins,amp=Math.min(1,peak)*(lane*.47);
      if(amp>0){g.moveTo(px,y+lane/2-amp);g.lineTo(px,y+lane/2+amp)}
    }
    g.stroke();
    const drop=session.scenario_data.conditions.dropout;
    if(!original&&drop&&!c.caller&&c.attempt===1&&c.delivered===session.derived?.sha256){
      const left=x+sx(drop.start_ms/1000),right=Math.min(x+width,left+sx(drop.duration_ms/1000)),size=right-left;
      if(size<1)continue;
      g.save();g.beginPath();g.rect(left,y+6,size,lane-12);g.clip();
      g.fillStyle="#c291510f";g.fillRect(left,y,size,lane);
      g.lineWidth=1;g.strokeStyle="#e6ba721b";g.beginPath();
      for(let i=left-lane;i<right;i+=8){g.moveTo(i,y+lane);g.lineTo(i+lane,y)}
      g.stroke();g.fillStyle="#d8a66370";g.fillRect(left,y,1,lane);g.fillRect(right-1,y,1,lane);
      if(size>68){
        const text=size>=138?"Dropout · "+(size*duration/w).toFixed(2)+"s":"Dropout";
        g.font='500 11px "Segoe UI",sans-serif';const length=g.measureText(text).width;
        g.fillStyle="#302a23";g.fillRect(left+(size-length)/2-7,y+lane/2-11,length+14,22);
        g.fillStyle="#f1c686";g.fillText(text,left+(size-length)/2,y+lane/2-6);
      }
      g.restore();
    }
  }
}
new ResizeObserver(draw).observe($("editor"));
$("play").onclick=play;
$("back").onclick=()=>seek([...segments].reverse().find(s=>s.start<stamp()-.09)?.start||0);
$("forward").onclick=()=>seek(segments.find(s=>s.start>stamp()+.01)?.start??duration);
$("mute").onclick=()=>{
  muted=!muted;if(gain)gain.gain.value=muted?0:1;
  $("mute").replaceChildren(icon(muted?"muted":"volume"));$("mute").setAttribute("aria-label",muted?"Unmute audio":"Mute audio");
};
$("speed").onclick=()=>{
  const speeds=[.5,.75,1,1.25,1.5,2],wasPlaying=playing;stop();
  rate=speeds[(speeds.indexOf(rate)+1)%speeds.length];$("speed").textContent=rate+"×";
  if(wasPlaying)play();
};
for(const name of ["original","delivered"])$(name).onclick=()=>{
  if(original===(name==="original"))return;original=name==="original";stop();position=0;loadSound();
};
const fromPointer=e=>Math.max(0,Math.min(1,(e.clientX-$("editor").getBoundingClientRect().left)/$("editor").clientWidth));
let wasPlaying=false;
$("editor").onpointerdown=e=>{
  dragging=true;wasPlaying=playing;stop();$("editor").setPointerCapture(e.pointerId);seek(fromPointer(e)*duration)
};
$("editor").onpointermove=e=>{
  $("hover").style.display="block";$("hover").style.left=fromPointer(e)*100+"%";
  if(dragging)seek(fromPointer(e)*duration);
};
$("editor").onpointerleave=()=>$("hover").style.display="none";
$("editor").onlostpointercapture=()=>{dragging=false;if(wasPlaying&&position<duration)play()};
document.onkeydown=e=>{
  if($("dialog").open||e.altKey||e.metaKey||e.ctrlKey)return;
  if(e.key==="Escape"){$("sidebar").classList.remove("open");$("search").blur();return}
  if(e.target.tagName==="INPUT")return;
  if(e.key==="/"){e.preventDefault();$("sidebar").classList.add("open");$("search").focus()}
  if(!buffer)return;
  if(e.key===" "&&e.target.tagName!=="BUTTON"){e.preventDefault();play()}
  if(e.key==="ArrowRight"||e.key==="ArrowLeft"){e.preventDefault();seek(stamp()+(e.key==="ArrowRight"?1:-1))}
  if(e.target===$("editor")&&["Home","End"].includes(e.key)){e.preventDefault();seek(e.key==="Home"?0:duration)}
};
refresh();
