import { chromium } from 'playwright';
import { spawn } from 'node:child_process';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomBytes } from 'node:crypto';
import { setTimeout as pause } from 'node:timers/promises';
import assert from 'node:assert/strict';

const root=await mkdtemp(join(tmpdir(),'hv2pve-console-'));
const origin='http://127.0.0.1:18094';
const server=spawn('python3',['../controller/console_server.py','--port','18094','--workspace-dir',root,'--public-origin',origin,'--commission'],{stdio:'ignore'});
let browser;
try {
  for(let i=0;i<60;i++){try{if((await fetch(origin+'/api/session')).ok)break;}catch{}await pause(100);}
  assert.equal((await fetch(origin+'/api/workspace')).status,401);
  browser=await chromium.launch({executablePath:process.env.HV2PVE_CHROMIUM,headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1100}});page.setDefaultTimeout(10000);
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto(origin);await page.getByRole('heading',{name:'Set up your console'}).waitFor();
  await page.getByRole('textbox',{name:'Operator username'}).fill('test-operator');
  const password=randomBytes(24).toString('hex');
  await page.getByRole('textbox',{name:'Operator password'}).fill(password);
  await page.getByRole('button',{name:'Create operator account'}).click();
  await page.getByRole('heading',{name:'Environment settings'}).waitFor();
  for(const [label,value] of Object.entries({'Workspace name':'Portable console','Hyper-V host':'source.example','Proxmox host':'destination.example','Proxmox node':'target-node'}))await page.getByRole('textbox',{name:label,exact:true}).fill(value);
  await page.getByRole('button',{name:'Save settings',exact:true}).click();
  await page.getByText('Environment settings saved.',{exact:true}).waitFor();
  await page.getByRole('combobox',{name:'Hyper-V transport',exact:true}).selectOption('proxmox-agent');
  await page.getByRole('spinbutton',{name:'Parent Hyper-V VM ID',exact:true}).fill('700');
  await page.getByRole('button',{name:'Save connections',exact:true}).click();
  await page.getByRole('button',{name:'Test connections',exact:true}).click();
  await page.getByText('Create the appliance identity and verify this host key first',{exact:true}).waitFor();
  const data=await page.evaluate(async()=>await (await fetch('/api/workspace')).json());
  assert.equal(data.environment.name,'Portable console');
  assert.equal(data.connections.settings.parent_vmid,700);
  assert.equal(data.jobs[0].status,'FAILED');assert.equal(data.inventory.sources.length,0);
  const verifier=await readFile(join(root,'operator.json'),'utf8');assert.equal(verifier.includes(password),false);
  await page.reload();await page.getByRole('button',{name:'Environment',exact:true}).click();
  assert.equal(await page.getByRole('textbox',{name:'Workspace name',exact:true}).inputValue(),'Portable console');
  await page.getByRole('switch',{name:'Dark mode'}).click();
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.getByRole('button',{name:'Sign out',exact:true}).click();
  await page.getByRole('heading',{name:'Welcome back'}).waitFor();
  assert.deepEqual(errors,[]);
  console.log('PASS: fresh account, authenticated setup, connection persistence, actual failed job, reload, logout, dark mode and mobile layout.');
} finally {await browser?.close();server.kill();await rm(root,{recursive:true,force:true});}
