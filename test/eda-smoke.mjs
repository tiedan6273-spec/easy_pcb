import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import CLI from '../eda/generator/scripts/lib/cli.js';

const { values } = parseArgs({ options: { out: { type: 'string' }, native: { type: 'boolean' },
  'two-sheet': { type: 'boolean' } } });
const read = file => JSON.parse(fs.readFileSync(file, 'utf8'));
const write = (file, data) => fs.writeFileSync(file, JSON.stringify(data, null, 2) + '\n');
const testDir = path.dirname(fileURLToPath(import.meta.url));
const fixture = path.join(testDir, values['two-sheet'] ? 'eda-two-sheet.json' : 'eda-sample.json');
const out = values.out ? path.resolve(values.out) : fs.mkdtempSync(path.join(os.tmpdir(), 'pcb-workbench-eda-'));
if (values.out) {
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.mkdirSync(out); // Exclusive: never use an existing directory as a test project.
}
console.log('Output:', out);
const project = path.join(out, 'ResistorLink');
const buildReport = path.join(out, 'build.json');
const build = spawnSync(process.execPath, [
  path.join(testDir, '../eda/generator/scripts/build.js'),
  '--design', fixture, '--dir', project, '--report', buildReport, '--quiet'
], { encoding: 'utf8', windowsHide: true });
assert.equal(build.status, 0, [build.error, build.stdout, build.stderr].join('\n'));
const report = read(buildReport);
assert.equal(report.audit.ok && report.netcheck.match, true);
assert.equal(report.netcheck.summary.schematic.pins, 4);
assert.deepEqual(report.validate, { errors: [], warnings: [] });
assert.equal(report.erc.errors.length + report.erc.warnings.length, 0);
assert.equal(report.drc.errors + report.drc.warnings, 0);
assert.deepEqual(report.drc.counts, { pads: 4, tracks: 4, vias: 2, pours: 0 });
const pinMap = Object.fromEntries(read(fixture).parts.flatMap(part =>
  Object.entries(part.pins).map(([num, net]) => [part.id + '.' + num, net])));
const result = { fixture: path.basename(fixture), generated: true, offlinePinAudit: true,
  sheets: report.erc.stats.sheets.length, ports: report.schematic.ports,
  schematicSegments: report.schematic.segments, geometry: report.drc.counts };

function withSession(bin, index, work) {
  const session = CLI.openProject(bin, index, { headless: true });
  // Short inline snippets also work with desktop 4.1.60, which lacks --code-file.
  const invoke = script => {
    const response = CLI.run(bin, ['invoke', '--session', session, '--code', script, '--timeout', '60000'],
      { timeout: 70000 });
    assert.equal(response.ok, true, JSON.stringify(response.error));
    return response.value;
  };
  try {
    const projectName = invoke(`
      for (let i = 0; i < 75; i++) {
        const project = await eda.dmt_Project.getCurrentProjectInfo();
        if (project) return project.friendlyName;
        await new Promise(resolve => setTimeout(resolve, 500));
      }
      return null;
    `);
    assert.equal(projectName, 'ai-resistor-link');
    return work(invoke);
  }
  finally { CLI.closeSession(bin, session); }
}

function activate(call, uuid) {
  const id = JSON.stringify(uuid);
  const selected = call(`
    await eda.dmt_EditorControl.openDocument(${id});
    for (let i = 0; i < 30; i++) {
      const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();
      if (doc && doc.uuid === ${id}) return doc.uuid;
      await new Promise(resolve => setTimeout(resolve, 200));
    }
    return null;
  `);
  assert.equal(selected, uuid, 'Editor did not activate this sample document');
}

function editAndSave(call, docs) {
  for (const sheet of docs.sch) {
    activate(call, sheet);
    assert.notEqual(call('return await eda.sch_Document.save();'), false);
  }
  activate(call, docs.pcb);
  const counts = call(`
    const lines = eda.pcb_PrimitiveLine;
    const count = async () => (await lines.getAll('LINK', 1)).length;
    const before = await count();
    const mark = await lines.create('LINK', 1, 220, 195, 220, 215, 10);
    if (!mark) throw new Error('Test copper was not created');
    const afterWrite = await count();
    const saved = await eda.pcb_Document.save();
    return {id: mark.getState_PrimitiveId(), before, afterWrite, saved: saved !== false};
  `);
  assert.equal(counts.before, 1);
  assert.equal(counts.afterWrite, 2);
  assert.ok(counts.id && counts.saved);
  return counts;
}

