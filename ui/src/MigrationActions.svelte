<script lang="ts">
  import { onMount } from 'svelte';
  import type { Migration, WorkspaceData, Submission } from './workspace-types';
  import ActionReceipt from './ActionReceipt.svelte';
  import GuidedMigration from './GuidedMigration.svelte';
  import profiles from './guest-profiles.json';
  let { migration, data, run, submit, submission, submitting=false, requestBusy=false, connectionError='', sessionExpired=false, refresh, retrySubmission }: {
    migration: Migration; data: WorkspaceData;
    submission?: Submission; submitting?: boolean; requestBusy?: boolean;
    connectionError?: string; sessionExpired?: boolean;
    refresh: () => Promise<void>; retrySubmission: (migrationId:string) => Promise<void>;
    run: (operation: () => Promise<void>) => Promise<void>;
    submit: (action: string, migration?: string, extra?: object) => Promise<any>;
  } = $props();
  let advanced = $state(false);
  let guidedAvailable = $derived(['DISCOVERED','BASELINE_READY','SEEDED','TESTED','SYNCING'].includes(migration.phase));
  let consistency = $state('ApplicationConsistent');
  let selectedProfile = $state('');
  let preparation = $state<string[]>([]);
  let checks = $state<string[]>([]);
  let boot = $state(false);
  let application = $state(false);
  let confirm = $state('');
  let scope = $state('isolated-rehearsal');
  let driverIso = $state('');
  let catalog = $state('');
  let retainWrites = $state(false);
  let evidenceOpen = $state(false);
  let lastPreflightId = '';
  let now = $state(Date.now());
  let formKey = '';
  let w = $derived(migration.workflow);
  let completedStages = $derived((w?.steps || []).filter(step => step.status === 'complete').length);
  let currentStage = $derived((w?.steps || []).find(step => step.status === 'current')?.label);
  let windows = $derived((migration.guest_profile || '').startsWith('windows'));
  let jobs = $derived((data.jobs || []).filter(j => j.migration_id === migration.id));
  let guided = $derived(jobs.find(j=>j.guided && j.status!=='CANCELLED'));
  let activeJob = $derived(jobs.find(j => ['QUEUED', 'RUNNING'].includes(j.status)));
  let globallyBusy = $derived(requestBusy || submitting || Boolean(connectionError) || sessionExpired || submission?.state==='uncertain' || (data.jobs || []).some(j => ['QUEUED', 'RUNNING'].includes(j.status)));
  let recovery = $derived(jobs.find(j => ['FAILED', 'INTERRUPTED'].includes(j.status) && j.recovery_required));
  let receiptJobs = $derived(guided ? jobs.filter(j=>j.id===guided.id) : advanced || recovery || !guidedAvailable ? jobs : []);
  let blocked = $derived(Boolean(recovery));
  let rejectedBaseline = $derived(jobs.some(j => j.recovery_resolved?.kind === 'baseline-consistency-rejected'));
  let rejection = $derived(recovery?.recovery_resolution?.kind === 'baseline-consistency-rejected');
  let disabled = $derived(globallyBusy || blocked);
  let named = $derived(confirm === migration.name);
  let guest = $derived(w?.guest_inspection);
  let guestPassed = $derived(!windows || (guest?.passed && guest.sequence === w?.sequence));
  let elapsed = $derived(activeJob ? Math.max(0, Math.floor((now - Date.parse(activeJob.started_at || activeJob.created_at)) / 1000)) : 0);
  let title = $derived(activeJob?.stage || (recovery ? (rejection ? 'Choose how to recover this capture' : recovery.source_terminal_failure ? 'Capture failed' : 'Inspect before continuing') : w?.title || 'Migration operations'));
  let status = $derived(submission?.state==='sending' ? 'Sending request' : connectionError || sessionExpired ? 'Status unavailable' : submission?.state==='uncertain' ? 'Check submission' : guided?.status==='WAITING' ? 'Waiting for your verification' : activeJob ? (activeJob.status==='QUEUED'?'Queued':'Running') : recovery ? 'Blocked' : ['CLOSED', 'ROLLED_BACK', 'CUTOVER_COMPLETE'].includes(migration.phase) ? 'Complete' : 'Waiting for your action');
  let preflightJob = $derived(jobs.find(j => j.action === 'preflight' && j.status === 'SUCCEEDED'));
  let preflight = $derived(preflightJob?.result);
  let preflightSummary = $derived(preflight ? `Last live preflight · ${preflight.checks.filter((check:any) => check.passed).length}/${preflight.checks.length} passed` : 'No preflight report');
  const cutoverChecks = [
    ['source-normal', 'The source has completed setup and ordinary sign-in.'],
    ['destination-signin', 'The latest isolated destination reaches ordinary sign-in and preserves the source identity.'],
    ['workload', 'I verified the application and its data after the latest sync.'],
    ['network', 'I verified network mapping and duplicate-identity isolation.'],
    ['recovery', 'The source recovery point is retained and the rollback plan is understood.'],
  ];
  const validationChecks = [
    ['signin', 'Ordinary sign-in reaches a usable desktop.'],
    ['workload', 'The application and its data are correct.'],
    ['network', 'Network connectivity and machine identity are correct.'],
  ];
  // Polling preserves partly completed forms. Authoritative phase changes reset
  // attestations so a previous boot's confirmation cannot approve the next one.
  $effect(() => {
    const key = `${migration.id}:${migration.phase}:${w?.sequence}:${w?.source_stopped_at}:${w?.final_sync_at}:${w?.destination_started_at}:${rejectedBaseline}`;
    if (key !== formKey) {
      formKey = key; checks = []; preparation = []; confirm = ''; boot = false; application = false; retainWrites = false;
      driverIso = w?.driver_iso || ''; catalog = '';
      consistency = rejectedBaseline ? '' : 'ApplicationConsistent'; selectedProfile = migration.guest_profile || '';
    }
  });
  // Passing checks stay out of the way; a failed check opens the details so the
  // operator sees the blocker without having to hunt through the diagnostics.
  // Do this only for a new preflight receipt so polling does not fight the user
  // when they choose to inspect a passing report.
  $effect(() => {
    if (preflightJob && preflight && preflightJob.id !== lastPreflightId) {
      lastPreflightId = preflightJob.id;
      evidenceOpen = preflight.checks.some((check:any) => !check.passed);
    }
  });
  onMount(() => { const timer = setInterval(() => now = Date.now(), 1000); return () => clearInterval(timer); });
  function act(action: string, extra: object = {}) { return run(async () => { await submit(action, migration.id, extra); }); }
  function confirmed(action: string, extra: object = {}) { return act(action, { confirm, ...extra }); }
  function date(value?: string | null) { return value ? new Date(value).toLocaleString() : 'Not recorded'; }
