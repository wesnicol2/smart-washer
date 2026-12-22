"use strict";
const $ = id => document.getElementById(id);
const state = {status:null, snapshot:null, sessions:[], device:"", washer:null, session:"", view:null, devicesLoaded:false, selecting:false, selectionEpoch:0};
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
const devicePath=()=>"/api/devices/"+encodeURIComponent(state.device);
const recordingPath=id=>"/api/recordings/"+encodeURIComponent(id);
function display(value){return typeof value==="string"?JSON.stringify(value):JSON.stringify(value);}
function flatten(value,path="",out=[]){
  if(value!==null && typeof value==="object" && Object.keys(value).length){
    for(const [key,child] of Object.entries(value)) flatten(child,path?(Array.isArray(value)?path+"["+key+"]":path+"."+key):key,out);
  }else out.push([path||"(root)",display(value)]);
  return out;
}
function group(title, obj, filter, parent){
  const all=flatten(obj), fields=all.filter(([k,v])=>(k+" "+v).toLowerCase().includes(filter));
  if(!fields.length)return;
  const d=node("details");d.open=true;d.append(node("summary",title+" · "+fields.length+" fields"));
  const table=node("table"), head=node("tr");head.append(node("th","Field"),node("th","Reported value"));table.append(head);
  for(const [key,val] of fields){const tr=node("tr");tr.append(node("td",key),node("td",val));table.append(tr);}
  d.append(table);parent.append(d);
}
function renderSnapshot(){
  const parent=$("fields");parent.replaceChildren();
  if(!state.snapshot)return;
  const snap=state.snapshot, raw=snap.raw, filter=$("filter").value.toLowerCase();
  $("freshness").textContent="Received "+new Date(snap.receivedAt).toLocaleString()+" · "+snap.source+" · Source timestamps shown below";
  $("service-count").textContent=snap.capabilities.serviceCount;
  $("field-count").textContent=flatten(raw).length;
  $("raw").textContent=JSON.stringify(raw,null,2);
  const {services,...metadata}=raw;
  group("Device metadata",metadata,filter,parent);
  if(Array.isArray(services)){
    for(const [i,svc] of services.entries()){
      const title=(svc?.serviceType||"Unknown service")+" · "+(svc?.serviceId||i);
      group(title,svc,filter,parent);
    }
  }else if(services!==undefined)group("Services (unrecognized shape)",services,filter,parent);
  if(snap.capabilities.commandAdvertisements.length){
    const p=node("p","Supported commands are API advertisements only. No command has been verified or enabled.");
    parent.prepend(p);
  }
  if(!parent.children.length)parent.append(node("p","No matching fields."));
  $("snapshot-export").disabled=false;
}
function washerLabel(washer){
  return [washer.name||"Washer",washer.model].filter(Boolean).join(" · ");
}
function applyWasher(washer){
  const next=washer&&state.status?.connected.connected?washer.deviceId:"";
  if(state.device!==next){state.snapshot=null;clearSnapshot();}
  state.device=next;state.washer=washer;
  const select=$("device");
  if(next&&!Array.from(select.options).some(o=>o.value===next)){
    const option=node("option",washerLabel(washer));option.value=next;select.append(option);
  }
  select.value=next;
  $("washer-model").textContent=washer?(washer.model||washer.name):state.status?.targetModel||"GFW510SCN2WW";
  updateSelection();
}
async function getStatus(){
  if(state.selecting)return;
  const epoch=state.selectionEpoch,s=await api("/api/status");
  // Do not let an in-flight status response undo a new explicit selection.
  if(state.selecting||epoch!==state.selectionEpoch)return;
  state.status=s;
  $("source").textContent=s.source==="mock"?"Mock mode":s.connected.connected?"Select washer":"Not connected";
  $("connection").textContent=s.connected.message;
  $("authorize").hidden=s.source==="mock"||!s.connected.configured;
  $("authorize").textContent=s.connected.connected?"Reauthorize SmartHQ":"Authorize SmartHQ";
  $("disconnect").hidden=s.source==="mock"||!s.connected.connected;
  $("poll-info").textContent="Snapshots every "+s.pollSeconds+" seconds while recording, plus initial and final reads. Event streaming not implemented.";
  applyWasher(s.washer);
}
async function discover(){
  if(state.selecting)return;
  const epoch=state.selectionEpoch,data=await api("/api/devices");
  if(state.selecting||epoch!==state.selectionEpoch)return;
  state.devicesLoaded=true;const select=$("device");
  select.replaceChildren(node("option","Select household washer"));select.firstChild.value="";
  const entries=data.devices.filter(d=>typeof d.deviceId==="string");
  for(const d of entries){
    const option=node("option",[d.deviceName||d.nickname||d.deviceType||"Washer",d.modelNumber||d.model].filter(Boolean).join(" · "));
    option.value=d.deviceId;select.append(option);
  }
  applyWasher(data.washer);
  if(data.washer&&!entries.some(d=>d.deviceId===data.washer.deviceId)){
    notice("The saved household washer was not returned by SmartHQ. Verify the account or intentionally select a different washer.",true);
  }else if(state.device){
    if(!state.snapshot)await refresh();
  }else{
    notice(entries.length+" washer(s) returned. Select the household washer once.");
  }
}
function clearSnapshot(){ $("fields").replaceChildren(); $("raw").textContent="No snapshot loaded."; $("freshness").textContent="Select an appliance to see all available data."; $("field-count").textContent="—"; $("service-count").textContent="—"; $("snapshot-export").disabled=true; }
async function refresh(){
  const id=state.device;if(!id)return;const result=await api(devicePath());
  if(state.device!==id)return;state.snapshot=result;renderSnapshot();notice("Snapshot refreshed. No archive created.");
}
function updateSelection(){
  $("refresh").disabled=!state.device;
  $("start-record").disabled=!state.device||state.sessions.some(x=>x.status==="recording");
  $("record-device").textContent=state.device&&state.washer?"Household washer: "+washerLabel(state.washer):"Set up the household washer in Diagnostics.";
  $("history-diagnostics").hidden=Boolean(state.device);
  if(state.status && state.status.source!=="mock")$("source").textContent=state.device?"Read only":state.status.connected.connected?"Select washer":"Not connected";
}
const views={home:"home-view",cycles:"cycles-view",history:"recordings",diagnostics:"diagnostics-view"};
function routeFromLocation(){const name=location.hash.slice(1);return Object.hasOwn(views,name)?name:"home";}
function showView(name){
  if(!Object.hasOwn(views,name)||state.view===name)return;
  state.view=name;notice("");
  for(const [key,id] of Object.entries(views))$(id).hidden=key!==name;
  for(const b of document.querySelectorAll("[data-view]")){
    if(b.dataset.view===name)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current");
  }
  if(name==="history")run(loadRecords);
  if(name==="diagnostics"&&state.status?.connected.connected&&!state.devicesLoaded)run(discover);
}
function navigate(name){
  if(state.view!==name)history.pushState(null,"",name==="home"?"/":"/#"+name);
  showView(name);
}
for(const b of document.querySelectorAll("[data-view]"))b.onclick=()=>navigate(b.dataset.view);
window.addEventListener("popstate",()=>showView(routeFromLocation()));
window.addEventListener("hashchange",()=>showView(routeFromLocation()));
$("history-diagnostics").onclick=()=>navigate("diagnostics");
function action(label,fn){const b=node("button",label,"secondary");b.addEventListener("click",()=>run(fn));return b;}
async function loadRecords(){
  const result=await api("/api/recordings");state.sessions=result.recordings;const list=$("record-list");list.replaceChildren();
  updateSelection();
  if(!state.sessions.length)list.append(node("p","No recordings yet."));
  for(const s of state.sessions){
    const article=node("article");article.append(node("div",s.status.replaceAll("_"," ")+" · "+s.source,"record-title"),node("p",new Date(s.started_at).toLocaleString()+" · "+s.sample_count+" snapshots / "+s.error_count+" gaps"));
    const buttons=node("div",undefined,"record-actions");
    buttons.append(action("Inspect",async()=>{state.session=s.id;await loadDetails();}));
    if(s.status==="recording")buttons.append(action("Stop",async()=>{await api(recordingPath(s.id)+"/stop","POST");notice("Stopping; collecting final snapshot.");await loadRecords();}));
    else buttons.append(action("Delete",async()=>{if(!confirm("Delete this recording?"))return;await api(recordingPath(s.id),"DELETE");if(state.session===s.id){state.session="";$("detail-card").hidden=true;}await loadRecords();}));
    article.append(buttons);list.append(article);
  }
}
async function loadDetails(){
  if(!state.session)return;const id=state.session;const s=await api(recordingPath(id));if(state.session!==id)return;
  $("detail-card").hidden=false;$("record-meta").textContent=s.source+" · "+s.status+" · "+s.captureMethod;state.detailStatus=s.status;
  const parent=$("record-detail");parent.replaceChildren();
  let prev=null;
  for(const sample of s.samples){
    const d=node("details"),data=sample.payload;
    let label=sample.kind+" · "+new Date(sample.received_at).toLocaleString();
    if(data.raw){const flat=new Map(flatten(data.raw));if(prev){let changed=0;for(const [k,v] of flat)if(prev.get(k)!==v)changed++;for(const k of prev.keys())if(!flat.has(k))changed++;label+=" · "+changed+" field changes";}prev=flat;}
    d.append(node("summary",label),node("pre",JSON.stringify(data,null,2)));parent.append(d);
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
  await refresh();
});
$("refresh").onclick=()=>run(refresh);
$("authorize").onclick=()=>run(async()=>{if(state.status?.connected.connected&&!confirm("Reauthorize the shared SmartHQ connection for everyone?"))return;const d=await api("/api/auth/begin","POST");location.assign(d.url);});
$("disconnect").onclick=()=>run(async()=>{
  if(!confirm("Disconnect the shared washer for everyone?"))return;
  state.selectionEpoch++;state.selecting=true;
  try{await api("/api/auth/disconnect","POST");}finally{state.selecting=false;}
  state.devicesLoaded=false;
  $("device").replaceChildren(node("option","Select household washer"));$("device").firstChild.value="";
  await getStatus();notice("Household washer disconnected.");
});
$("snapshot-export").onclick=()=>location.assign(devicePath()+"/export");
$("filter").oninput=renderSnapshot;

