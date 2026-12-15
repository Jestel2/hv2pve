<script lang="ts">
  import type { ConsoleJob, Migration } from './workspace-types';
  import profiles from './guest-profiles.json';
  import { actionLabel } from './action-labels';
  let {migration, job, disabled, act}: {
    migration:Migration; job?:ConsoleJob; disabled:boolean;
    act:(action:string, extra?:object)=>Promise<void>;
  }=$props();
  let profile=$derived(profiles.find(p=>p.id===migration.guest_profile));
  let policy=$state('pause');
  let scope=$state('isolated-rehearsal');
  let consistency=$state(profile?.family==='linux' ? 'CrashConsistent' : 'ApplicationConsistent');
  let preparationConfirmed=$state(false);
  let checks=$state<string[]>([]);
  let formKey='';
  let plan=$derived(job?.guided);
  let gate=$derived(plan?.steps[plan.cursor]?.gate);
  let preparation=$derived(['DISCOVERED','BASELINE_READY'].includes(migration.phase));
  const gates:Record<string,{title:string;description:string;checks:[string,string][]}>={
    isolated:{title:'Check the destination copy',description:'Sign in and check the application on the isolated copy. Continue will stop it, synchronize newer source changes and boot the updated copy.',checks:[['guest-boot','Ordinary sign-in and boot work.'],['application','The application and its data are correct.']]},
    readiness:{title:'Review the latest copy',description:'This copy includes the latest verified sync. Check it before cutover; the source remains online until you approve downtime.',checks:[['source-normal','Source setup and ordinary sign-in are complete.'],['destination-signin','The synchronized destination signs in normally and preserves identity.'],['workload','The application and data on this image are correct.'],['network','Network mapping and duplicate-identity isolation are correct.'],['recovery','The source recovery point is retained and the rollback plan is understood.']]},
    downtime:{title:'Ready for source downtime',description:'Continuing authorizes source shutdown, final synchronization and destination activation. The server will carry out these steps in order.',checks:[['authorize-downtime','Begin source downtime and cut over now.']]},
    destination:{title:'Verify the migrated destination',description:'The source is off. Verify the destination, then finish the migration. Recovery snapshots and both VM records are retained.',checks:[['signin','Ordinary sign-in reaches a usable desktop.'],['workload','The application and its data are correct.'],['network','Network connectivity and machine identity are correct.']]},
  };
  const preparationText:Record<string,string>={
    'boot-drivers':'Confirm the guest can boot with the selected Proxmox virtual hardware.',
    'linux-boot':'Confirm the Linux initramfs supports the selected virtual storage and network devices.',
    'network-mapping':'Confirm the destination maps to the isolated test network.',
    'isolated-clone':'Keep the first destination boot isolated from production.',
    'windows-recovery':'Confirm Windows recovery is available through the approved recovery process.',
    'windows-roles':'Review Windows roles and workloads for isolated testing.',
    'secure-boot':'Confirm Secure Boot requirements for this guest.',
  };
  let required=$derived(gate?gates[gate]?.checks||[]:preparation?(profile?.checks||[]).map(c=>[c,preparationText[c]||c.replaceAll('-',' ')]):[]);
  let startDisabled=$derived(disabled||!profile||(migration.phase==='DISCOVERED'&&!consistency)||(preparation&&!preparationConfirmed));
  $effect(()=>{
    const key=`${migration.id}:${migration.guest_profile || ''}:${job?.id}:${plan?.cursor}`;
    if(key!==formKey){formKey=key;checks=[];preparationConfirmed=false;consistency=profile?.family==='linux' ? 'CrashConsistent' : 'ApplicationConsistent';}
  });
  function start(){return act('start-run',{confirm:migration.name,cutover_policy:policy,scope,...(migration.phase==='DISCOVERED'?{consistency}:{}),checks:preparationConfirmed?required.map(([id])=>id):[]});}
  function proceed(){return act('continue-run',{confirm:migration.name,run_id:job!.id,gate,checks});}
</script>