</script>

<div class="migration-flow">
  {#if w}
    <section class="phase-overview" aria-label="Migration progress">
      <div class="phase-overview-heading"><strong>{w.completion || ['CLOSED', 'ROLLED_BACK', 'CUTOVER_COMPLETE'].includes(migration.phase) ? 'Migration complete' : currentStage || 'Ready to start'}</strong><span>{completedStages} of {w.steps.length} stages</span></div>
      <progress max={Math.max(w.steps.length, 1)} value={completedStages} aria-label="Completed migration stages"></progress>
      <details class="flow-details phase-details"><summary>View all migration stages</summary>
        <ol class="phase-track" aria-label="Migration phases">
          {#each w.steps as step, index}
            <li class:done={step.status === 'complete'} class:current={step.status === 'current'} class:skipped={step.status === 'not-run'} aria-current={step.status === 'current' ? 'step' : undefined}>
              <span class="phase-number" aria-hidden="true">{step.status === 'complete' ? '✓' : index + 1}</span>
              <span>{step.label}<small>{step.status === 'complete' ? 'Verified' : step.status === 'not-run' ? 'Not run' : step.status === 'current' ? 'Current phase' : 'Upcoming'}</small></span>
            </li>
          {/each}
        </ol>
      </details>
    </section>
  {/if}
  <section class="current-operation" aria-label="Current migration phase" aria-busy={submission?.state==='sending'}>
    <div class="operation-heading"><div><div class="eyebrow">{w?.scope === 'production' ? 'PRODUCTION MIGRATION' : 'SOURCE → DESTINATION'}</div><h3>{title}</h3></div><span class="flow-status" class:running={Boolean(activeJob)} class:blocked class:complete={status === 'Complete'}>{status}</span></div>
    <ActionReceipt {submission} jobs={receiptJobs} disabled={requestBusy||submitting||sessionExpired} retry={() => run(() => retrySubmission(migration.id))}/>
    {#if connectionError || sessionExpired}<div class="action-receipt receipt-error" role="alert"><strong>{sessionExpired?'Sign in required':'Status updates unavailable'}</strong><p>{sessionExpired?'Your session expired. Sign in again to see current progress.':connectionError}</p>{#if sessionExpired}<a class="secondary" href="/">Sign in again</a>{:else}<button class="secondary" disabled={requestBusy||submitting} onclick={() => run(refresh)}>Refresh status</button>{/if}</div>{/if}
    {#if w}<div class="operation-facts"><span>Source <strong>{w.source_state}</strong></span><span>Destination <strong>{migration.destination_vmid ? `VM ${migration.destination_vmid} · ${w.destination_powered_on ? 'running' : 'stopped'}` : 'Not created'}</strong></span><span>Verified sync <strong>{w.sequence}</strong></span></div><p class="flow-caption">Recorded controller state · {date(migration.updated_at)}</p>{/if}
    {#if !recovery && (guided || (!advanced && guidedAvailable))}
      <GuidedMigration {migration} job={guided} disabled={disabled || (!guided && migration.storage?.passed===false)} {act}/>
    {:else if activeJob}
      <div class="running-operation" role="status" aria-live="polite"><progress aria-label="Migration operation running"></progress><p>{Math.floor(elapsed / 60)}m {elapsed % 60}s elapsed · Checkpoints are saved as operations finish.</p></div><p>You can leave this page and return. The server owns the job.</p>
    {:else if recovery}
      {#if rejection}<p>The provider could not produce the requested application-consistent baseline. Its rejected reference point is removed; the exported files and failure record are retained.</p><p>Acknowledge this failed attempt, then explicitly choose consistency for a new capture.</p>{:else}<p class="workspace-error">{recovery.error}</p><p>{recovery.source_terminal_failure ? 'This source task finished unsuccessfully. It cannot be resumed. Inspect it to check whether the failure can be safely acknowledged.' : 'Inspect the live state before resuming the same recorded job. Uncertain disk writes stay blocked and are never blindly repeated.'}</p>{/if}
      <button class="secondary" disabled={globallyBusy} onclick={() => act('inspect-recovery', {recovery_job: recovery!.id})}>Inspect interrupted job</button>
      {#if rejection}<label class="confirm-name">Confirm source name<input aria-label="Confirm failed capture source" bind:value={confirm} autocomplete="off" placeholder={migration.name}/></label><button class="primary" disabled={globallyBusy || !named} onclick={() => confirmed('resolve-baseline-failure', {recovery_job: recovery!.id})}>Acknowledge failed capture</button><details class="flow-details"><summary>Technical failure details</summary><p>{recovery.error}</p></details>
      {:else if recovery.recovery_inspected_at && recovery.resumable}<label class="confirm-name">Confirm source name<input aria-label="Confirm recovery source" bind:value={confirm} autocomplete="off" placeholder={migration.name}/></label><button class="primary" disabled={globallyBusy || !named} onclick={() => confirmed('resume-job', {recovery_job: recovery!.id})}>Resume verified checkpoints</button>{/if}
    {:else if migration.phase === 'DISCOVERED'}
      <p>Run live preflight, then capture a frozen source image. Transfer and verification must finish before a destination can be created.</p><div class="flow-actions"><button class="secondary" disabled={disabled} onclick={() => act('preflight')}>Run live preflight</button><label>Capture consistency<select aria-label="Capture consistency" bind:value={consistency}><option value="" disabled>Choose consistency</option><option value="ApplicationConsistent">Application consistent</option><option value="CrashConsistent">Crash consistent</option></select></label><button class="primary" disabled={disabled || !consistency || !w?.checkpoints.preflight?.passed} onclick={() => act('baseline', {consistency})}>Capture baseline</button></div><p class="flow-caption">{consistency === 'CrashConsistent' ? 'Crash consistency captures disk state without proving application quiescence. Validate the recovered guest and workload.' : 'Application consistency requires provider and guest support. A failed capture is never silently downgraded.'}</p>{#if rejectedBaseline}<p class="flow-caption">The previous failed attempt is retained. This will create a separate capture; choose consistency explicitly.</p>{/if}
    {:else if migration.phase === 'BASELINE_READY'}
      <p>The baseline is recorded. Confirm source preparation before creating the isolated destination.</p><fieldset class="checkpoint-checks"><legend>Preparation checkpoint</legend>{#each profiles.find(p => p.id === migration.guest_profile)?.checks || [] as check}<label><input type="checkbox" value={check} bind:group={preparation}/>{check.replaceAll('-', ' ')}</label>{/each}</fieldset><button class="primary" disabled={disabled || !migration.guest_profile || preparation.length !== profiles.find(p => p.id === migration.guest_profile)?.checks.length} onclick={() => act('seed', {checks: preparation})}>Create isolated destination</button>
    {:else if migration.phase === 'SEEDED'}
      <p>Verify ordinary sign-in and the workload on the isolated clone, then stop it before recording validation.</p>
      <div class="flow-actions">{#if w?.destination_powered_on}<button class="primary" disabled={disabled} onclick={() => act('test-stop')}>{submission?.state==='sending' && submission.action==='test-stop'?'Sending stop request…':'Stop isolated test'}</button>{:else}<button class="secondary" disabled={disabled || w?.destination_powered_on!==false} onclick={() => act('test-start')}>Start isolated test</button>{/if}</div>
      <fieldset class="checkpoint-checks"><legend>Isolated validation checkpoint</legend><label><input type="checkbox" bind:checked={boot}/>I verified ordinary sign-in and the destination boot.</label><label><input type="checkbox" bind:checked={application}/>I verified the application and its data.</label></fieldset><p class="checkpoint-next" role="status">{Number(boot)+Number(application)} of 2 checks selected. {w?.destination_powered_on!==false?'Next: Stop isolated test.':!boot||!application?'Confirm both guest checks to continue.':!guestPassed?'Next: Complete the Windows inspection.':'Ready to record isolated validation.'}</p><button class="primary" disabled={disabled || w?.destination_powered_on !== false || !boot || !application || !guestPassed} onclick={() => act('mark-tested', {checks: ['guest-boot', 'application']})}>Record isolated validation</button>{#if w?.destination_powered_on !== false}<p class="flow-caption">Stop the isolated test after checking the guest, then record validation.</p>{/if}{#if !guestPassed}<p class="flow-caption">A passing Windows inspection is also required.</p>{/if}
    {:else if ['TESTED', 'SYNCING', 'CUTOVER_READY'].includes(migration.phase)}
      <p>Synchronize changes with the destination stopped. Test the latest image before scheduling source downtime.</p><div class="flow-actions"><button class="primary" disabled={disabled || w?.destination_powered_on} onclick={() => act('sync')}>Capture and apply sync</button><button class="secondary" disabled={disabled || w?.destination_powered_on} onclick={() => act('test-start')}>Start isolated test</button><button class="secondary" disabled={disabled || !w?.destination_powered_on} onclick={() => act('test-stop')}>Stop isolated test</button></div>
      {#if migration.validation.last_sync_verified}<details class="flow-details"><summary>Prepare cutover</summary><p>Source shutdown, final sync and activation remain separate checkpoints.</p><label>Cutover outcome<select aria-label="Cutover scope" bind:value={scope}><option value="isolated-rehearsal">Keep destination isolated</option><option value="production" disabled={!w?.production_qualified}>Move destination to production{!w?.production_qualified ? ' — guest qualification required' : ''}</option></select></label><p class="flow-caption">The isolated option validates this migration without claiming a production cutover.</p><fieldset class="checkpoint-checks"><legend>Cutover readiness</legend>{#each cutoverChecks as [id, text]}<label><input type="checkbox" value={id} bind:group={checks}/>{text}</label>{/each}</fieldset><label class="confirm-name">Confirm source name<input aria-label="Confirm cutover source" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label><button class="primary" disabled={disabled || !named || checks.length !== cutoverChecks.length || w?.destination_powered_on || !guestPassed} onclick={() => confirmed('authorize-cutover', {scope, checks})}>Authorize cutover</button>{#if w?.destination_powered_on}<p class="flow-caption">Stop the isolated destination before authorization.</p>{/if}{#if !guestPassed}<p class="flow-caption">Inspect Windows on the latest synchronized image first.</p>{/if}</details>{/if}
    {:else if migration.phase === 'CUTOVER_IN_PROGRESS'}
      <label class="confirm-name">Confirm source name<input aria-label="Confirm stage source" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label>
      {#if !w?.source_stopped_at}<p>This gracefully shuts down the source. The destination remains stopped and isolated.</p><button class="primary" disabled={disabled || !named} onclick={() => confirmed('stop-source')}>Shut down source</button>
      {:else if !w?.final_sync_at}<p>The source is off. Capture its final changes and verify the entire destination disk.</p><button class="primary" disabled={disabled || !named} onclick={() => confirmed('final-sync')}>Run final synchronization</button>
      {:else if !w?.destination_started_at}<p>Final synchronization is verified. Move the destination to <strong>{w?.cutover_network}</strong> and start it. The source must remain off.</p><button class="primary" disabled={disabled || !named} onclick={() => confirmed('activate-destination')}>Activate destination</button>
      {:else}<p>Sign in to the destination and verify its workload and network. The source stays off.</p><fieldset class="checkpoint-checks"><legend>Cutover validation checkpoint</legend>{#each validationChecks as [id, text]}<label><input type="checkbox" value={id} bind:group={checks}/>{text}</label>{/each}</fieldset><button class="primary" disabled={disabled || !named || checks.length !== 3 || !guestPassed} onclick={() => confirmed('record-cutover', {checks})}>Record successful cutover</button>{#if !guestPassed}<p class="flow-caption">Run the Windows inspection below after this boot.</p>{/if}{/if}
    {:else if migration.phase === 'ROLLBACK_IN_PROGRESS'}
      <p>The destination is stopped and isolated. Its writes are retained in <strong>{w?.retained_snapshot}</strong>; they are not copied back to the source.</p><label class="confirm-name">Confirm source name<input aria-label="Confirm rollback source" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label>
      {#if !w?.checkpoints['source-restarted']}<button class="primary" disabled={disabled || !named} onclick={() => confirmed('restart-source')}>Restart original source</button>{:else}<fieldset class="checkpoint-checks"><legend>Original source validation</legend>{#each validationChecks as [id, text]}<label><input type="checkbox" value={id} bind:group={checks}/>{text}</label>{/each}</fieldset><button class="primary" disabled={disabled || !named || checks.length !== 3} onclick={() => confirmed('record-rollback', {checks})}>Record successful rollback</button>{/if}
    {:else if ['CUTOVER_COMPLETE', 'ROLLED_BACK'].includes(migration.phase)}
      <p>{migration.phase === 'ROLLED_BACK' ? 'The original source is restored and verified. Destination writes and recovery snapshots remain retained.' : 'The destination is verified and the source remains off. Keep recovery material until your retention requirements are met.'}</p><label class="confirm-name">Confirm source name<input aria-label="Confirm closure source" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label><button class="primary" disabled={disabled || !named} onclick={() => confirmed('close-migration')}>Close migration record</button><p class="flow-caption">Closing retains both VMs, disks, snapshots and evidence.</p>
    {:else if migration.phase === 'CLOSED'}<p>This migration is closed. Its verified outcome and checkpoints remain available below.</p><a class="primary report-download" href={`/api/migrations/${migration.id}/report`} download={`hv2pve-${migration.id}-report.json`}>Download migration report</a>{/if}
    {#if !guided && guidedAvailable && !recovery}<button class="text-button advanced-toggle" disabled={globallyBusy} onclick={()=>advanced=!advanced}>{advanced?'Return to migration':'Advanced migration controls'}</button>{/if}
  </section>
  {#if !migration.guest_profile && ['DISCOVERED', 'BASELINE_READY'].includes(migration.phase)}
    <details class="flow-details" open={migration.phase === 'BASELINE_READY'}><summary>Guest operating system · Selection required</summary><p>Choose the guest profile to load its preparation checks before creating the destination.</p><label>Guest operating system<select aria-label="Migration guest profile" bind:value={selectedProfile}><option value="">Choose guest operating system</option>{#each profiles as profile}<option value={profile.id}>{profile.name}</option>{/each}</select></label><button class="secondary" disabled={disabled || !selectedProfile} onclick={() => act('select-guest-profile', {guest_profile:selectedProfile})}>Save guest profile</button></details>
  {/if}
  {#if !activeJob && !blocked && ['CUTOVER_IN_PROGRESS', 'CUTOVER_COMPLETE'].includes(migration.phase) && w?.source_stopped_at}
    <details class="flow-details rollback-option"><summary>Roll back to the original source</summary><p>Stop the destination, retain its post-cutover writes, and restore its isolated network. Restarting the source is a separate next step.</p><label class="checkpoint-label"><input type="checkbox" bind:checked={retainWrites}/>I understand destination writes are retained for reconciliation, not reverse-synchronized.</label><label class="confirm-name">Confirm source name<input aria-label="Confirm rollback request" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label><button class="secondary" disabled={disabled || !named || !retainWrites} onclick={() => confirmed('begin-rollback', {checks: ['retain-destination-writes']})}>Stop and preserve destination</button></details>
  {/if}
  {#if windows && migration.destination_vmid && !['CLOSED', 'ROLLED_BACK', 'ROLLBACK_IN_PROGRESS'].includes(migration.phase)}
    <details class="flow-details" open={!guestPassed && migration.phase === 'SEEDED'}><summary>Windows preparation & checks <span class="detail-state">{guestPassed ? 'Passed' : 'Check required'}</span></summary><p>Preserve the installed Windows identity and ordinary sign-in. Complete setup on the source; do not use Sysprep or reset OOBE for this migration.</p><div class="flow-actions"><button class="secondary" disabled={globallyBusy || !w?.destination_powered_on} onclick={() => act('inspect-guest')}>Inspect Windows</button></div>
      {#if guest}<div class="guest-result"><p><strong>{guest.passed ? 'Windows checks passed' : 'Windows checks need attention'}</strong> · {date(guest.observed_at)} · sync {guest.sequence}</p><p>Setup {guest.setup} · OOBE {guest.oobe} · Audit {guest.audit} · {guest.device_errors.length} device errors</p>{#if guest.identity_error}<p class="workspace-error">{guest.identity_error}</p>{/if}{#each guest.device_errors as device}<p>{device.Name} — code {device.ConfigManagerErrorCode}</p>{/each}<p class="flow-caption">Machine identity: {guest.machine_guid}. Compare with your source. Desktop process detection does not replace your sign-in confirmation.</p></div>{/if}
      <details class="flow-details"><summary>Prepare driver media and fixed RAM</summary><p>With the clone stopped, retain its current writes, restore the last verified source image, configure fixed RAM and attach an existing VirtIO ISO.</p><label>Existing Proxmox ISO volume<input aria-label="Driver ISO volume" bind:value={driverIso} placeholder="storage:iso/virtio-win.iso"/></label><label class="confirm-name">Confirm source name<input aria-label="Confirm Windows preparation" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label><button class="secondary" disabled={disabled || !named || !driverIso || w?.destination_powered_on || ['CUTOVER_IN_PROGRESS', 'CUTOVER_COMPLETE'].includes(migration.phase)} onclick={() => confirmed('prepare-windows-hardware', {driver_iso: driverIso})}>Prepare isolated hardware</button></details>
      {#if guest?.drivers.length}<label>Signed firmware-device package<select aria-label="Signed Windows driver" bind:value={catalog}><option value="">Choose the package matching this Windows version</option>{#each guest.drivers.filter(d => d.valid && d.publisher?.includes('Microsoft') && d.catalog.includes('amd64')) as driver}<option value={driver.sha256}>{driver.catalog}</option>{/each}</select></label><label class="confirm-name">Confirm source name<input aria-label="Confirm driver installation" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label><button class="secondary" disabled={disabled || !named || !catalog || !w?.destination_powered_on} onclick={() => confirmed('install-windows-driver', {catalog_sha256: catalog})}>Install signed firmware driver</button><p class="flow-caption">The guest verifies the signed package before installation. Inspect again after each restored source image.</p>{/if}
    </details>
  {/if}
  {#if w?.legacy_rehearsal_available && !w.completion}<details class="flow-details"><summary>Reconcile completed lab record</summary><p>Import the retained matching validation receipt after checking its disk proof, snapshots and live closing state. This grants no production qualification.</p><label class="confirm-name">Confirm source name<input aria-label="Confirm legacy migration import" bind:value={confirm} placeholder={migration.name} autocomplete="off"/></label><button class="secondary" disabled={disabled || !named} onclick={() => confirmed('import-rehearsal')}>Import verified validation result</button></details>{/if}
  <details class="flow-details evidence-details" bind:open={evidenceOpen}><summary>Diagnostics & run history <span class="detail-state">{preflightSummary} · {jobs.length} jobs</span></summary><div class="flow-actions"><button class="secondary" disabled={globallyBusy} onclick={() => act('preflight')}>Run live preflight</button><button class="secondary" disabled={globallyBusy} onclick={() => act('inspect-workflow')}>Inspect current VM state</button></div>
    {#if preflight}<div class="preflight-report">{#each preflight.checks as check}<div class="gate"><span class:passed={check.passed} class="gate-icon">{check.passed ? '✓' : '—'}</span><div><strong>{check.name}</strong><p>{check.detail}</p></div></div>{/each}</div>{/if}
    {#if w?.completion}<p><strong>{w.completion.outcome.replaceAll('_', ' ')}</strong> · {w.completion.scope} · {date(w.completion.completed_at)}</p>{/if}
    {#each Object.entries(w?.checkpoints || {}) as [name, checkpoint]}<p class="checkpoint-record"><span>{checkpoint.passed === false ? '—' : '✓'} {name.replaceAll('-', ' ')}{checkpoint.passed === false ? ' · Needs attention' : ''}</span><time>{date(checkpoint.at)}</time></p>{/each}
    {#each jobs.slice(0, 12) as job}<details class="job-detail"><summary>{job.action.replaceAll('-', ' ')} <span>{job.status.toLowerCase()}</span></summary><p>{job.stage} · {date(job.created_at)}</p>{#each job.checkpoints || [] as checkpoint}<p>{checkpoint.status === 'SUCCEEDED' ? '✓' : '—'} {checkpoint.label} · {checkpoint.status.toLowerCase()}</p>{/each}{#if job.error}<p class="workspace-error">{job.error}</p>{/if}{#if job.result}<pre>{JSON.stringify(job.result, null, 2)}</pre>{/if}</details>{/each}
  </details>
</div>
