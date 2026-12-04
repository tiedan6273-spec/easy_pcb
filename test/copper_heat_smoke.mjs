import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

const base = new URL('../hardware/upstream/assets/', import.meta.url);
for (const file of ['geometry', 'model']) await import(new URL('layout-planner/src/js/'+file+'.js',base));
for (const file of ['constants','solver','vmodel','routes','vrules','current','thermal','emi','copper','analysis'])
  await import(new URL('layout-verifier/src/js/'+file+'.js',base));
const {analysis, vconst:C} = globalThis.LP;
const project = JSON.parse(readFileSync(new URL('hardware/fixture/layout.json',import.meta.url),'utf8'));
project.parts = project.parts.slice(0,2);
project.parts.forEach(p => p.pins.push({id:'G',side:'C'}));
project.nets[1].pins = [['R1','G'],['R2','G']];
project.verify.sources[0].gnd_pin = 'G';
const load = {net:'LINK',part:'R2',pin:'2',gnd_pin:'G',kind:'dc',i_avg_ma:1000,i_peak_ma:1000};
project.verify.thermal = [];
project.verify.stackup = {planes:[],cu_oz:[1,1,1,1],dielectric_mm:[0.12,0.8,0.3],dielectric_k_w_mk:0.3};
const nx=6, ny=3;
function stripe(y) {
  const bytes = [];
  for (let j=0;j<ny;j++) bytes.push(nx,0,j===y ? 255 : 0);
  return Buffer.from(bytes).toString('base64');
}
function net(name,l,y) {
  return {name, cov:{[l]:stripe(y)}, pads:[['R1',name==='GND'?'G':'1',l,.5,y+.5],['R2',name==='GND'?'G':'2',l,5.5,y+.5]],
    vias:[],segs:[[l,.5,y+.5,5.5,y+.5,1]]};
}
const pack = {kind:'copper-pack',source:'four-layer coupon',grid:{nx,ny,cell:1,x0:0,y0:0},layers:['F','I1','I2','B'],
  board:{outline:[[0,0],[6,0],[6,3],[0,3]]}, parts:[], cov:{power:{1:stripe(0)},ground:{3:stripe(2)}},
  nets:[net('LINK',1,0),net('GND',3,2)],checks:{}};
function run(loads,states) {
  project.verify.loads=loads;
  project.verify.current_states=states;
  analysis.init(project,pack);
  const current=analysis.current(0), thermal=analysis.thermal();
  assert.ok(!current.error, current.error);
  assert.deepEqual(thermal.missingCopper,[]);
  assert.ok(Math.abs(thermal.loss-thermal.P)<1e-6);
  return {current,thermal};
}
function close(actual,expected,tol=.001) { assert.ok(Math.abs(actual-expected) < tol, actual+' vs '+expected); }
const one=run([load]);
const rLoop=10*C.CU_RHO/(35e-6);
close(one.thermal.P,rLoop,1e-6);
close(one.current.peakDropV,rLoop,1e-6);
assert.equal(one.current.widthLimit.layer,2);
assert.equal(one.current.widthByLayer.length,2);
assert.equal(one.thermal.layerMaxC.length,4);
assert.ok(one.thermal.layerMaxC[1]>one.thermal.layerMaxC[0]);
close(one.current.widthLimit.need,.781,.002);
const thicker = analysis.thermal({stackup:{cu_oz:[2,2,2,2]}});
close(thicker.P/one.thermal.P,0.5);
const two=run([load,load],[{fraction:1,loads_ma:[1000,1000]}]);
close(two.thermal.P/one.thermal.P,4);
close(two.current.widthLimit.need,2.033,.003);
const separate=run([load,load],[{fraction:.5,loads_ma:[1000,0]},{fraction:.5,loads_ma:[0,1000]}]);
close(separate.thermal.P/one.thermal.P,1);
const pulse=run([load],[{fraction:.25,loads_ma:[2000]},{fraction:.75,loads_ma:[0]}]);
close(pulse.current.Irms,1); close(pulse.current.peakDropV,2*rLoop,1e-6);
close(pulse.thermal.P,one.thermal.P,1e-6);
const exported=analysis.report();
assert.equal(exported.loads[0].limiting_trace.layer,2);
assert.equal(exported.thermal.layer_max_c.length,4);
assert.deepEqual(exported.thermal.copper_w_by_layer,pulse.thermal.copperByLayerW);
delete project.verify.stackup.dielectric_mm; delete project.verify.stackup.dielectric_k_w_mk;
const zero=run([{...load,i_avg_ma:0,i_peak_ma:0}]);
assert.equal(zero.thermal.layerMaxC,null);
close(zero.thermal.P,0);
// The supply changes face at x=2.5. Its two-dimensional strips total five
// squares. The known barrel loss is split between the two contacted layers.
const bytes=values => Buffer.from(values.flatMap(v=>[1,0,v])).toString('base64');
const top=bytes(Array.from({length:nx*ny},(_,i)=>i<3 ? 255 : 0));
const bot=bytes(Array.from({length:nx*ny},(_,i)=>i>=2 && i<6 ? 255 : 0));
pack.nets[0].cov={0:top,3:bot};
pack.nets[0].pads[0][2]=0; pack.nets[0].pads[1][2]=3;
pack.nets[0].vias=[[2.5,.5,.5]];
pack.nets[0].segs=[[0,.5,.5,2.5,.5,1],[3,2.5,.5,5.5,.5,1]];
pack.cov.power={0:top,3:bot};
project.verify.stackup.copper_z_mm=[0,.12,.92,1.6];
project.verify.stackup.via_finished_hole_mm=.3;
project.verify.stackup.via_plating_um=25;
const vertical=run([load]);
const barrel=C.CU_RHO*1.6*1000/(Math.PI*.025*.325);
const sheet=C.CU_RHO/35e-6;
close(vertical.thermal.P,rLoop+barrel,2e-6);
close(vertical.thermal.copperByLayerW[0],2*sheet+barrel/2,2e-6);
console.log('PASS 逐层线宽、平均/峰值压降、RMS 铜损、共同回流、通孔损耗、分层稳态与报告');
