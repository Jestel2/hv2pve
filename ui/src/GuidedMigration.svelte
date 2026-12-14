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
  let confirmation=$state('');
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
  let required=$derived(gate?gates[gate]?.checks||[]:preparation?(profile?.checks||[]).map(c=>[c,c.replaceAll('-',' ')]):[]);
  $effect(()=>{
    const key=`${migration.id}:${job?.id}:${plan?.cursor}`;
    if(key!==formKey){formKey=key;checks=[];confirmation='';}
  });
  function start(){return act('start-run',{confirm:confirmation,cutover_policy:policy,scope,...(migration.phase==='DISCOVERED'?{consistency}:{}),checks});}
  function proceed(){return act('continue-run',{confirm:migration.name,run_id:job!.id,gate,checks});}
</script>

{#if !job}
  <div class="guided-setup">
    <h4>{migration.phase==='DISCOVERED'?'Start a guided migration':'Continue as a guided migration'}</h4>
    <p>Choose how far the run may go. The server handles each stage and pauses when it needs your guest checks. You can close this tab while it works.</p>
    {#if migration.phase!=='DISCOVERED'}<p class="flow-caption">Existing baseline, destination and completed work are retained.</p>{/if}
    <label>Before source downtime<select aria-label="Downtime policy" bind:value={policy}><option value="pause">Pause and ask before source downtime</option><option value="automatic">Authorize downtime and automatic cutover at Start</option></select></label>
    <p class="flow-caption">{policy==='automatic'?'Start authorizes source shutdown, final synchronization and destination activation after guest checks pass.':'The run prepares and tests the destination, then waits for one cutover approval.'}</p>
    <label>Network scope<select aria-label="Guided network scope" bind:value={scope}><option value="isolated-rehearsal">Isolated migration run</option><option value="production" disabled={!migration.workflow?.production_qualified}>Production migration{!migration.workflow?.production_qualified?' — qualification required':''}</option></select></label>
    <p class="flow-caption">The run finishes with the destination active on {migration.workflow?.cutover_network||'the configured cutover network'} and the source off. Recovery material remains retained.</p>
    {#if migration.phase==='DISCOVERED'}<label>Baseline consistency<select aria-label="Guided capture consistency" bind:value={consistency}><option value="" disabled>Choose consistency</option><option value="ApplicationConsistent">Application consistent</option><option value="CrashConsistent">Crash consistent</option></select></label>{/if}
    {#if migration.phase!=='DISCOVERED'}<p class="flow-caption">The existing baseline is reused. Its recorded consistency is not changed.</p>{/if}
    {#if required.length}<fieldset class="checkpoint-checks"><legend>Source preparation</legend>{#each required as [id,text]}<label><input type="checkbox" value={id} bind:group={checks}/>{text}</label>{/each}</fieldset>{/if}
    <label class="confirm-name">Confirm source name<input aria-label="Confirm guided migration source" bind:value={confirmation} placeholder={migration.name} autocomplete="off"/></label>
    <button class="primary" disabled={disabled||!profile||(migration.phase==='DISCOVERED'&&!consistency)||confirmation!==migration.name||checks.length!==required.length} onclick={start}>{migration.phase==='DISCOVERED'?'Start migration':'Start guided continuation'}</button>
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
