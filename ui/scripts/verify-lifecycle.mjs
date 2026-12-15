// Browser contract test with an in-memory hypervisor boundary. Backend phase
// ordering and denied transitions are exercised separately in test_lifecycle.py.
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
import assert from 'node:assert/strict';
const root = await mkdtemp(join(tmpdir(), 'hv2pve-lifecycle-'));
const origin = 'http://127.0.0.1:18096';
const server = spawn('python3', ['../controller/ui_server.py', '--port', '18096', '--workspace-dir', root], {stdio:'ignore'});
const stamp = () => new Date().toISOString();
const w = {title:'Validate the latest sync and prepare cutover',steps:[],scope:null,source_state:'Running',destination_powered_on:false,test_network:'isolated-test',cutover_network:'isolated-source',source_stopped_at:null,final_sync_at:null,destination_started_at:null,checkpoints:{},sequence:1,pending_sync:false,production_qualified:false,guest_inspection:{passed:true,observed_at:stamp(),sequence:1,setup:0,oobe:0,audit:0,machine_guid:'preserved-fixture-identity',device_errors:[],drivers:[],desktop_session_present:true}};
const migration = {id:'2f2c8f4c-7e22-4ac0-b699-4bcf94f3c111',name:'WINDOWS-LAB',source_id:'source',host:'hyperv',guest_profile:'windows-server',generation:2,processor_count:2,memory_startup_bytes:2147483648,disk_count:1,destination_name:'WINDOWS-LAB-DEST',destination_vmid:101,destination_node:'target',phase:'SYNCING',updated_at:stamp(),validation:{baseline_verified:true,isolated_boot_verified:true,last_sync_verified:true,application_verified:true},history:[],workflow:w};
const data = {environment:{name:'Migration workspace',description:'Staged Windows rehearsal'},inventory:{observed_at:stamp(),sources:[],destinations:[],storages:[]},migrations:[migration],execution_enabled:true,console:true,read_at:stamp(),jobs:[]};
const requests = []; let deferred = null;
function phases() {
  const done = migration.phase==='DISCOVERED' ? [true,false,false,false,false,false,false,false] : [true,true,true,true,true,!!w.destination_started_at,!!w.checkpoints['cutover-verified'],['ROLLED_BACK','CLOSED'].includes(migration.phase)];
  const labels = ['Preflight','Baseline','Create destination','Isolated validation','Synchronize','Cutover','Validate destination','Rollback / finish'];
  w.steps = labels.map((label,i)=>({id:String(i),label,status:done[i]?'complete':i===done.indexOf(false)?'current':'pending'}));
}
function apply(action) {
  migration.updated_at=stamp();
  if(action==='test-stop'){w.destination_powered_on=false;}
  if(action==='mark-tested'){migration.phase='TESTED';w.title='Synchronize source changes';}
  if(action==='authorize-cutover'){migration.phase='CUTOVER_IN_PROGRESS';w.scope='isolated-rehearsal';w.title='Shut down the source';}
  if(action==='stop-source'){w.source_stopped_at=stamp();w.source_state='Off';w.title='Run the final synchronization';}
  if(action==='final-sync'){w.final_sync_at=stamp();w.sequence=2;w.title='Activate the destination';}
  if(action==='activate-destination'){w.destination_started_at=stamp();w.destination_powered_on=true;w.guest_inspection=null;w.title='Verify the destination after cutover';}
  if(action==='inspect-guest'){w.guest_inspection={passed:true,observed_at:stamp(),sequence:2,setup:0,oobe:0,audit:0,machine_guid:'preserved-fixture-identity',device_errors:[],drivers:[],desktop_session_present:true};}
  if(action==='record-cutover'){migration.phase='CUTOVER_COMPLETE';w.checkpoints['cutover-verified']={at:stamp()};w.title='Destination validated';}
  if(action==='begin-rollback'){migration.phase='ROLLBACK_IN_PROGRESS';w.destination_powered_on=false;w.retained_snapshot='retained-destination-writes';w.title='Restore the original source';}
  if(action==='restart-source'){w.source_state='Running';w.checkpoints['source-restarted']={at:stamp()};}
  if(action==='record-rollback'){migration.phase='ROLLED_BACK';w.checkpoints['rollback-verified']={at:stamp()};w.title='Rollback verified';w.completion={outcome:'ROLLED_BACK',scope:'isolated-rehearsal',completed_at:stamp()};}
  if(action==='close-migration'){migration.phase='CLOSED';w.title='Migration closed';}
  phases();
}
let browser;
try {
  for(let i=0;i<60;i++){try{if((await fetch(origin)).ok)break;}catch{}await pause(100);}
  browser=await chromium.launch({executablePath:process.env.HV2PVE_CHROMIUM,headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1100}});page.setDefaultTimeout(10000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/snapshot')return route.fulfill({status:404,json:{error:'No receipt'}});
    if(path==='/api/session')return route.fulfill({json:{authenticated:true}});
    if(path===`/api/migrations/${migration.id}/report`)return route.fulfill({json:{report_version:1,migration}});
    if(path==='/api/workspace'){phases();return route.fulfill({json:data});}
    assert.equal(path,'/api/jobs');const body=route.request().postDataJSON();requests.push(body);
    assert.equal(body.migration_id,migration.id);assert.match(body.request_id,/^[a-f0-9-]{36}$/);
    if(!['inspect-guest','inspect-recovery','select-guest-profile','baseline','test-stop','mark-tested'].includes(body.action))assert.equal(body.confirm,migration.name);
    const job={id:String(requests.length),migration_id:migration.id,action:body.action,status:'SUCCEEDED',stage:'Verified',created_at:stamp(),checkpoints:[]};
    if(body.action==='stop-source'){job.status='RUNNING';job.stage='Waiting for graceful source shutdown';deferred=job;}
    else if(body.action==='inspect-recovery'){
      const failed=data.jobs.find(j=>j.id==='interrupted');failed.recovery_inspected_at=stamp();
      if(failed.action==='mark-tested'){failed.recovery_required=false;failed.recovery_resolved={kind:'validation-precondition'};}
      if(failed.action==='baseline'){failed.source_terminal_failure=true;failed.resumable=false;failed.recovery_resolution={kind:'baseline-consistency-rejected',message:'Provider returned crash consistency'};w.source_state='Off';}
    }
    else if(body.action==='resolve-baseline-failure'){const failed=data.jobs.find(j=>j.id==='interrupted');failed.recovery_required=false;failed.recovery_resolved={kind:'baseline-consistency-rejected'};}
    else if(body.action==='select-guest-profile'){migration.guest_profile=body.guest_profile;}
    else if(body.action==='baseline'){migration.phase='BASELINE_READY';w.title='Create the isolated destination';}
    else apply(body.action);
    data.jobs.unshift(job);return route.fulfill({status:202,json:job});
  });
  await page.goto(origin);await page.locator('.queue-row').first().click();
  await page.getByRole('button',{name:'Advanced stage controls',exact:true}).click();
  assert.equal(await page.locator('.phase-details').evaluate(element=>element.open),false);
  const phaseDetails=page.locator('.phase-details');
  if(!(await phaseDetails.evaluate(element=>element.open)))await phaseDetails.locator('summary').click();
  await page.getByRole('list',{name:'Migration phases'}).waitFor();
  await page.getByText('Prepare cutover',{exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'Authorize staged cutover'}).isDisabled(),true);
  for(const checkbox of await page.locator('fieldset').getByRole('checkbox').all())await checkbox.check();
  await page.getByRole('textbox',{name:'Confirm cutover source'}).fill(migration.name);
  await page.getByRole('button',{name:'Authorize staged cutover'}).click();
  await page.getByRole('button',{name:'Shut down source',exact:true}).waitFor();
  assert.equal(requests[0].scope,'isolated-rehearsal');assert.equal(requests[0].checks.length,5);
  await page.getByRole('textbox',{name:'Confirm stage source'}).fill(migration.name);
  await page.getByRole('button',{name:'Shut down source',exact:true}).click();
  await page.getByRole('progressbar').waitFor();
  assert.equal(await page.getByRole('button',{name:'Run final synchronization'}).count(),0);
  await mkdir('../artifacts/ui',{recursive:true});
  await page.screenshot({path:'../artifacts/ui/lifecycle-running-desktop.png',fullPage:true});
  apply('stop-source');deferred.status='SUCCEEDED';deferred.stage='Source is off';
  await page.getByRole('button',{name:'Refresh data'}).click();
  for(const [button,action] of [['Run final synchronization','final-sync'],['Activate destination','activate-destination']]){
    await page.getByRole('button',{name:button,exact:true}).waitFor();
    assert.equal(await page.getByRole('button',{name:button,exact:true}).isDisabled(),true);
    await page.getByRole('textbox',{name:'Confirm stage source'}).fill(migration.name);
    await page.getByRole('button',{name:button,exact:true}).click();assert.equal(requests.at(-1).action,action);
  }
  await page.getByRole('button',{name:'Record successful cutover'}).waitFor();
  for(const checkbox of await page.locator('fieldset').getByRole('checkbox').all())await checkbox.check();
  await page.getByRole('textbox',{name:'Confirm stage source'}).fill(migration.name);
  assert.equal(await page.getByRole('button',{name:'Record successful cutover'}).isDisabled(),true);
  await page.getByText('Windows preparation & checks',{exact:false}).first().click();
  await page.getByRole('button',{name:'Inspect Windows',exact:true}).click();
  await page.getByRole('button',{name:'Record successful cutover'}).click();
  await page.getByText('Roll back to the original source',{exact:true}).click();
  await page.getByRole('checkbox',{name:/destination writes are retained/}).check();
  await page.getByRole('textbox',{name:'Confirm rollback request'}).fill(migration.name);
  await page.getByRole('button',{name:'Stop and preserve destination'}).click();
  await page.getByRole('textbox',{name:'Confirm rollback source'}).fill(migration.name);
  await page.getByRole('button',{name:'Restart original source'}).click();
  await page.getByRole('button',{name:'Record successful rollback'}).waitFor();
  for(const checkbox of await page.locator('fieldset').getByRole('checkbox').all())await checkbox.check();
  await page.getByRole('button',{name:'Record successful rollback'}).click();
  await page.getByRole('textbox',{name:'Confirm closure source'}).fill(migration.name);
  await page.getByRole('button',{name:'Close migration record'}).click();
  await page.getByRole('heading',{name:'Migration closed',exact:true}).waitFor();
  const reportLink=page.getByRole('link',{name:'Download migration report'});
  assert.equal(await reportLink.getAttribute('href'),`/api/migrations/${migration.id}/report`);
  if(!(await phaseDetails.evaluate(element=>element.open)))await phaseDetails.locator('summary').click();
  assert.equal(await page.getByRole('list',{name:'Migration phases'}).locator('li').count(),8);
  assert.deepEqual(requests.map(r=>r.action),['authorize-cutover','stop-source','final-sync','activate-destination','inspect-guest','record-cutover','begin-rollback','restart-source','record-rollback','close-migration']);
  await page.getByRole('switch',{name:'Dark mode'}).click();
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:'../artifacts/ui/lifecycle-complete-mobile.png',fullPage:true});
  migration.phase='SYNCING';w.completion=null;data.jobs.unshift({id:'interrupted',migration_id:migration.id,action:'sync',status:'INTERRUPTED',stage:'Interrupted',created_at:stamp(),recovery_required:true,resumable:true,error:'The worker stopped during transfer.'});
  await page.getByRole('button',{name:'Refresh data'}).click();
  await page.getByRole('heading',{name:'Inspect before continuing'}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Capture and apply sync'}).count(),0);
  assert.equal(await page.getByRole('button',{name:'Resume verified checkpoints'}).count(),0);
  await page.getByRole('button',{name:'Inspect interrupted job'}).click();
  await page.getByRole('button',{name:'Resume verified checkpoints'}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Resume verified checkpoints'}).isDisabled(),true);
  // Known failed captures are acknowledged, never resumed or silently downgraded.
  const failed=data.jobs.find(j=>j.id==='interrupted');failed.action='baseline';failed.status='FAILED';failed.error='Required ApplicationConsistent but provider reported level 2';failed.recovery_inspected_at=null;
  migration.phase='DISCOVERED';migration.guest_profile=null;migration.destination_vmid=null;w.title='Capture a verified baseline';w.checkpoints={preflight:{passed:true,at:stamp()}};w.sequence=0;
  await page.getByRole('button',{name:'Refresh data'}).click();
  await page.getByRole('button',{name:'Inspect interrupted job'}).click();
  await page.getByRole('button',{name:'Acknowledge failed capture'}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Resume verified checkpoints'}).count(),0);
  assert.equal(await page.getByRole('button',{name:'Acknowledge failed capture'}).isDisabled(),true);
  await page.screenshot({path:'../artifacts/ui/rejected-baseline-mobile.png',fullPage:true});
  await page.getByRole('textbox',{name:'Confirm failed capture source'}).fill(migration.name);
  await page.getByRole('button',{name:'Acknowledge failed capture'}).click();
  await page.getByRole('button',{name:'Capture baseline'}).waitFor();
  assert.equal(await page.getByRole('combobox',{name:'Capture consistency'}).inputValue(),'');
  assert.equal(await page.getByRole('button',{name:'Capture baseline'}).isDisabled(),true);
  await page.getByRole('combobox',{name:'Capture consistency'}).selectOption('CrashConsistent');
  await page.getByRole('button',{name:'Capture baseline'}).click();
  assert.equal(requests.at(-1).consistency,'CrashConsistent');
  await page.getByRole('combobox',{name:'Migration guest profile'}).selectOption('rocky-linux');
  await page.getByRole('button',{name:'Save guest profile'}).click();
  assert.equal(requests.at(-1).guest_profile,'rocky-linux');
  await page.getByRole('group',{name:'Preparation checkpoint'}).getByRole('checkbox').first().waitFor();
  assert.equal(await page.getByRole('button',{name:'Create isolated destination'}).isDisabled(),true);
  // A precondition rejection must not strand the operator away from Stop.
  migration.phase='SEEDED';migration.destination_vmid=117;w.destination_powered_on=true;w.title='Verify the isolated guest';
  failed.action='mark-tested';failed.recovery_required=true;failed.recovery_resolved=null;failed.recovery_resolution=null;failed.source_terminal_failure=false;failed.resumable=true;failed.error='ERROR: stop the isolated destination before marking the test complete';
  await page.getByRole('button',{name:'Refresh data'}).click();
  await page.getByRole('button',{name:'Inspect interrupted job'}).click();
  await page.getByRole('button',{name:'Stop isolated test',exact:true}).waitFor();
  for(const checkbox of await page.getByRole('group',{name:'Isolated validation checkpoint'}).getByRole('checkbox').all())await checkbox.check();
  assert.equal(await page.getByRole('button',{name:'Record isolated validation'}).isDisabled(),true);
  await page.getByText('Stop the isolated test after checking the guest, then record validation.',{exact:true}).waitFor();
  // Check the usable label geometry: document overflow alone misses a full-row
  // checkbox squeezing its text into a tiny column inside the checkpoint.
  for(const viewport of [{width:1440,height:1100},{width:390,height:844}]){
    await page.setViewportSize(viewport);
    const checkpoint=page.getByRole('group',{name:'Isolated validation checkpoint'});
    await checkpoint.scrollIntoViewIfNeeded();
    await page.screenshot({path:`../artifacts/ui/checkpoint-${viewport.width}.png`,fullPage:true});
    for(const label of await checkpoint.locator('label').all()){
      const bounds=await label.evaluate(element=>{
        const box=element.getBoundingClientRect();
        const input=element.querySelector('input').getBoundingClientRect();
        const text=[...element.childNodes].find(node=>node.nodeType===Node.TEXT_NODE&&node.textContent.trim());
        const range=document.createRange();range.selectNodeContents(text);
        const words=range.getBoundingClientRect();
        return {box:{left:box.left,right:box.right},input:{left:input.left,right:input.right,width:input.width},words:{left:words.left,right:words.right,width:words.width}};
      });
      assert.ok(bounds.input.width<=24,`Checkbox consumed the label row: ${JSON.stringify(bounds)}`);
      assert.ok(bounds.words.left>=bounds.input.right+4,'Checkpoint text must sit beside its checkbox');
      assert.ok(bounds.words.right<=bounds.box.right+1,'Checkpoint text must stay inside its row');
      assert.ok(bounds.words.width>150,'Checkpoint text needs readable line lengths');
    }
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  }
  await page.getByRole('button',{name:'Stop isolated test',exact:true}).click();
  await page.getByRole('button',{name:'Record isolated validation'}).click();
  await page.getByRole('button',{name:'Capture and apply sync'}).waitFor();
  assert.deepEqual(requests.slice(-2).map(r=>r.action),['test-stop','mark-tested']);
  assert.deepEqual(errors,[]);
  console.log('PASS: staged UI cutover/rollback, exact confirmations, live running checkpoint, Windows gate, close outcome, interrupted-job inspection, dark/mobile layout, failed-capture resolution, explicit consistency choice late profile selection, stop-first isolated validation and rejected-validation recovery.');
} finally {await browser?.close();server.kill();await rm(root,{recursive:true,force:true});}
