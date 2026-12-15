// Slow and interrupted HTTP requests must remain visible without duplicating
// server-owned jobs. This fixture performs no hypervisor operations.
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
import assert from 'node:assert/strict';
const root=await mkdtemp(join(tmpdir(),'hv2pve-feedback-'));
const origin='http://127.0.0.1:18097';
const server=spawn('python3',['../controller/ui_server.py','--port','18097','--workspace-dir',root],{stdio:'ignore'});
const stamp=()=>new Date().toISOString();
const workflow={title:'Verify the isolated guest',steps:[],scope:null,source_state:'Off',destination_powered_on:true,test_network:'isolated-test',cutover_network:'isolated-source',checkpoints:{},sequence:0,pending_sync:false};
const migration={id:'f9a87c10-c72b-4913-a991-1ecbf018ca24',name:'LINUX-LAB',source_id:'source',host:'hyperv',guest_profile:'rocky-linux',generation:2,processor_count:2,memory_startup_bytes:2147483648,disk_count:1,destination_name:'LINUX-DEST',destination_vmid:117,phase:'SEEDED',updated_at:stamp(),validation:{},history:[],workflow};
const data={environment:{name:'Migration workspace'},inventory:{observed_at:stamp(),sources:[],destinations:[],storages:[]},migrations:[migration],execution_enabled:true,console:true,read_at:stamp(),jobs:[]};
let mode='reject',workspaceStatus=200,release;
const requests=[],accepted=new Map();
let browser;
try {
  for(let i=0;i<60;i++){try{if((await fetch(origin)).ok)break;}catch{}await pause(100);}
  browser=await chromium.launch({executablePath:process.env.HV2PVE_CHROMIUM,headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1000}});page.setDefaultTimeout(10000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/session')return route.fulfill({json:{authenticated:true}});
    if(path==='/api/snapshot')return route.fulfill({status:404,json:{error:'No receipt'}});
    if(path==='/api/workspace')return route.fulfill({status:workspaceStatus,json:workspaceStatus===200?data:{error:'Status service unavailable'}});
    assert.equal(path,'/api/jobs');const body=route.request().postDataJSON();requests.push(body);
    if(mode==='reject')return route.fulfill({status:400,json:{error:'Fixture: destination ownership check required'}});
    if(mode==='auth')return route.fulfill({status:401,json:{error:'Operator login required'}});
    if(mode==='slow')await new Promise(resolve=>release=resolve);
    let job=accepted.get(body.request_id);
    if(!job){job={id:`job-${accepted.size+1}`,migration_id:migration.id,action:body.action,status:'QUEUED',stage:'Waiting for worker',created_at:stamp()};accepted.set(body.request_id,job);data.jobs.unshift(job);}
    if(mode==='lost')return route.abort('failed');
    if(mode==='refresh-failure')workspaceStatus=503;
    return route.fulfill({status:202,json:job});
  });
  await page.goto(origin);await page.locator('.queue-row').first().click();
  await page.getByRole('button',{name:'Advanced migration controls',exact:true}).click();
  const panel=page.getByRole('region',{name:'Current migration phase'});
  const stop=()=>page.getByRole('button',{name:'Stop isolated test',exact:true});
  const refresh=()=>page.getByRole('button',{name:'Refresh data'}).click();
  await page.getByText('I verified ordinary sign-in and the destination boot.',{exact:true}).click();
  await page.getByText('I verified the application and its data.',{exact:true}).click();
  assert.equal(await page.getByRole('checkbox').first().isChecked(),true);
  await panel.getByText('2 of 2 checks selected. Next: Stop isolated test.',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Record isolated validation'}).isDisabled(),true);
  await stop().click();
  await panel.getByText('Stop isolated test · Not accepted',{exact:true}).waitFor();
  await panel.getByText('Fixture: destination ownership check required',{exact:true}).waitFor();
  assert.equal(data.jobs.length,0);
  // Hold acknowledgment long enough to inspect immediate feedback and fire a
  // second synthetic click before any server job appears in polling.
  mode='slow';await stop().click();
  const sending=page.getByRole('button',{name:'Sending stop request…'});
  await sending.waitFor();assert.equal(await sending.isDisabled(),true);
  await panel.getByText('Your click registered. Waiting for the server to acknowledge it.',{exact:true}).waitFor();
  await sending.dispatchEvent('click');
  assert.equal(requests.length,2);
  await mkdir('../artifacts/ui',{recursive:true});
  await page.screenshot({path:'../artifacts/ui/action-sending-desktop.png',fullPage:true});
  await page.waitForFunction(()=>document.querySelector('.current-operation')?.getAttribute('aria-busy')==='true');
  assert.ok(release);release();
  await panel.getByText('Stop isolated test · Queued',{exact:true}).waitFor();
  const first=data.jobs[0];first.status='RUNNING';first.stage='Waiting for destination shutdown';
  await refresh();await panel.getByText('Stop isolated test · Running',{exact:true}).waitFor();
  first.status='SUCCEEDED';first.finished_at=stamp();workflow.destination_powered_on=false;
  await refresh();await panel.getByText('Stop isolated test · Completed',{exact:true}).waitFor();
  await panel.getByText('2 of 2 checks selected. Ready to record isolated validation.',{exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Record isolated validation'}).isEnabled(),true);
  assert.equal(accepted.size,1);
  // A durable job failure is reported inline even when it does not require recovery.
  mode='normal';await page.getByRole('button',{name:'Record isolated validation'}).click();
  await panel.getByText('Record isolated validation · Queued',{exact:true}).waitFor();
  const validation=data.jobs[0];validation.status='FAILED';validation.error='Fixture: live guest verification failed';
  await refresh();await panel.getByText('Record isolated validation · Failed',{exact:true}).waitFor();
  await panel.getByText(validation.error,{exact:true}).waitFor();
  // Lost POST response: explicitly check the identical request ID and payload;
  // the accepted job is reused, never replaced with another VM operation.
  workflow.destination_powered_on=true;await refresh();mode='lost';await stop().click();
  await panel.getByText('Stop isolated test · Not confirmed',{exact:true}).waitFor();
  const uncertain=requests.at(-1),count=accepted.size;
  mode='normal';await panel.getByRole('button',{name:'Check submission'}).click();
  await panel.getByText('Stop isolated test · Queued',{exact:true}).waitFor();
  assert.deepEqual(requests.at(-1),uncertain);assert.equal(accepted.size,count);
  const reconciled=data.jobs[0];reconciled.status='SUCCEEDED';workflow.destination_powered_on=false;
  await refresh();await panel.getByText('Stop isolated test · Completed',{exact:true}).waitFor();
  // A failed GET following acceptance must retain the job receipt and block
  // additional actions until fresh state is available.
  mode='refresh-failure';await page.getByRole('button',{name:'Start isolated test'}).click();
  await panel.getByText('Start isolated test · Queued',{exact:true}).waitFor();
  await panel.getByText('Status updates unavailable',{exact:true}).waitFor();
  assert.equal(await panel.getByText('Start isolated test · Not confirmed',{exact:true}).count(),0);
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:'../artifacts/ui/action-status-mobile.png',fullPage:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  workspaceStatus=200;const started=data.jobs[0];started.status='SUCCEEDED';workflow.destination_powered_on=true;
  await panel.getByRole('button',{name:'Refresh status'}).click();
  await panel.getByText('Start isolated test · Completed',{exact:true}).waitFor();
  // Expired session must offer sign-in where the operator clicked, not leave a
  // silent stale page with enabled mutation controls.
  mode='auth';await stop().click();await panel.getByRole('link',{name:'Sign in again'}).waitFor();
  assert.equal(await stop().isDisabled(),true);assert.equal(accepted.size,count+1);
  assert.deepEqual(errors,[]);
  console.log('PASS: checkbox label clicks, immediate acknowledgment, duplicate-click guard, queued/running/completed/failed receipt, rejected request, uncertain same-ID retry, failed status refresh, expired session and mobile feedback.');
} finally {release?.();await browser?.close();server.kill();await rm(root,{recursive:true,force:true});}
