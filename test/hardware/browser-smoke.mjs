import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import assert from "node:assert/strict";

const root = fileURLToPath(new URL("../../", import.meta.url));
const edge = process.argv[2] || ["ProgramFiles(x86)", "ProgramFiles"].map(key =>
  join(process.env[key] || "", "Microsoft/Edge/Application/msedge.exe")).find(existsSync);
if (!edge) throw Error("请将 Edge 或 Chrome 的可执行文件路径作为第一个参数");
const profile = await mkdtemp(join(tmpdir(), "workbench-hardware-edge-"));
const child = spawn(edge, ["--headless=new", "--no-first-run", "--no-default-browser-check",
  "--disable-background-networking", "--disable-extensions", "--enable-unsafe-swiftshader",
  "--use-angle=swiftshader", "--remote-debugging-port=0", "--user-data-dir=" + profile,
  "about:blank"], {stdio:"ignore", windowsHide:true});
const exited = new Promise(resolve => child.once("exit", resolve));

async function evaluate(port, localPage, ready, expression) {
  const url = pathToFileURL(localPage).href;
  const target = await (await fetch("http://127.0.0.1:"+port+"/json/new?"+encodeURIComponent(url), {method:"PUT"})).json();
  const ws = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((ok,no) => {ws.onopen=ok;ws.onerror=no;});
  let id=0;
  const pending = new Map();
  ws.onmessage = ({data}) => {
    const msg=JSON.parse(data);
    if (pending.has(msg.id)) { pending.get(msg.id)(msg);pending.delete(msg.id); }
  };
  async function run(expr) {
    const n=++id;
    const msg=await new Promise((ok,no)=>{
      const timer=setTimeout(()=>{pending.delete(n);no(Error("浏览器命令超时"));},60000);
      pending.set(n,m=>{clearTimeout(timer);ok(m);});
      ws.send(JSON.stringify({id:n,method:"Runtime.evaluate",params:{expression:expr,returnByValue:true,awaitPromise:true}}));
    });
    if(msg.error || msg.result.exceptionDetails) throw Error(JSON.stringify(msg.error || msg.result.exceptionDetails));
    return msg.result.result.value;
  }
  try {
    let loaded=false;
    for(let i=0;i<100&&!loaded;i++){loaded=await run("!!window."+ready);if(!loaded)await delay(150);}
    assert(loaded, localPage+" 启动失败");
    console.error(ready+" page initialized");return await run(expression);
  } finally { ws.close();await fetch("http://127.0.0.1:"+port+"/json/close/"+target.id); }
}
try {
  let port;
  for(let i=0;i<150&&!port;i++){
    try { port=(await readFile(join(profile,"DevToolsActivePort"),"utf8")).split(/\r?\n/)[0]; }
    catch {await delay(100);}
  }
  assert(port,"浏览器调试端口未准备好");console.error("Edge ready");
  const assets=join(root,"hardware/upstream/assets");
  const layout=await evaluate(port, join(assets,"layout-planner.html"), "__LP_READY", `(async()=>{
    const a=LP.App;
    a.confirmBoard();const start=LP.model.snapshot(a.p);
    a.placePart('U1',{x:18,y:14,rot:0,side:'top'});
    const placed=LP.model.partByRef(a.p,'U1').placed;
    const satellites=a.p.satellites.filter(s=>s.placed).length;
    const saved={};a.download=(name,value)=>{saved[name.split('.').pop()]=value;};
    a.exportJSON();a.exportDXF();a.exportCSV();
    const valid=LP.model.validate(JSON.parse(saved.json)).length===0;
    a.undo();const undone=LP.model.snapshot(a.p)===start;
    await LP.ui.setView('3d');
    return {placed:!!placed,satellites,undone,valid,csv:saved.csv.includes('U1'),
      dxf:saved.dxf.includes('ENTITIES'),webgl:a.view==='3d'};
  })()`);
  console.error(JSON.stringify(layout));assert(layout.placed&&layout.satellites>0&&layout.undone&&layout.valid&&layout.csv&&layout.dxf&&layout.webgl,
    JSON.stringify(layout));
  const verify=await evaluate(port,process.argv[3] ? resolve(process.argv[3]) : join(assets,"layout-verifier.html"),
    "__LV_READY", `(async()=>{
    const a=LP.App;
    let report;
    const oldUrl=URL.createObjectURL,oldClick=HTMLAnchorElement.prototype.click;
    try {
      URL.createObjectURL=(blob)=>{if(blob.type==='application/json') report=blob;return oldUrl.call(URL,blob);};
      HTMLAnchorElement.prototype.click=()=>{};
      await a.exportReport();
    } finally {URL.createObjectURL=oldUrl;HTMLAnchorElement.prototype.click=oldClick;}
    await a.setView('3d');
    return {webgl:a.view==='3d',report:report?Object.keys(JSON.parse(await report.text())):[],
      stage:document.querySelector('#stage-badge').textContent};
  })()`);
  assert(verify.webgl&&verify.report.length>0, JSON.stringify(verify));
  console.log(JSON.stringify({layout,verify}));
} finally {
  child.kill();
  await Promise.race([exited,delay(4000)]);
  if(dirname(resolve(profile))===resolve(tmpdir()) && basename(profile).startsWith("workbench-hardware-edge-")) {
    await rm(profile,{recursive:true,force:true,maxRetries:4,retryDelay:150}).catch(()=>{});
  }
}
