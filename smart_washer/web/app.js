"use strict";
const $ = id => document.getElementById(id);
const state = {status:null, sessions:[], device:"", washer:null, session:"", view:null, discoveryAttempted:false, discovering:false, selecting:false, selectionEpoch:0, recordEpoch:0, detailEpoch:0, recordListKey:null};
function node(tag, text, cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function notice(text, error=false) { $("notice").textContent=text; $("notice").className=error?"error":""; $("notice").hidden=!text; }
async function api(path, method="GET", body) {
  const options={method, headers:{"X-Washer-Action":"1"}, cache:"no-store"};
  if(body!==undefined){options.headers["Content-Type"]="application/json"; options.body=JSON.stringify(body);}
  const res=await fetch(path,options);
  const data=await res.json();
  if(!res.ok)throw new Error(data.error || (typeof data.detail==="string"?data.detail:"Request failed."));
  return data;
}
async function run(fn){try{await fn();}catch(e){notice(e.message,true);}}
const recordingPath=id=>"/api/recordings/"+encodeURIComponent(id);
function display(value){return JSON.stringify(value);}
function flatten(value,path="",out=[]){
  if(value!==null && typeof value==="object" && Object.keys(value).length){
    for(const [key,child] of Object.entries(value)) flatten(child,path?(Array.isArray(value)?path+"["+key+"]":path+"."+key):key,out);
  }else out.push([path||"(root)",display(value)]);
  return out;
}
function washerLabel(washer){
  return [washer.name||"Washer",washer.model].filter(Boolean).join(" · ");
}
function applyWasher(washer){
  const next=washer&&state.status?.connected.connected?washer.deviceId:"";
  state.device=next;state.washer=washer;
  const select=$("device");
  if(next&&!Array.from(select.options).some(o=>o.value===next)){
    const option=node("option",washerLabel(washer));option.value=next;select.append(option);
  }
  select.value=next;
  $("washer-model").textContent=washer?(washer.model||washer.name):state.status?.targetModel||"GFW510SCN2WW";
  if(state.status?.source!=="mock")$("source").textContent=next?"Read only":state.status?.connected.connected?"Select washer":"Not connected";
  $("history-settings").hidden=Boolean(next);
  $("history-settings").textContent=state.status?.connected.connected?"Select washer":"Connect washer";
}
async function getStatus(){
  if(state.selecting)return;
  const epoch=state.selectionEpoch;
  let s;
  try{s=await api("/api/status");}
  catch(error){
    if(!state.selecting&&epoch===state.selectionEpoch){
      $("source").textContent="Status unavailable";
      $("monitor-message").textContent="Recording status unavailable.";
    }
    throw error;
  }
  // Do not let an in-flight status response undo a new explicit selection.
  if(state.selecting||epoch!==state.selectionEpoch)return;
  const wasConnected=state.status?.connected.connected, hadWasher=Boolean(state.device);
  if(wasConnected!==s.connected.connected){
    state.discoveryAttempted=false;
    $("device").replaceChildren(node("option","Select household washer"));
    $("device").firstChild.value="";
  }
  state.status=s;
  $("source").textContent=s.source==="mock"?"Mock mode":s.connected.connected?"Select washer":"Not connected";
  $("connection").textContent=s.connected.message;
  $("authorize").hidden=s.source==="mock"||!s.connected.configured;
  $("authorize").textContent=s.connected.connected?"Reauthorize SmartHQ":"Authorize SmartHQ";
  $("disconnect").hidden=s.source==="mock"||!s.connected.connected;
  $("selection-controls").hidden=!s.connected.connected;
  renderMonitor(s);
  applyWasher(s.washer);
  if(hadWasher&&!state.device)state.discoveryAttempted=false;
  if(!hadWasher&&state.device&&wasConnected!==undefined)notice("");
  if(state.view==="settings"&&s.connected.connected&&!state.discoveryAttempted&&!state.discovering){
    await discover();
  }
}
async function discover(){
  if(state.selecting||state.discovering||!state.status?.connected.connected)return;
  state.discoveryAttempted=true;state.discovering=true;$("devices").disabled=true;
  const epoch=state.selectionEpoch;
  try{
    const data=await api("/api/devices");
    if(state.selecting||epoch!==state.selectionEpoch||!state.status?.connected.connected)return;
    const select=$("device");
    select.replaceChildren(node("option","Select household washer"));select.firstChild.value="";
    const entries=data.devices.filter(d=>typeof d.deviceId==="string");
    for(const d of entries){
      const option=node("option",[d.deviceName||d.nickname||d.deviceType||"Washer",d.modelNumber||d.model].filter(Boolean).join(" · "));
      option.value=d.deviceId;select.append(option);
    }
    applyWasher(data.washer);
    if(data.washer&&!entries.some(d=>d.deviceId===data.washer.deviceId)){
      notice("The saved household washer was not returned by SmartHQ. Verify the account or intentionally select a different washer.",true);
    }else if(!state.device){
      notice(entries.length?"Select the household washer once.":"No washers returned by SmartHQ.",!entries.length);
    }
  }finally{state.discovering=false;$("devices").disabled=false;}
}
function renderMonitor(s){
  const monitor=s.monitor;
  $("monitor-message").textContent=monitor?.message||"Recording status unavailable.";
  $("poll-info").textContent=monitor?.lastCheckedAt?"Last check "+dateTime(monitor.lastCheckedAt):"";
}
const views={history:"recordings",settings:"settings-view"};
function routeFromLocation(){const name=location.hash.slice(1);return Object.hasOwn(views,name)?name:"history";}
function showView(name){
  if(!Object.hasOwn(views,name)||state.view===name)return;
  state.view=name;notice("");
  for(const [key,id] of Object.entries(views))$(id).hidden=key!==name;
  for(const b of document.querySelectorAll("[data-view]")){
    if(b.dataset.view===name)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
  }
  if(name==="history")run(loadRecords);
  if(name==="settings"&&state.status?.connected.connected&&!state.discoveryAttempted)run(discover);
}
function navigate(name){
  if(state.view!==name)history.pushState(null,"",name==="history"?"/":"/#"+name);
  showView(name);
}
for(const b of document.querySelectorAll("[data-view]"))b.onclick=()=>navigate(b.dataset.view);
window.addEventListener("popstate",()=>showView(routeFromLocation()));
window.addEventListener("hashchange",()=>showView(routeFromLocation()));
$("history-settings").onclick=()=>navigate("settings");
function action(label,fn){const b=node("button",label,"secondary");b.addEventListener("click",()=>run(fn));return b;}
function dateTime(value){
  const timestamp=Date.parse(value);
  return Number.isFinite(timestamp)?new Date(timestamp).toLocaleString():"Unknown time";
}
function autoRun(s){return s.origin==="automatic";}
function runTitle(s){
  if(!autoRun(s))return "Discovery session";
  const cycle=typeof s.cycle==="string"?s.cycle.replace(/^cloud\.smarthq\.type\.laundry\.cycle\./,""):"";
  const names={selfclean:"Self Clean",rinseandspin:"Rinse & Spin",rinseandspinonly:"Rinse & Spin",bulkybedding:"Bulky Bedding",quickwash:"Quick Wash",coldwash:"Cold Wash"};
  return names[cycle]||(cycle?cycle.charAt(0).toUpperCase()+cycle.slice(1).replaceAll("_"," "):"Unknown cycle");
}
function statusText(s){
  if(!autoRun(s)&&s.status==="completed")return "Recorded";
  const labels={recording:"Recording",completed:"Completed",failed:"Failed",interrupted:"Interrupted",uncertain:"Uncertain"};
  return labels[s.status]||String(s.status||"Unknown outcome").replaceAll("_"," ");
}
function accurateStart(s){return autoRun(s)&&(s.start_known===true||s.start_known===1);}
function durationText(s){
  if(!s.ended_at||!s.started_at)return "";
  const seconds=Math.floor((Date.parse(s.ended_at)-Date.parse(s.started_at))/1000);
  if(!Number.isFinite(seconds)||seconds<0)return "";
  const h=Math.floor(seconds/3600),m=Math.floor(seconds%3600/60),sec=seconds%60;
  const time=[h?h+"h":"",m?m+"m":"",!h&&!m?sec+"s":""].filter(Boolean).join(" ");
  const label=accurateStart(s)&&s.status==="completed"?"Duration":"Observed span";
  return label+": "+time;
}
function timing(s){
  const startLabel=!autoRun(s)?"Recorded from":accurateStart(s)?"Started":"First observed (start unknown)";
  const endLabel=autoRun(s)&&s.status==="completed"?"Finished":"Recorded until";
  const duration=durationText(s);
  return startLabel+" "+dateTime(s.started_at)+(s.ended_at?" · "+endLabel+" "+dateTime(s.ended_at):"")+(duration?" · "+duration:"");
}
function observations(samples,gaps){return samples+" snapshots · "+gaps+" recorded gaps";}
function runReason(s){return typeof s.reason==="string"?s.reason.replaceAll("_"," "):"";}
async function loadRecords(){
  const epoch=++state.recordEpoch,result=await api("/api/recordings");
  if(epoch!==state.recordEpoch)return;
  state.sessions=result.recordings;
  const key=JSON.stringify(state.sessions);
  if(state.recordListKey===key)return;
  state.recordListKey=key;
  const list=$("record-list");list.replaceChildren();
  if(!state.sessions.length)list.append(node("p","No recorded cycles yet."));
  if(state.session&&!state.sessions.some(s=>s.id===state.session)){
    state.session="";$("detail-card").hidden=true;
  }
  for(const s of state.sessions){
    const article=node("article");
    const title=node("div",undefined,"record-title");
    const badgeClass=!autoRun(s)?"status-legacy":s.status==="completed"?"status-completed":s.status==="recording"?"":"status-attention";
    title.append(node("h3",runTitle(s)),node("span",statusText(s),"pill "+badgeClass));
    article.append(title,node("p",timing(s)));
    const count=observations(s.sample_count,s.error_count);
    article.append(node("p",count+(autoRun(s)?"":" · Legacy manual recording")+(s.source==="mock"?" · Simulated":"")));
    if(runReason(s))article.append(node("p",runReason(s)));
    const buttons=node("div",undefined,"record-actions");
    buttons.append(action("Inspect",async()=>{
      if(state.session!==s.id){$("detail-card").hidden=true;$("record-detail").replaceChildren();}
      state.session=s.id;state.detailStatus=s.status;
      await loadDetails();
      if(state.session===s.id)$("detail-card").scrollIntoView({block:"start"});
    }));
    if(s.status!=="recording")buttons.append(action("Delete",async()=>{if(!confirm("Delete this recording?"))return;await api(recordingPath(s.id),"DELETE");if(state.session===s.id){state.session="";$("detail-card").hidden=true;}await loadRecords();}));
    article.append(buttons);list.append(article);
  }
}
async function loadDetails(){
  if(!state.session)return;
  const id=state.session,epoch=++state.detailEpoch,s=await api(recordingPath(id));
  if(state.session!==id||epoch!==state.detailEpoch)return;
  $("detail-card").hidden=false;$("detail-title").textContent=runTitle(s);
  const counts=s.samples.reduce((totals,sample)=>{totals[sample.kind==="error"?1:0]++;return totals;},[0,0]);
  $("record-meta").textContent=[statusText(s),timing(s),observations(...counts),s.captureMethod,runReason(s)].filter(Boolean).join(" · ");
  state.detailStatus=s.status;
  const parent=$("record-detail"),expanded=new Set(Array.from(parent.querySelectorAll("details[open]")).map(d=>d.dataset.index));
  parent.replaceChildren();
  let prev=null;
  for(const [i,sample] of s.samples.entries()){
    const d=node("details"),data=sample.payload;d.dataset.index=String(i);
    let label=sample.kind+" · "+dateTime(sample.received_at);
    if(data.raw){const flat=new Map(flatten(data.raw));if(prev){let changed=0;for(const [k,v] of flat)if(prev.get(k)!==v)changed++;for(const k of prev.keys())if(!flat.has(k))changed++;label+=" · "+changed+" field changes";}prev=flat;}
    d.append(node("summary",label));
    const render=()=>{if(d.open&&!d.querySelector("pre"))d.append(node("pre",JSON.stringify(data,null,2)));};
    d.addEventListener("toggle",render);d.open=expanded.has(d.dataset.index);render();
    parent.append(d);
  }
}
$("devices").onclick=()=>run(discover);
$("device").onchange=()=>run(async()=>{
  const select=$("device"),id=select.value;
  if(!id||id===state.device){select.value=state.device;return;}
  if(state.washer&&!confirm("Change the washer for everyone using this app?")){
    select.value=state.device;return;
  }
  state.selectionEpoch++;state.selecting=true;select.disabled=true;
  try{
    const result=await api("/api/washer","PUT",{device_id:id});
    applyWasher(result.washer);
  }catch(error){select.value=state.device;throw error;}
  finally{state.selecting=false;select.disabled=false;}
  await getStatus();
  notice("Household washer selected.");
});
$("authorize").onclick=()=>run(async()=>{if(state.status?.connected.connected&&!confirm("Reauthorize the shared SmartHQ connection for everyone?"))return;const d=await api("/api/auth/begin","POST");location.assign(d.url);});
$("disconnect").onclick=()=>run(async()=>{
  if(!confirm("Disconnect the shared washer for everyone?"))return;
  state.selectionEpoch++;state.selecting=true;
  try{await api("/api/auth/disconnect","POST");}finally{state.selecting=false;}
  state.discoveryAttempted=false;
  $("device").replaceChildren(node("option","Select household washer"));$("device").firstChild.value="";
  await getStatus();notice("Household washer disconnected.");
});

$("reload-records").onclick=()=>run(async()=>{await getStatus();await loadRecords();if(state.session)await loadDetails();});
$("record-export").onclick=()=>{if(state.session)location.assign(recordingPath(state.session)+"/export");};
document.addEventListener("DOMContentLoaded",()=>{
  const auth=new URLSearchParams(location.search).get("auth");
  if(auth)history.replaceState(null,"","/#settings");
  else if(location.hash&&!Object.hasOwn(views,location.hash.slice(1)))history.replaceState(null,"","/");
  showView(routeFromLocation());
  run(async()=>{
    await getStatus();
    if(auth)notice(auth==="success"?"Authorization stored.":"Authorization failed; check callback configuration and try again.",auth!=="success");
  });
});
// A status read is local only. Other open browsers learn about household
// changes, and the server rejects any stale appliance ID regardless.
window.addEventListener("focus",()=>{if(!state.selecting)run(getStatus);if(state.view==="history")run(loadRecords);});
setInterval(()=>{if(!document.hidden&&!state.selecting)run(getStatus);},10000);
setInterval(()=>{
  if(!document.hidden&&state.view==="history")run(async()=>{
    await loadRecords();
    const session=state.sessions.find(s=>s.id===state.session);
    if(session&&session.status!==state.detailStatus)await loadDetails();
  });
},5000);