function removeSavedLine(call, uuid, id) {
  activate(call, uuid);
  const result = call(`
    const api = eda.pcb_PrimitiveLine;
    const lines = await api.getAll('LINK', 1);
    const mark = lines.find(line => line.getState_PrimitiveId() === ${JSON.stringify(id)});
    if (!mark) throw new Error('Previously saved copper primitive was not found');
    if (!await api.delete(mark.getState_PrimitiveId())) throw new Error('Test copper could not be removed');
    const saved = await eda.pcb_Document.save();
    return {savedLineFound: true, afterReopen: lines.length, afterRemoval: (await api.getAll('LINK', 1)).length, saved: saved !== false};
  `);
  assert.deepEqual(result, {savedLineFound: true, afterReopen: 2, afterRemoval: 1, saved: true});
  return result;
}

function nativeDoc(call, kind, uuid) {
  activate(call, uuid);
  const pins = call(`
    const raw = ${kind === 'pcb' ? "await eda.pcb_Net.getNetlist()" :
      "(await (await eda.sch_ManufactureData.getNetlistFile('smoke', 'JLCEDA')).text())"};
    const nets = JSON.parse(raw);
    const pins = {};
    for (const part of Object.values(nets.components || {})) {
      const ref = part.props && part.props.Designator;
      if (!ref) continue;
      for (const [pin, info] of Object.entries(part.pinInfoMap || {})) pins[ref + '.' + pin] = info.net;
    }
    return pins;
  `);
  const rules = call(`return await eda.${kind}_Drc.check(true, false, true);`);
  const geometry = kind === 'pcb' ? call(`return {
      linkTracks: (await eda.pcb_PrimitiveLine.getAll('LINK')).length,
      returnTracks: (await eda.pcb_PrimitiveLine.getAll('RETURN')).length,
      vias: (await eda.pcb_PrimitiveVia.getAll()).length
    };`) : null;
  assert.deepEqual(pins, pinMap, kind + ' native pin map');
  assert.ok(Array.isArray(rules), kind + ' rule details unavailable');
  return {pins, rules, geometry};
}

if (values.native) {
  const bin = CLI.findCli();
  assert.ok(bin, 'Set LCEDA_PRO_CLI to the desktop executable.');
  const index = path.join(project, 'ai-resistor-link.eprj3');
  const profile = read(index).profile;
  const docs = { sch: Object.keys(profile.sheets), pcb: Object.keys(profile.pcbs)[0] };
  const initial = withSession(bin, index, call => editAndSave(call, docs));
  const cleanup = withSession(bin, index, call => removeSavedLine(call, docs.pcb, initial.id));
  const edit = { before: initial.before, afterWrite: initial.afterWrite, ...cleanup };
  const sch = withSession(bin, index, call => {
    for (const sheet of docs.sch) activate(call, sheet);
    return nativeDoc(call, 'sch', docs.sch.at(-1));
  });
  const pcb = withSession(bin, index, call => nativeDoc(call, 'pcb', docs.pcb));
  const data = { sch, pcb };
  write(path.join(out, 'native.json'), data);
  assert.deepEqual(data.pcb.geometry, { linkTracks: 1, returnTracks: 3, vias: 2 });
  const pcbRules = data.pcb.rules.flatMap(group => (group.list || [])
    .flatMap(sub => (sub.list || []).map(issue => issue.ruleName)));
  result.native = { editor: CLI.versionOf(bin).raw, edit, reopened: true, pins: data.pcb.pins,
    schematicRuleGroups: data.sch.rules.length, pcbRuleGroups: data.pcb.rules.length,
    pcbRules, pcbDrcClean: data.pcb.rules.length === 0 };
  write(path.join(out, 'summary.json'), result);
  assert.equal(data.sch.rules.length, 0, 'Unexpected ERC result. See native.json');
  if (data.pcb.rules.length) {
    assert.equal(data.pcb.rules.length, 1, 'Unexpected PCB rule group. See native.json');
    assert.deepEqual(pcbRules, ['Import Changes'], 'Unexpected PCB DRC result. See native.json');
    console.warn('Native PCB DRC: 1 Import Changes. Review required; not cleared for fabrication.');
  }
}
write(path.join(out, 'summary.json'), result);
console.log(JSON.stringify(result, null, 2));