$("reload-records").onclick=()=>run(loadRecords);
$("start-record").onclick=()=>run(async()=>{if(!state.device)return;$("start-record").disabled=true;try{const d=await api("/api/recordings","POST",{device_id:state.device});state.session=d.id;await loadRecords();await loadDetails();notice("Discovery recording started.");}finally{await loadRecords();}});
$("record-export").onclick=()=>{if(state.session)location.assign(recordingPath(state.session)+"/export");};
// Draft cycle preferences are deliberately browser-local. No command or provider
// API receives these values; the sample settings are not capability claims.
const DRAFT_KEY="smart-washer.draft-cycles.v1";
const EXAMPLES=[
  {id:"lights",name:"Wes' lights",mode:"Normal",temperature:"Warm",spin:"Medium",options:"Extra rinse",theme:"light",icon:"shirt"},
  {id:"darks",name:"Wes' darks",mode:"Normal",temperature:"Cold",spin:"Medium",options:"Extra rinse",theme:"dark",icon:"shirt"},
  {id:"towels",name:"Towels",mode:"Heavy duty",temperature:"",spin:"",options:"",theme:"neutral",icon:"towels"},
];
function readDrafts(){
  try{
    const raw=localStorage.getItem(DRAFT_KEY);
    if(raw!==null){
      const entries=JSON.parse(raw);
      if(Array.isArray(entries)&&entries.every(d=>d&&["id","name","mode","temperature","spin","options"].every(k=>typeof d[k]==="string")))return entries;
    }
  }catch{ /* Demo remains usable when browser storage is unavailable. */ }
  return EXAMPLES.map(d=>({...d}));
}
let drafts=readDrafts(), editingId=null;
function saveDrafts(next){
  try{localStorage.setItem(DRAFT_KEY,JSON.stringify(next));}
  catch{notice("Browser storage is unavailable. Draft not saved.",true);return false;}
  drafts=next;renderDrafts();return true;
}
function icon(name){
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  svg.setAttribute("class","icon");svg.setAttribute("aria-hidden","true");
  const use=document.createElementNS("http://www.w3.org/2000/svg","use");use.setAttribute("href","#i-"+name);svg.append(use);return svg;
}
function descriptions(draft){
  return [[draft.mode,draft.temperature].filter(Boolean).join(" · "),[draft.spin&&draft.spin+" spin",draft.options].filter(Boolean).join(" · ")].filter(Boolean);
}
function renderDrafts(){
  const grid=$("home-cards"),list=$("cycle-list");grid.replaceChildren();list.replaceChildren();
  for(const draft of drafts){
    const theme=["light","dark"].includes(draft.theme)?draft.theme:"neutral";
    const card=node("article",undefined,"cycle-card "+theme);
    const edit=node("button",undefined,"card-edit");edit.type="button";edit.setAttribute("aria-label","Edit "+draft.name);
    edit.append(icon(draft.icon==="towels"?"towels":"shirt"),node("h3",draft.name));
    const desc=descriptions(draft);
    for(const line of desc)edit.append(node("p",line));
    if(!desc.length)edit.append(node("p","Choose settings"));
    if(theme==="neutral")edit.append(node("p","Edit settings","edit-caption"));
    edit.onclick=()=>editDraft(draft.id);card.append(edit);
    if(theme!=="neutral"){
      const start=node("button",undefined,"start-button");start.type="button";start.disabled=true;
      start.setAttribute("aria-label","Start "+draft.name+" (not available)");start.title="Remote start has not been verified.";
      start.append(icon("play"),document.createTextNode("Start"));card.append(start);
    }
    grid.append(card);
    const entry=node("div",undefined,"cycle-list-item"),info=node("div");
    info.append(node("h3",draft.name),node("p",desc.join(" · ")||"No settings yet"));
    entry.append(info,action("Edit",()=>editDraft(draft.id)));list.append(entry);
  }
  const create=node("button",undefined,"cycle-card create-card");create.type="button";
  create.append(icon("plus"),node("h3","Create cycle"),node("p","Save a new preset"));
  create.onclick=()=>editDraft();grid.append(create);
  if(!drafts.length)list.append(node("p","No drafts yet. Create a cycle to get started."));
}
function editDraft(id=null){
  const d=drafts.find(item=>item.id===id);
  editingId=d?.id??null;navigate("cycles");notice("");
  $("form-title").textContent=d?"Edit cycle":"Create cycle";
  for(const key of ["name","mode","temperature","spin","options"])$("cycle-"+key).value=d?.[key]??"";
  $("cycle-delete").hidden=!d;$("cycle-form").hidden=false;
  $("cycle-name").focus({preventScroll:true});$("cycle-form").scrollIntoView({block:"nearest"});
}
$("home-add").onclick=()=>editDraft();
$("cycles-add").onclick=()=>editDraft();
$("cycle-cancel").onclick=()=>{$("cycle-form").hidden=true;editingId=null;};
$("cycle-form").onsubmit=event=>{
  event.preventDefault();
  const values=Object.fromEntries(["name","mode","temperature","spin","options"].map(k=>[k,$("cycle-"+k).value.trim()]));
  if(!values.name){notice("Enter a cycle name.",true);return;}
  const old=drafts.find(d=>d.id===editingId);
  const draft={id:old?.id??"draft-"+Date.now()+"-"+Math.random().toString(36).slice(2,8),theme:old?.theme??"neutral",icon:old?.icon??"shirt",...values};
  if(saveDrafts(old?drafts.map(d=>d.id===editingId?draft:d):[...drafts,draft])){
    $("cycle-form").hidden=true;editingId=null;notice("Draft saved on this browser.");navigate("home");
  }
};
$("cycle-delete").onclick=()=>{
  if(editingId&&confirm("Delete this draft cycle?")&&saveDrafts(drafts.filter(d=>d.id!==editingId))){
    $("cycle-form").hidden=true;editingId=null;notice("Draft deleted.");
  }
};
document.addEventListener("DOMContentLoaded",()=>{
  renderDrafts();
  const auth=new URLSearchParams(location.search).get("auth");
  if(auth)history.replaceState(null,"","/#diagnostics");
  showView(routeFromLocation());
  run(async()=>{
    try{await getStatus();}
    catch(error){$("source").textContent="Status unavailable";throw error;}
    if(state.view==="diagnostics"&&state.status.connected.connected&&!state.devicesLoaded)await discover();
    if(auth)notice(auth==="success"?"Authorization stored.":"Authorization failed; check callback configuration and try again.",auth!=="success");
  });
});
// A status read is local only. Other open browsers learn about household
// changes, and the server rejects any stale appliance ID regardless.
window.addEventListener("focus",()=>{if(!state.selecting)run(getStatus);});
setInterval(()=>{if(!document.hidden&&!state.selecting)run(getStatus);},10000);
setInterval(()=>{
  if(state.view==="history")run(async()=>{
    await loadRecords();
    const session=state.sessions.find(s=>s.id===state.session);
    if(session&&(session.status==="recording"||session.status!==state.detailStatus))await loadDetails();
  });
},5000);