{#if !job}
  <div class="guided-setup">
    <div class="guided-setup-heading"><h4>{migration.phase==='DISCOVERED'?'Set up migration':'Continue migration'}</h4>
      <p>One source VM maps to one Proxmox VM. The destination keeps the vCPU count, startup RAM, generation and every source disk. The disks map one-to-one; network settings are checked separately.</p>
      <p class="guided-idle-status" role="status">No migration work has started yet.</p>
    </div>
    <div class="guided-route" aria-label="Source to destination mapping">
      <div><small>HYPER-V SOURCE</small><strong>{migration.name}</strong></div><span aria-hidden="true">→</span>
      <div><small>PROXMOX DESTINATION</small><strong>{migration.destination_name || migration.name}</strong></div>
    </div>
    <div class="guided-shape" aria-label="Destination VM configuration">
      <span>{migration.processor_count} vCPU</span><span>{(migration.memory_startup_bytes / 1073741824).toFixed(1)} GiB RAM</span>
      <span>Generation {migration.generation}</span><span>{migration.disk_count} source {migration.disk_count === 1 ? 'disk' : 'disks'} → {migration.disk_count} destination {migration.disk_count === 1 ? 'disk' : 'disks'}</span>
    </div>
    <p class="flow-caption">The source stays online during copy and validation. The destination first boots on the isolated test network. You approve downtime before it moves to the configured cutover network; unqualified profiles require that network to be isolated.</p>
    {#if migration.phase==='DISCOVERED'}
      <label class="guided-consistency">Baseline consistency
        <select aria-label="Guided capture type" bind:value={consistency}><option value="ApplicationConsistent" disabled={profile?.family==='linux'}>Application consistent{profile?.family==='linux' ? ' — unavailable for Linux' : ''}</option><option value="CrashConsistent">Crash consistent{profile?.family==='linux' ? ' — recommended' : ''}</option></select>
      </label>
      <p class="flow-caption">{profile?.family==='linux' ? 'Crash-consistent capture is used for Linux with this Hyper-V provider. Check the destination after it boots.' : 'Application-consistent capture is preferred when the provider supports it. A rejected request is never silently downgraded.'}</p>
    {/if}
    {#if required.length}
      <details class="flow-details guided-preparation-details">
        <summary>Guest preparation · {required.length} requirements</summary>
        <ul class="guided-preparation-list">{#each required as [id,text]}<li><strong>{id.replaceAll('-',' ')}</strong><span>{text}</span></li>{/each}</ul>
      </details>
      <label class="checkpoint-label guided-preparation-confirm"><input type="checkbox" bind:checked={preparationConfirmed}/><span>I completed these preparation checks for <strong>{migration.name}</strong>.</span></label>
    {/if}
    <details class="flow-details guided-run-options"><summary>Cutover options · {policy==='pause'?'Ask before downtime':'Downtime authorized at start'}</summary>
      {#if migration.workflow?.production_qualified}<label>Network scope<select aria-label="Guided network scope" bind:value={scope}><option value="isolated-rehearsal">Finish on isolated network</option><option value="production">Move destination to production network</option></select></label>{:else}<p class="flow-caption">This guest profile is not production-qualified, so the destination will remain on the isolated network.</p>{/if}
      <label>Downtime approval<select aria-label="Downtime approval" bind:value={policy}><option value="pause">Pause and ask before shutting down source</option><option value="automatic">Authorize downtime at start</option></select></label>
      <p class="flow-caption">Default: stop at the cutover checkpoint and ask before source shutdown.</p>
    </details>
    {#if required.length && !preparationConfirmed}<p class="guided-start-hint">Open Guest preparation to review the requirements before starting.</p>{/if}
    <button class="primary guided-start-button" disabled={startDisabled} onclick={start}>{migration.phase==='DISCOVERED'?'Start migration':'Continue migration'}</button>
  </div>
{:else if job.status==='WAITING' && gate}
  <div class="guided-checkpoint">
    <h4>{gates[gate].title}</h4><p>{gates[gate].description}</p>
    <fieldset class="checkpoint-checks"><legend>Confirm this checkpoint</legend>{#each required as [id,text]}<label><input type="checkbox" value={id} bind:group={checks}/>{text}</label>{/each}</fieldset>
    <p class="checkpoint-next" role="status">{checks.length} of {required.length} checks selected.</p>
    <button class="primary" disabled={disabled||checks.length!==required.length} onclick={proceed}>{gate==='downtime'?'Authorize downtime and continue':gate==='destination'?'Confirm checks and finish':'Confirm checks and continue'}</button>
  </div>
{:else if job.status==='SUCCEEDED'}
  <h4>Migration complete</h4><p>The destination is verified. Recovery material is retained.</p>
  <a class="primary report-download" href={`/api/migrations/${migration.id}/report`} download>Download migration report</a>
{:else}
  <div class="running-operation" role="status"><progress aria-label="Guided migration running"></progress><p>The server is advancing through the plan. Your next checkpoint will appear here.</p></div>
{/if}
{#if plan}<details class="flow-details"><summary>More progress details · {plan.cursor} of {plan.steps.length} complete</summary><p>{plan.cutover_policy==='automatic'?'Downtime was approved when the migration started.':'The migration will pause before source downtime.'}</p><ol class="guided-stages">{#each plan.steps as step,index}<li aria-current={index===plan.cursor?'step':undefined}><span>{index<plan.cursor?'✓':index===plan.cursor?'→':'·'} {step.action?actionLabel(step.action):gates[step.gate!]?.title}</span><small>{index<plan.cursor?'Complete':index===plan.cursor?job?.status==='WAITING'?'Your confirmation':'Current':'Upcoming'}</small></li>{/each}</ol></details>{/if}
