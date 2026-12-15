// Exercise the default guided interface without connecting to hypervisors.
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
import assert from 'node:assert/strict';
const root=await mkdtemp(join(tmpdir(),'hv2pve-guided-'));
const origin='http://127.0.0.1:18098';
const server=spawn('python3',['../controller/ui_server.py','--port','18098','--workspace-dir',root],{stdio:'ignore'});
const stamp=()=>new Date().toISOString();
const w={title:'Verify the isolated guest',steps:[],scope:null,source_state:'Off',destination_powered_on:true,test_network:'test',cutover_network:'isolated-cutover',checkpoints:{},sequence:0,pending_sync:false};
const migration={id:'ae4d69b8-661b-45c9-824c-9b2e562f0143',name:'LINUX-GUIDED',source_id:'source',host:'hyperv',guest_profile:'rocky-linux',generation:2,processor_count:2,memory_startup_bytes:2147483648,disk_count:1,destination_name:'LINUX-DEST',destination_vmid:117,phase:'SEEDED',updated_at:stamp(),validation:{},history:[],workflow:w};
const data={environment:{name:'Migration workspace'},inventory:{observed_at:stamp(),sources:[],destinations:[],storages:[]},migrations:[migration],execution_enabled:true,console:true,read_at:stamp(),jobs:[]};
const requests=[];let job,browser;
try {
  for(let i=0;i<60;i++){try{if((await fetch(origin)).ok)break;}catch{}await pause(100);}
  browser=await chromium.launch({executablePath:process.env.HV2PVE_CHROMIUM,headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1100}});page.setDefaultTimeout(10000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/session')return route.fulfill({json:{authenticated:true}});
    if(path==='/api/snapshot')return route.fulfill({status:404,json:{error:'No receipt'}});
    if(path==='/api/workspace')return route.fulfill({json:data});
    assert.equal(path,'/api/jobs');const body=route.request().postDataJSON();requests.push(body);
    assert.equal(body.migration_id,migration.id);assert.equal(body.confirm,migration.name);
    if(body.action==='start-run'){
      job={id:'guided-job',action:'start-run',migration_id:migration.id,status:'WAITING',stage:'Waiting for isolated confirmation',created_at:stamp(),guided:{version:1,scope:body.scope,cutover_policy:body.cutover_policy,cursor:1,steps:[{action:'test-start',status:'SUCCEEDED'},{gate:'isolated'},{action:'sync'},{gate:'readiness'},...(body.cutover_policy==='pause'?[{gate:'downtime'}]:[]),{action:'activate-destination'},{gate:'destination'},{action:'close-migration'}],approvals:{}}};
      data.jobs=[job];
    } else {
      assert.equal(body.action,'continue-run');assert.equal(body.run_id,job.id);
      const gate=job.guided.steps[job.guided.cursor].gate;assert.equal(body.gate,gate);
      if(gate==='isolated'){
        assert.deepEqual(body.checks.sort(),['application','guest-boot']);migration.phase='SYNCING';w.sequence=1;job.guided.cursor=3;
      } else if(gate==='readiness'){
        assert.equal(body.checks.length,5);job.guided.cursor=job.guided.cutover_policy==='pause'?4:5;
      } else if(gate==='downtime'){
        assert.deepEqual(body.checks,['authorize-downtime']);job.guided.cursor=6;
      } else {
        assert.equal(gate,'destination');assert.equal(body.checks.length,3);job.guided.cursor=job.guided.steps.length;job.status='SUCCEEDED';migration.phase='CLOSED';
      }
    }
    return route.fulfill({status:202,json:job});
  });
  await page.goto(origin);await page.locator('.queue-row').first().click();
  assert.equal(await page.getByRole('button',{name:'Stop isolated test',exact:true}).count(),0);
  const start=page.getByRole('button',{name:'Continue migration',exact:true});
  assert.equal(await page.getByText('No migration work has started yet.',{exact:true}).count(),1);
  assert.equal(await start.isDisabled(),false);
  await page.locator('.guided-run-options > summary').click();
  await page.getByRole('combobox',{name:'Downtime approval'}).selectOption('automatic');
  assert.equal(await page.getByRole('combobox',{name:'Guided capture consistency'}).count(),0);
  await mkdir('../artifacts/ui',{recursive:true});
  await page.screenshot({path:'../artifacts/ui/guided-setup-desktop.png',fullPage:true});
  await start.click();assert.equal(requests[0].cutover_policy,'automatic');
  await page.getByRole('button',{name:'Confirm checks and continue',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Advanced stage controls'}).count(),0);
  // A reload keeps the server-owned gate and run policy, but does not invent
  // checked attestations from a previous browser form.
  await page.reload();await page.getByRole('button',{name:'Confirm checks and continue',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Confirm checks and continue',exact:true}).isDisabled(),true);
  for(let gate=0;gate<2;gate++){
    await page.getByRole('heading',{name:gate===0?'Check the destination copy':'Review the latest copy',level:4,exact:true}).waitFor();
    for(const box of await page.getByRole('group',{name:'Confirm this checkpoint'}).getByRole('checkbox').all())await box.check();
    await page.getByRole('button',{name:'Confirm checks and continue',exact:true}).click();
  }
  await page.getByRole('button',{name:'Confirm checks and finish',exact:true}).waitFor();
  assert.equal(requests.length,3);assert.deepEqual(requests.map(r=>r.action),['start-run','continue-run','continue-run']);
  await page.getByRole('switch',{name:'Dark mode'}).click();await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:'../artifacts/ui/guided-checkpoint-mobile.png',fullPage:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  for(const box of await page.getByRole('group',{name:'Confirm this checkpoint'}).getByRole('checkbox').all())await box.check();
  await page.getByRole('button',{name:'Confirm checks and finish',exact:true}).click();
  await page.getByRole('heading',{name:'Migration complete',exact:true}).waitFor();
  await page.getByRole('link',{name:'Download migration report'}).waitFor();
  // The alternate pre-start policy adds exactly one downtime authorization gate.
  data.jobs=[];migration.phase='SEEDED';w.sequence=0;
  await page.reload();await page.getByRole('button',{name:'Continue migration',exact:true}).waitFor();
  await page.locator('.guided-run-options > summary').click();
  assert.equal(await page.getByRole('combobox',{name:'Downtime approval'}).inputValue(),'pause');
  await start.click();
  for(let gate=0;gate<2;gate++){
    await page.getByRole('heading',{name:gate===0?'Check the destination copy':'Review the latest copy',level:4,exact:true}).waitFor();
    for(const box of await page.getByRole('group',{name:'Confirm this checkpoint'}).getByRole('checkbox').all())await box.check();
    await page.getByRole('button',{name:'Confirm checks and continue',exact:true}).click();
  }
  const downtime=page.getByRole('button',{name:'Authorize downtime and continue',exact:true});
  await downtime.waitFor();assert.equal(await downtime.isDisabled(),true);
  await page.getByRole('checkbox',{name:'Begin source downtime and cut over now.'}).check();await downtime.click();
  await page.getByRole('button',{name:'Confirm checks and finish',exact:true}).waitFor();
  assert.deepEqual(errors,[]);
  console.log('PASS: guided default, pre-start downtime options, adopted SEEDED state, one Continue per gate, reload persistence, explicit downtime gate, completion report and mobile layout.');
} finally {await browser?.close();server.kill();await rm(root,{recursive:true,force:true});}
