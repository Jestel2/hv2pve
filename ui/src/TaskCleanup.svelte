<script lang="ts">
  import type { Migration, ConsoleJob } from './workspace-types';
  let {migration,jobs,busy,request,run,refresh}: {
    migration:Migration; jobs:ConsoleJob[]; busy:boolean;
    request:(path:string,payload?:object)=>Promise<any>;
    run:(operation:()=>Promise<void>)=>Promise<void>; refresh:()=>Promise<void>;
  }=$props();
  type Plan={name:string;bytes:number;files:number;folders:string[];token:string;retained:string;status?:string};
  let plan=$state<Plan|null>(null);
  let confirmation=$state('');
  let notice=$state('');
  let selected='';
  $effect(()=>{if(selected!==migration.id){selected=migration.id;plan=null;confirmation='';notice='';}});
  let running=$derived(jobs.find(j=>['QUEUED','RUNNING','WAITING','FAILED','INTERRUPTED'].includes(j.status)));
  const gib=(bytes:number)=>(bytes/1073741824).toFixed(1)+' GiB';
  async function cancel() {
    await request(`/api/jobs/${running!.id}/cancel`,{confirm:true});
    notice='Cancellation requested. The current operation finishes safely before further stages stop.';
    await refresh();
  }
</script>

<details class="flow-details task-cleanup">
  <summary>Task management and cleanup</summary>
  {#if running}
    <p>Cancellation stops further stages after the current operation finishes. Completed changes and both VMs stay in their current state.</p>
    <button class="secondary" disabled={busy||running.cancel_requested} onclick={()=>run(cancel)}>{running.cancel_requested?'Cancellation requested…':'Cancel remaining work'}</button>
    {#if running.cancel_requested}<p role="status">Waiting for the current operation to finish safely. Cleanup remains blocked until it has stopped.</p>{/if}
  {/if}
  {#if notice}<p class="workspace-message" role="status">{running?notice:'Remaining work cancelled. Completed operations are retained.'}</p>{/if}
  <p>Remove this migration from the queue and reclaim its local capture files. A compact audit record is retained. Review the cleanup before confirming.</p>
  <button class="secondary" disabled={busy||jobs.some(j=>['QUEUED','RUNNING','WAITING'].includes(j.status))} onclick={()=>run(async()=>{plan=await request(`/api/migrations/${migration.id}/cleanup-plan`);confirmation='';})}>Review cleanup</button>
  {#if plan}
    <div class="cleanup-preview">
      <h4>Remove {plan.name} and reclaim up to {gib(plan.bytes)}</h4>
      <p>{plan.files} appliance files in {plan.folders.length} folder(s).</p>
      <ul>{#each plan.folders as folder}<li><code>{folder}</code></li>{/each}</ul>
      <p>{plan.retained}</p>
      <p>This migration cannot continue after its local captures are removed. Create a new migration to start again.</p>
      {#if plan.status==='CLEANING'}<p>Cleanup was interrupted. Retry completes the same retained cleanup plan.</p>{/if}
      <label>Confirm source name<input aria-label="Confirm cleanup source name" bind:value={confirmation} placeholder={plan.name} autocomplete="off" /></label>
      <button class="secondary" disabled={busy||confirmation!==plan.name} onclick={()=>run(async()=>{await request(`/api/migrations/${migration.id}/cleanup`,{confirm:confirmation,token:plan!.token});await refresh();})}>Remove migration and clean local files</button>
    </div>
  {/if}
</details>
