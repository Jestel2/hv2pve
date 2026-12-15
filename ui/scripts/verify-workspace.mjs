import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
import assert from 'node:assert/strict';

const root = await mkdtemp(join(tmpdir(), 'hv2pve-workspace-'));
const inventory = join(root, 'inventory.json');
await writeFile(inventory, JSON.stringify({observed_at:new Date().toISOString(),sources:[
  {id:'source-1',name:'functional-guest',host:'hyperv',generation:2,status:'Running',processor_count:2,memory_startup_bytes:2147483648,disks:[{Path:'vm.vhdx',VirtualSizeBytes:17179869184}]},
  {id:'source-2',name:'second-guest',host:'hyperv',generation:2,status:'Off',processor_count:2,memory_startup_bytes:2147483648,disks:[{Path:'second.vhdx',VirtualSizeBytes:17179869184}]}
],destinations:[{vmid:42,name:'already-taken',node:'pve',status:'stopped'}],storages:['store']}));
const workspace = join(root, 'workspace');
const origin = 'http://127.0.0.1:18092';
const server = spawn('python3', ['../controller/ui_server.py','--port','18092','--workspace-dir',workspace,'--inventory',inventory],{stdio:'ignore'});
let browser;
try {
  for(let i=0;i<40;i++){try{if((await fetch(origin)).ok)break;}catch{}await pause(100);}
  const payload={source_id:'source-1',guest_profile:'windows-11'};
  assert.equal((await fetch(origin+'/api/migrations',{method:'POST',headers:{'Content-Type':'application/json',Origin:'http://other.invalid'},body:JSON.stringify(payload)})).status,403);
  browser=await chromium.launch({executablePath:process.env.HV2PVE_CHROMIUM,headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1100}});page.setDefaultTimeout(8000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(origin);
  await page.getByText('No migration records yet',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Environment',exact:true}).click();
  for(const [label,value] of Object.entries({'Workspace name':'Functional test','Hyper-V host':'hyperv','Proxmox host':'target','Proxmox node':'node','Destination storage':'store','Isolated test network':'isolated','Production network':'production'}))await page.getByRole('textbox',{name:label,exact:true}).fill(value);
  await page.getByRole('button',{name:'Save settings',exact:true}).click();
  await page.getByText('Environment settings saved.',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Migrations',exact:true}).click();
  await page.getByRole('button',{name:'New migration',exact:false}).click();
  await page.getByRole('combobox',{name:'Source VM',exact:true}).selectOption('source-1');
  await page.getByRole('combobox',{name:'Guest profile',exact:true}).selectOption('windows-11');
  const destinationName=page.getByRole('textbox',{name:'Proxmox VM name',exact:true});
  assert.equal(await destinationName.inputValue(),'functional-guest');
  await destinationName.fill('functional-guest-custom');
  await page.getByRole('button',{name:'Create migration record',exact:true}).click();
  await page.getByText('Migration record created. No VM operation has been started yet.',{exact:true}).waitFor();
  await page.getByRole('button',{name:'Inspect preflight',exact:true}).click();
  await page.getByRole('heading',{name:'Preflight report',exact:true}).waitFor();
  await page.getByText('Windows 11 requires at least 4 GiB startup RAM',{exact:true}).waitFor();
  const data=await (await fetch(origin+'/api/workspace')).json();assert.equal(data.migrations.length,1);
  const state=JSON.parse(await readFile(join(workspace,'migrations',data.migrations[0].id+'.json'),'utf8'));
  assert.equal(state.phase,'DISCOVERED');assert.equal(state.validation.baseline_verified,false);assert.equal(state.destination.proxmox_vmid,null);
  assert.equal(state.destination.name,'functional-guest-custom');
  assert.equal((await fetch(origin+'/api/migrations',{method:'POST',headers:{'Content-Type':'application/json',Origin:origin},body:JSON.stringify(payload)})).status,409);
  assert.equal((await fetch(origin+'/api/migrations',{method:'POST',headers:{'Content-Type':'application/json',Origin:origin},body:JSON.stringify({source_id:'source-2',destination_name:'already-taken'})})).status,409);
  assert.equal((await fetch(origin+'/api/migrations',{method:'POST',headers:{'Content-Type':'application/json',Origin:origin},body:JSON.stringify({source_id:'source-2',destination_name:'bad name'})})).status,400);
  assert.equal((await (await fetch(origin+'/api/workspace')).json()).migrations.length,1);
  assert.equal(new URL(page.url()).searchParams.get('migration'),data.migrations[0].id);
  await page.reload();
  console.log('Reload route', page.url(), 'heading', await page.locator('h1, h2').allTextContents(), 'rows', await page.locator('.queue-row').count(), 'details', await page.locator('.migration-detail-page').count());
  await page.getByRole('heading',{name:'functional-guest-custom',exact:true}).waitFor();
  assert.equal(new URL(page.url()).searchParams.get('migration'),data.migrations[0].id);
  assert.equal(await page.locator('.queue').count(),0);
  await page.getByRole('button',{name:'Infrastructure',exact:true}).click();await page.getByRole('heading',{name:'functional-guest',exact:true}).waitFor();
  await page.getByRole('button',{name:'Migrations',exact:true}).click();await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.deepEqual(errors,[]);
  console.log('PASS: environment save, default/custom destination names, collision/validation rejection, real state creation, CSRF checks, preflight blockers, reload persistence, mobile; no browser errors.');
} finally {await browser?.close();server.kill();await rm(root,{recursive:true,force:true});}
