// Stdio compatibility for desktops whose native --mcp reports MCP_NOT_SUPPORTED.
import readline from 'node:readline';
import path from 'node:path';
import CLI from './generator/scripts/lib/cli.js';

const bin = CLI.findCli();
if (!bin) throw new Error('Set LCEDA_PRO_CLI to the installed desktop executable.');
const str = { type: 'string', minLength: 1 };
function tool(name, description, properties = {}) {
  return { name, description, inputSchema: {
    type: 'object', properties, required: Object.keys(properties), additionalProperties: false
  } };
}
const tools = [
  tool('doctor', 'Read the native desktop service status.'),
  tool('sessions', 'List editor sessions with project paths and titles.'),
  tool('open_copy', 'Open a specified working copy in a new headless session.', { path: str }),
  tool('project', 'Read current project name and document information.', { session: str }),
  tool('invoke', 'Run a short editor API snippet in an explicitly selected session.', { session: str, code: str }),
  tool('close_copy', 'Close a headless session created by this server.', { session: str })
];
const owned = new Set();
function runTool(name, args) {
  const entry = tools.find(item => item.name === name);
  if (!entry) throw new Error('Unknown tool.');
  if (!args || typeof args !== 'object' || Array.isArray(args)) throw new Error('Expected object arguments.');
  for (const key of entry.inputSchema.required) {
    if (typeof args[key] !== 'string' || !args[key].trim()) throw new Error('Missing argument ' + key);
  }
  if (Object.keys(args).some(key => !(key in entry.inputSchema.properties))) throw new Error('Unknown argument.');
  let argv;
  switch (name) {
    case 'doctor': argv = ['doctor']; break;
    case 'sessions': argv = ['session', 'list']; break;
    case 'open_copy':
      if (!path.isAbsolute(args.path) || !/\.eprj3$/i.test(args.path)) throw new Error('An absolute .eprj3 path is required.');
      argv = ['open', '--path', args.path, '--headless', 'true']; break;
    case 'project':
      argv = ['invoke', '--session', args.session, '--code',
        'const p=await eda.dmt_Project.getCurrentProjectInfo(); const d=await eda.dmt_SelectControl.getCurrentDocumentInfo(); return {project:p && p.friendlyName,document:d && d.uuid};', '--timeout', '60000']; break;
    case 'invoke': argv = ['invoke', '--session', args.session, '--code', args.code, '--timeout', '60000']; break;
    case 'close_copy':
      if (!owned.has(args.session)) throw new Error('This server did not open that session.');
      argv = ['session', 'close', '--session', args.session, '--destroy', 'true']; break;
  }
  const response = CLI.run(bin, argv);
  if (!response.ok) throw new Error(JSON.stringify(response.error));
  if (name === 'open_copy') owned.add(response.value.sessionId);
  if (name === 'close_copy') owned.delete(args.session);
  return response.value;
}
function send(id, payload) {
  process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id, ...payload }) + '\n');
}
const versions = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'];
for await (const line of readline.createInterface({ input: process.stdin })) {
  if (!line.trim()) continue;
  let msg;
  try { msg = JSON.parse(line); }
  catch { send(null, { error: {code: -32700, message: 'Parse error'} }); continue; }
  if (msg.jsonrpc !== '2.0' || typeof msg.method !== 'string') {
    send(msg.id ?? null, {error:{code:-32600, message:'Invalid request'}}); continue;
  }
  if (!Object.hasOwn(msg, 'id')) continue;
  switch (msg.method) {
    case 'initialize': {
      const requested = msg.params?.protocolVersion;
      send(msg.id, { result: { protocolVersion: versions.includes(requested) ? requested : versions[0],
        serverInfo: { name: 'lceda-desktop-cli', version: '1.0.0' }, capabilities: { tools: {} } } });
      break;
    }
    case 'ping': send(msg.id, { result: {} }); break;
    case 'tools/list': send(msg.id, { result: { tools } }); break;
    case 'tools/call':
      try {
        const result = runTool(msg.params?.name, msg.params?.arguments ?? {});
        send(msg.id, {result:{content:[{type:'text', text:JSON.stringify(result)}]}});
      } catch (error) {
        send(msg.id, {result:{isError:true, content:[{type:'text', text:error.message}]}});
      }
      break;
    default: send(msg.id, { error: { code: -32601, message: 'Method not found' } });
  }
}
for (const session of owned) CLI.closeSession(bin, session);
