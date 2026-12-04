import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import net from "node:net";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { setTimeout as sleep } from "node:timers/promises";
const bridge = fileURLToPath(new URL("../../hardware/bridge/bridge.mjs",import.meta.url));

async function availablePort(){
  const server=net.createServer();
  await new Promise((ok,no)=>server.once("error",no).listen(0,"127.0.0.1",ok));
  const {port}=server.address();await new Promise(ok=>server.close(ok));return port;
}
const wsPort=await availablePort();
let httpPort=await availablePort();
while(httpPort===wsPort) httpPort=await availablePort();
function start(args){
  return spawn(process.execPath,[bridge,...args],{env:{...process.env,LPIOT_WS_PORT:String(wsPort),
    LPIOT_HTTP_PORT:String(httpPort)},windowsHide:true,stdio:["pipe","pipe","pipe"]});
}
const mcp=start(["--mcp"]);
try{
  const lines=createInterface({input:mcp.stdout})[Symbol.asyncIterator]();
  async function request(id,method,params){
    mcp.stdin.write(JSON.stringify({jsonrpc:"2.0",id,method,params})+"\n");
    let timer;
    try {
      const line=await Promise.race([lines.next(),new Promise((_,no)=>{timer=setTimeout(()=>no(Error("MCP 超时")),9000);})]);
      return JSON.parse(line.value).result;
    } finally {clearTimeout(timer);}
  }
  const result=await request(1,"initialize",{protocolVersion:"2024-11-05",capabilities:{},clientInfo:{name:"smoke",version:"1"}});
  assert.equal(result.serverInfo.name,"lpiot-routing-check");
  const tools=await request(2,"tools/list",{});
  assert.deepEqual(tools.tools.map(t=>t.name).sort(),
    ["routing_check","routing_fix_apply","routing_fix_plan","routing_gate","routing_locate","routing_order"]);
  // Absence of an editor connection must be reported as a tool error.
  const offline=await request(3,"tools/call",{name:"routing_check",arguments:{}});
  assert(offline.isError);
  console.log("MCP initialize, 6 tools, disconnected response OK");
} finally {const stopped=new Promise(ok=>mcp.once("exit",ok));mcp.kill();await stopped;}
const http=start([]);
try {
  let status;
  for(let i=0;i<50&&!status;i++){
    try{status=await (await fetch("http://127.0.0.1:"+httpPort+"/health")).json();}
    catch{await sleep(80);}
  }
  assert.deepEqual(status,{ok:true,extension:false});
  console.log("HTTP health OK");
} finally {const stopped=new Promise(ok=>http.once("exit",ok));http.kill();await stopped;}
