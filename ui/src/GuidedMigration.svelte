<script lang="ts">
  import type { ConsoleJob, Migration } from './workspace-types';
  import profiles from './guest-profiles.json';
  import { actionLabel } from './action-labels';
  let {migration, job, disabled, act}: {
    migration:Migration; job?:ConsoleJob; disabled:boolean;
    act:(action:string, extra?:object)=>Promise<void>;
  }=$props();
  let policy=$state('pause');
  let scope=$state('isolated-rehearsal');
  let consistency=$state('');
  let preparationConfirmed=$state(false);
  let checks=$state<string[]>([]);
  let formKey='';
  let plan=$derived(job?.guided);
  let gate=$derived(plan?.steps[plan.cursor]?.gate);
  let preparation=$derived(['DISCOVERED','BASELINE_READY'].includes(migration.phase));
  let profile=$derived(profiles.find(p=>p.id===migration.guest_profile));
  const gates:Record<string,{title:string;description:string;checks:[string,string][]}>={
    isolated:{title:'Verify the isolated guest',description:'Sign in and test the application. Continue will stop the test VM, save your checks, synchronize changes and boot the updated image.',checks:[['guest-boot','Ordinary sign-in and boot work.'],['application','The application and its data are correct.']]},
    readiness:{title:'Verify the synchronized guest',description:'This is the latest synchronized image. Continue will stop the isolated VM and follow your chosen downtime policy.',checks:[['source-normal','Source setup and ordinary sign-in are complete.'],['destination-signin','The synchronized destination signs in normally and preserves identity.'],['workload','The application and data on this image are correct.'],['network','Network mapping and duplicate-identity isolation are correct.'],['recovery','The source recovery point is retained and the rollback plan is understood.']]},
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
    const key=`${migration.id}:${job?.id}:${plan?.cursor}`;
    if(key!==formKey){formKey=key;checks=[];preparationConfirmed=false;}
  });
  function start(){return act('start-run',{confirm:migration.name,cutover_policy:policy,scope,...(migration.phase==='DISCOVERED'?{consistency}:{}),checks:preparationConfirmed?required.map(([id])=>id):[]});}
  function proceed(){return act('continue-run',{confirm:migration.name,run_id:job!.id,gate,checks});}
</script>

{#if !job}
  <div class="guided-setup">
    <div class="guided-setup-heading"><h4>{migration.phase==='DISCOVERED'?'Guided migration':'Guided continuation'}</h4>
      <p>We’ll capture the source and build an isolated copy. You verify the guest before any source downtime.</p>
      <p class="guided-idle-status" role="status">No guided job has been submitted for this migration.</p>
    </div>
    {#if migration.phase==='DISCOVERED'}
      <label class="guided-consistency">Baseline consistency
        <select aria-label="Guided capture consistency" bind:value={consistency}><option value="" disabled>Choose consistency</option><option value="ApplicationConsistent">Application consistent</option><option value="CrashConsistent">Crash consistent</option></select>
      </label>
      <p class="flow-caption">Application-consistent capture is attempted first. If it fails, the run pauses; it never silently downgrades.</p>
    {/if}
    {#if required.length}
      <details class="flow-details guided-preparation-details">
        <summary>Guest preparation · {required.length} requirements</summary>
        <ul class="guided-preparation-list">{#each required as [id,text]}<li><strong>{id.replaceAll('-',' ')}</strong><span>{text}</span></li>{/each}</ul>
      </details>
      <label class="checkpoint-label guided-preparation-confirm"><input type="checkbox" bind:checked={preparationConfirmed}/><span>I completed these preparation checks for <strong>{migration.name}</strong>.</span></label>
    {/if}
    <details class="flow-details guided-run-options"><summary>{scope==='isolated-rehearsal'?'Isolated rehearsal':'Production migration'} · {policy==='pause'?'Pause before downtime':'Automatic downtime'} · Options</summary>
      <label>Network scope<select aria-label="Guided network scope" bind:value={scope}><option value="isolated-rehearsal">Isolated rehearsal</option><option value="production" disabled={!migration.workflow?.production_qualified}>Production migration{!migration.workflow?.production_qualified?' — qualification required':''}</option></select></label>
      <label>Source downtime<select aria-label="Downtime policy" bind:value={policy}><option value="pause">Ask before source downtime</option><option value="automatic">Authorize downtime at start</option></select></label>
      <p class="flow-caption">The default keeps the destination isolated and pauses before shutting down the source. Automatic downtime can be selected only when that is intended.</p>
    </details>
    {#if required.length && !preparationConfirmed}<p class="guided-start-hint">Open Guest preparation to review the requirements before starting.</p>{/if}
    <button class="primary guided-start-button" disabled={startDisabled} onclick={start}>{migration.phase==='DISCOVERED'?(scope==='isolated-rehearsal'?'Start isolated rehearsal':'Start production migration'):'Continue guided migration'}</button>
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
{#if plan}<p class="flow-caption">Downtime policy: {plan.cutover_policy==='automatic'?'Automatic cutover authorized at Start':'Pause for approval before source downtime'}.</p><details class="flow-details"><summary>Run checkpoints · {plan.cursor} of {plan.steps.length} complete</summary><ol class="guided-stages">{#each plan.steps as step,index}<li aria-current={index===plan.cursor?'step':undefined}><span>{index<plan.cursor?'✓':index===plan.cursor?'→':'·'} {step.action?actionLabel(step.action):gates[step.gate!]?.title}</span><small>{index<plan.cursor?'Complete':index===plan.cursor?job?.status==='WAITING'?'Your confirmation':'Current':'Upcoming'}</small></li>{/each}</ol></details>{/if}
