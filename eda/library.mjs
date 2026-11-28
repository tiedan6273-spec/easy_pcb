import { parseArgs } from 'node:util';
import path from 'node:path';
import fs from 'node:fs';
import CLI from './generator/scripts/lib/cli.js';

const { values } = parseArgs({ options: { project: {type:'string'},
  lcsc: {type:'string'}, query: {type:'string'} } });
if (!values.project || !(Boolean(values.lcsc) !== Boolean(values.query))) {
  throw new Error('Usage: node eda/library.mjs --project COPY.eprj3 (--lcsc C25804 | --query PART)');
}
if (values.lcsc && !/^C\d+$/.test(values.lcsc)) throw new Error('Expected a supplier ID such as C25804.');
const project = path.resolve(values.project);
if (path.extname(project).toLowerCase() !== '.eprj3' || !fs.statSync(project).isFile()) throw new Error('Expected an .eprj3 project index.');
const bin = CLI.findCli();
if (!bin) throw new Error('Set LCEDA_PRO_CLI to the desktop executable.');
const session = CLI.openProject(bin, project);
try {
  const query = values.lcsc ?
    `await eda.lib_Device.searchByProperties({supplierId:${JSON.stringify(values.lcsc)}},library,undefined,undefined,10,1)` :
    `await eda.lib_Device.search(${JSON.stringify(values.query)},library,undefined,undefined,10,1)`;
  const code = `
    let ready;
    for (let i = 0; i < 60 && !ready; i++) {
      ready = await eda.dmt_Project.getCurrentProjectInfo();
      if (!ready) await new Promise(resolve => setTimeout(resolve, 450));
    }
    if (!ready) throw new Error('Project is not ready');
    const library = await eda.lib_LibrariesList.getSystemLibraryUuid();
    if (!library) throw new Error('System library unavailable');
    let rows;
    for (let attempt = 1; attempt <= 3; attempt++) {
      try { rows = ${query}; break; }
      catch (error) { if (attempt === 3) throw error; await new Promise(r => setTimeout(r, 800)); }
    }
    return rows.map(d => ({
      supplierId: d.otherProperty?.['Supplier Part'] || d.supplierId || null,
      manufacturerPart: d.otherProperty?.['Manufacturer Part'] || d.manufacturerId || d.name || null,
      footprint: d.footprintName || d.footprint?.name || null,
      deviceId: d.uuid || null, symbolId: d.symbolUuid || d.symbol?.uuid || null,
      footprintId: d.footprintUuid || d.footprint?.uuid || null
    }));
  `;
  const response = CLI.run(bin, ['invoke','--session',session,'--code',code,'--timeout','60000'], {timeout:75000});
  if (!response.ok) throw new Error(JSON.stringify(response.error));
  const items = values.lcsc ? response.value.filter(item => item.supplierId === values.lcsc) : response.value;
  console.log(JSON.stringify({query:values.lcsc || values.query, count:items.length, items},null,2));
} finally {
  CLI.closeSession(bin, session);
}
