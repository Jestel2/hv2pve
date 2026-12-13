<script lang="ts">
  import type { Migration, WorkspaceData } from './workspace-types';
  import profiles from './guest-profiles.json';
  let {migration,data,run,submit}: {migration:Migration;data:WorkspaceData;run:(operation:()=>Promise<void>)=>Promise<void>;submit:(action:string,migration?:string,extra?:object)=>Promise<any>}=$props();
  let consistency=$state('ApplicationConsistent');
  let checks=$state<string[]>([]);
  let boot=$state(false);let application=$state(false);
  let active=$derived((data.jobs||[]).some(j=>['QUEUED','RUNNING'].includes(j.status)));
  let lastId='';
  $effect(()=>{if(lastId!==migration.id){lastId=migration.id;checks=[];boot=false;application=false;}});
  let preflight=$derived(data.jobs?.find(j=>j.migration_id===migration.id&&j.action==='preflight'&&j.status==='SUCCEEDED')?.result);
</script>
<div class="operation-panel"><h3>Migration operations</h3><p>Actions run through owned backend jobs with source and destination identity checks.</p><div class="connection-actions">
<button class="secondary" disabled={active} onclick={()=>run(async()=>{await submit('preflight',migration.id);})}>Run live preflight</button>
{#if migration.phase==='DISCOVERED'}<label>Capture consistency<select aria-label="Capture consistency" bind:value={consistency}><option value="ApplicationConsistent">Application consistent</option><option value="CrashConsistent">Crash consistent</option></select></label><button class="primary" disabled={active} onclick={()=>run(async()=>{await submit('baseline',migration.id,{consistency});})}>Capture baseline</button>{/if}
{#if migration.phase==='BASELINE_READY'}<div class="preparation-confirmations"><h4>Guest preparation</h4><p>Confirm each check only after verifying it on this source.</p>{#each profiles.find(p=>p.id===migration.guest_profile)?.checks||[] as check}<label><input type="checkbox" value={check} bind:group={checks}/>{check.replaceAll('-',' ')}</label>{/each}<button class="primary" disabled={active} onclick={()=>run(async()=>{await submit('seed',migration.id,{checks});})}>Seed isolated destination</button></div>{/if}
{#if ['SEEDED','TESTED','SYNCING'].includes(migration.phase)}<button class="secondary" disabled={active} onclick={()=>run(async()=>{await submit('test-start',migration.id);})}>Start isolated test</button><button class="secondary" disabled={active} onclick={()=>run(async()=>{await submit('test-stop',migration.id);})}>Stop isolated test</button>{/if}
{#if migration.phase==='SEEDED'}<div class="preparation-confirmations"><label><input type="checkbox" bind:checked={boot}/> I verified the destination boot.</label><label><input type="checkbox" bind:checked={application}/> I verified the application and its data.</label><button class="secondary" disabled={active||!boot||!application} onclick={()=>run(async()=>{await submit('mark-tested',migration.id,{checks:['guest-boot','application']});})}>Record test verification</button></div>{/if}
{#if ['TESTED','SYNCING'].includes(migration.phase)}<button class="primary" disabled={active} onclick={()=>run(async()=>{await submit('sync',migration.id);})}>Capture and apply sync</button>{/if}
</div><p class="inventory-note">Production cutover is gated separately. Capture, sync and isolated testing are available here.</p></div>
{#if preflight}<div class="preflight-report"><h3>Live preflight</h3>{#each preflight.checks as check}<div class="gate"><span class:passed={check.passed} class="gate-icon">{check.passed?'✓':'—'}</span><div><strong>{check.name}</strong><p>{check.detail}</p></div><span class="subtle">{check.passed?'Passed':'Blocked'}</span></div>{/each}</div>{/if}
