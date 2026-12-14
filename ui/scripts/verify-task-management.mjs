// Browser-only task controls. HTTP fixtures never contact a hypervisor.
import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdtemp, rm, readFile, mkdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
import assert from 'node:assert/strict';
const root=await mkdtemp(join(tmpdir(),'hv2pve-task-ui-'));
const origin='http://127.0.0.1:18101';
const server=spawn('python3',['../controller/ui_server.py','--port','18101','--workspace-dir',root],{stdio:'ignore'});
const stamp=()=>new Date().toISOString();
const migration={id:'f9a87c10-c72b-4913-a991-1ecbf018ca24',name:'example-guest',source_id:'source',host:'hyperv.example.invalid',guest_profile:'rocky-linux',generation:2,processor_count:2,memory_startup_bytes:2147483648,disk_count:1,destination_name:'example-destination',destination_vmid:null,phase:'DISCOVERED',updated_at:stamp(),validation:{},history:[],storage:{free_bytes:5*1073741824,total_bytes:32*1073741824,passed:false,detail:'Not enough room for this migration.'}};
const job={id:'a9a87c10-c72b-4913-a991-1ecbf018ca24',migration_id:migration.id,action:'baseline',status:'RUNNING',stage:'Capturing source',created_at:stamp()};
const data={environment:{name:'Example workspace'},inventory:{observed_at:stamp(),sources:[],destinations:[],storages:[]},migrations:[migration],execution_enabled:true,console:true,read_at:stamp(),jobs:[job]};
const plan={name:migration.name,bytes:1073741824,files:2,folders:[`artifacts/${migration.id}`],token:'fixture-plan',retained:'VMs, disks and remote exports remain. Audit record retained.'};
const requests=[];let browser;
try {
  for(let i=0;i<60;i++){try{if((await fetch(origin)).ok)break;}catch{}await pause(100);}
  browser=await chromium.launch({executablePath:process.env.HV2PVE_CHROMIUM,headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1000}});page.setDefaultTimeout(10000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/api/**',async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/session')return route.fulfill({json:{authenticated:true}});
    if(path==='/api/snapshot')return route.fulfill({status:404,json:{error:'No receipt'}});
    if(path==='/api/workspace')return route.fulfill({json:data});
    if(path.endsWith('/cleanup-plan'))return route.fulfill({json:plan});
    const payload=route.request().postDataJSON();requests.push({path,payload});
    if(path.endsWith('/cancel')){job.cancel_requested=true;return route.fulfill({json:job});}
    if(path.endsWith('/cleanup')){assert.deepEqual(payload,{confirm:migration.name,token:plan.token});data.migrations=[];data.jobs=[];return route.fulfill({json:{status:'SUCCEEDED'}});}
    if(path.endsWith('/archive')){data.jobs=[];return route.fulfill({json:{archived:true}});}
    throw new Error('Unexpected mutation: '+path);
  });
  await page.goto(origin);await page.locator('.queue-row').first().click();
  assert.equal(await page.getByRole('link',{name:/lab evidence/i}).count(),0);
  await page.getByText('Not enough room for this migration.').waitFor();
  await page.getByText('Task management and cleanup',{exact:true}).click();
  assert.equal(await page.getByRole('button',{name:'Review cleanup'}).isDisabled(),true);
  await page.getByRole('button',{name:'Cancel remaining work'}).click();
  await page.getByRole('button',{name:'Cancellation requested…',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Cancellation requested…',exact:true}).isDisabled(),true);
  assert.equal(requests.filter(r=>r.path.endsWith('/cancel')).length,1);
  job.status='CANCELLED';job.stage='Cancelled at operation boundary';
  await page.getByRole('button',{name:'Refresh data'}).click();
  await page.getByRole('button',{name:'Review cleanup'}).click();
  const remove=page.getByRole('button',{name:'Remove migration and clean local files'});
  assert.equal(await remove.isDisabled(),true);
  await page.getByRole('textbox',{name:'Confirm cleanup source name'}).fill('wrong');
  assert.equal(await remove.isDisabled(),true);
  await page.getByRole('textbox',{name:'Confirm cleanup source name'}).fill(migration.name);
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await mkdir('../artifacts/ui',{recursive:true});
  await page.screenshot({path:'../artifacts/ui/task-cleanup-mobile.png',fullPage:true});
  await remove.click();await page.getByText('No migration records yet',{exact:true}).waitFor();
  assert.equal(requests.filter(r=>r.path.endsWith('/cleanup')).length,1);
  data.jobs=[{...job,id:'environment-job',migration_id:null,action:'discover',status:'SUCCEEDED',cancel_requested:false}];
  await page.getByRole('button',{name:'Infrastructure',exact:true}).click();
  await page.getByRole('button',{name:'Refresh data'}).click();
  await page.getByRole('button',{name:'Clear finished task'}).click();
  await page.getByText('Finished task cleared; audit record retained.').waitFor();
  const html=await readFile('dist/index.html','utf8');
  for(const privateLabel of ['10.20.','pve7','vmbr90','vmbr91','HV2PVE-LAB01','Nested lab','hv2pve-hv01'])assert.equal(html.includes(privateLabel),false,privateLabel);
  await page.goto(origin+'/?demo=1');await page.getByText('Synthetic examples only — no real environment or verification results.').waitFor();
  assert.deepEqual(errors,[]);
  console.log('PASS: cancellation acknowledgment, cleanup gates/confirmation, removal, finished-task dismissal, mobile layout, synthetic demo and no embedded home labels.');
} finally {await browser?.close();server.kill();await rm(root,{recursive:true,force:true});}
