<script lang="ts">
  import { untrack } from 'svelte';
  import type { WorkspaceData, ConnectionSettings } from './workspace-types';
  let {data, request, refresh, run, submit}: {data:WorkspaceData;request:(path:string,payload?:object)=>Promise<any>;refresh:()=>Promise<void>;run:(operation:()=>Promise<void>)=>Promise<void>;submit:(action:string,migration?:string,extra?:object)=>Promise<any>}=$props();
  let editing=$state(false);
  let form=$state<ConnectionSettings>(untrack(()=>data.connections!.settings));
  let candidate=$state<{kind:string;host:string;fingerprint:string}|null>(null);
  let verified=$state(false);
  $effect(()=>{if(!editing&&data.connections)form={...data.connections.settings};});
  let active=$derived((data.jobs||[]).some(j=>['QUEUED','RUNNING'].includes(j.status)));
</script>

<section class="detail workspace-settings"><div class="section-heading"><h2>Host connections</h2><span class="subtle">Managed SSH</span></div><p>Install the appliance public key on the selected hosts. Verify their fingerprints through a trusted host console before connecting.</p>
<form onsubmit={event=>{event.preventDefault();run(async()=>{await request('/api/connections',form);editing=false;await refresh();});}}>
<div class="settings-grid"><label>Hyper-V transport<select aria-label="Hyper-V transport" bind:value={form.source_mode} onchange={()=>editing=true}><option value="ssh">Windows OpenSSH</option><option value="proxmox-agent">Nested Hyper-V via Proxmox guest agent</option></select></label>
{#each [['hyperv_user','Hyper-V SSH username'],['proxmox_user','Proxmox SSH username'],['source_tools','Source tools directory'],['source_exports','Source export directory'],['native_helper','Native RCT helper'],['staging_root','Proxmox staging directory']] as [key,label]}<label>{label}<input aria-label={label} value={form[key as keyof ConnectionSettings]} oninput={event=>{editing=true;(form as any)[key]=event.currentTarget.value;}}/></label>{/each}
{#each [['hyperv_port','Hyper-V SSH port'],['proxmox_port','Proxmox SSH port']] as [key,label]}<label>{label}<input aria-label={label} type="number" min="1" max="65535" value={form[key as keyof ConnectionSettings]} oninput={event=>{editing=true;(form as any)[key]=Number(event.currentTarget.value);}}/></label>{/each}
{#if form.source_mode==='proxmox-agent'}<label>Parent Hyper-V VM ID<input aria-label="Parent Hyper-V VM ID" type="number" min="1" bind:value={form.parent_vmid} oninput={()=>editing=true}/></label><label>Read-only artifact server<input aria-label="Read-only artifact server" bind:value={form.artifact_url} oninput={()=>editing=true}/></label><label>Source artifact manifest<input aria-label="Source artifact manifest" bind:value={form.artifact_manifest} oninput={()=>editing=true}/></label>{/if}</div>
<div class="form-footer"><span class="subtle">Test host access first, then Install source tools to copy the scripts and verified Windows x64 helper.</span><button class="primary" disabled={active}>Save connections</button></div></form>
<div class="connection-actions"><button class="secondary" disabled={active} onclick={()=>run(async()=>{await request('/api/connections/identity',{});await refresh();})}>{data.connections?.public_key?'Show appliance key':'Create appliance identity'}</button>
{#each form.source_mode==='ssh'?['proxmox','hyperv']:['proxmox'] as kind}<button class="secondary" disabled={active} onclick={()=>run(async()=>{candidate={kind,...await request('/api/connections/scan',{kind})};verified=false;})}>Verify {kind==='proxmox'?'Proxmox':'Hyper-V'} host</button>{/each}</div>
{#if data.connections?.public_key}<label class="key-label">Appliance public key<textarea aria-label="Appliance public key" readonly value={data.connections.public_key}></textarea></label>{/if}
{#if candidate}<div class="fingerprint-panel"><strong>{candidate.host}</strong><code>{candidate.fingerprint}</code><label><input type="checkbox" bind:checked={verified}/> I verified this fingerprint through the host console.</label><button class="primary" disabled={!verified||active} onclick={()=>run(async()=>{await request('/api/connections/trust',{kind:candidate!.kind,fingerprint:candidate!.fingerprint});candidate=null;await refresh();})}>Trust verified host</button></div>{/if}
{#each Object.entries(data.connections?.trusted||{}) as [kind,host]}<p class="inventory-note">{kind} · {host.host} · {host.fingerprint}</p>{/each}
<div class="connection-actions"><button class="secondary" disabled={active} onclick={()=>run(async()=>{await submit('test-connections');})}>Test connections</button><button class="secondary" disabled={active} onclick={()=>run(async()=>{await submit('prepare-source');})}>Install source tools</button><button class="primary" disabled={active} onclick={()=>run(async()=>{await submit('discover');})}>Discover environment</button></div>
</section>
