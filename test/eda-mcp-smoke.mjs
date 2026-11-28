import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { fileURLToPath } from 'node:url';
import { setTimeout as delay } from 'node:timers/promises';

const testDir = path.dirname(fileURLToPath(import.meta.url));
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pcb-workbench-mcp-'));
const sample = path.join(dir, 'sample');
const build = spawnSync(process.execPath, [path.join(testDir, 'eda-smoke.mjs'), '--out', sample],
  {encoding:'utf8', windowsHide:true});
assert.equal(build.status, 0, build.stderr);
const index = path.join(sample, 'ResistorLink', 'ai-resistor-link.eprj3');
const child = spawn(process.execPath, [path.join(testDir, '../eda/cli-mcp.mjs')],
  {windowsHide:true, stdio:['pipe','pipe','inherit']});
const responses = readline.createInterface({input:child.stdout})[Symbol.asyncIterator]();
const deadline = setTimeout(() => child.kill(), 120000);
let seq = 0;
async function request(method, params) {
  const id = ++seq;
  child.stdin.write(JSON.stringify({jsonrpc:'2.0', id, method, params}) + '\n');
  const {value,done} = await responses.next();
  assert.equal(done, false, 'MCP child ended unexpectedly');
  const item = JSON.parse(value);
  assert.equal(item.id, id);
  assert.equal(item.error, undefined, JSON.stringify(item.error));
  return item.result;
}
async function call(name,args={}) {
  const result = await request('tools/call', {name, arguments:args});
  assert.ok(!result.isError, result.content?.[0]?.text);
  return JSON.parse(result.content[0].text);
}
let session;
try {
  const init = await request('initialize',{protocolVersion:'2025-06-18', capabilities:{},
    clientInfo:{name:'eda-smoke',version:'1'}});
  child.stdin.write(JSON.stringify({jsonrpc:'2.0',method:'notifications/initialized'})+'\n');
  const listed = await request('tools/list',{});
  assert.ok(listed.tools.some(tool => tool.name === 'sessions'));
  const opened = await call('open_copy',{path:index});
  session = opened.sessionId;
  assert.equal(path.resolve(opened.path),index);
  const sessions = await call('sessions');
  const rows = Array.isArray(sessions) ? sessions : sessions.sessions;
  assert.ok(rows.some(item => item.sessionId === session));
  let name;
  for (let attempt = 0; attempt < 20 && !name; attempt++) {
    name = (await call('project',{session})).project;
    if (!name) await delay(600);
  }
  assert.equal(name,'ai-resistor-link');
  console.log(JSON.stringify({adapter:init.serverInfo.name,protocol:init.protocolVersion,
    toolCount:listed.tools.length, matchedOwnSession:true, project:name}));
} finally {
  try { if(session) await call('close_copy',{session}); }
  finally { clearTimeout(deadline); child.stdin.end(); }
}
