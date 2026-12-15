<script lang="ts">
  import type { WorkspaceData, Environment, Preflight, Submission, ConsoleJob } from './workspace-types';
  import profiles from './guest-profiles.json';
  import { onMount } from 'svelte';
  import ConsoleSetup from './ConsoleSetup.svelte';
  import MigrationActions from './MigrationActions.svelte';
  import GuestSupport from './GuestSupport.svelte';
  import TaskCleanup from './TaskCleanup.svelte';
  let { data, view, onupdate, onnavigate }: { data: WorkspaceData; view: string; onupdate: (data: WorkspaceData) => void; onnavigate: (view: string) => void } = $props();
  let query = $state('');
  let creating = $state(false);
  let sourceId = $state('');
  let profile = $state('');
  let destinationName = $state('');
  let destinationNameEdited = $state(false);
  let selectedId = $state('');
  let busy = $state(false);
  let message = $state('');
  let error = $state('');
  let report = $state<Preflight | null>(null);
  let form = $state<Environment>({name:'',description:'',hyperv_host:'',proxmox_host:'',proxmox_node:'',storage:'',test_vnet:'',production_vnet:''});
  let editing = $state(false);
  const uncertainRequests = new Map<string,{action:string;migrationId?:string;extra:object;requestId:string}>();
  let submissions = $state<Record<string,Submission>>({});
  let submitting = $state(false);
  let connectionError = $state('');
  let sessionExpired = $state(false);
  let refreshVersion = 0;
  let refreshInFlight:Promise<void>|null=null;
  let activeJobs = $derived((data.jobs||[]).some(j=>['QUEUED','RUNNING'].includes(j.status)));
  onMount(() => {
    const timer=setInterval(()=>{if(data.console)refresh().catch(()=>{});},3000);
    const syncSelection = () => {
      selectedId = new URL(window.location.href).searchParams.get('migration') || '';
      if (!selectedId) report = null;
    };
    window.addEventListener('popstate', syncSelection);
    syncSelection();
    return () => { clearInterval(timer); window.removeEventListener('popstate', syncSelection); };
  });
  function newRequestId() {
    // randomUUID is secure-context-only; getRandomValues also works on the private HTTP LAN origin.
    if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }
  async function submit(action:string,migrationId?:string,extra:object={}) {
    if (submitting) return; // Synchronous guard covers clicks before Svelte paints disabled controls.
    const key=migrationId||'environment';
    const pending=uncertainRequests.get(key);
    if (pending && (pending.action!==action || JSON.stringify(pending.extra)!==JSON.stringify(extra)))
      throw new Error('Check the unconfirmed request before submitting another action.');
    const intent=pending||{action,migrationId,extra:JSON.parse(JSON.stringify(extra)),requestId:newRequestId()};
    uncertainRequests.set(key,intent);
    submitting=true;submissions[key]={action,state:'sending'};
    let job:ConsoleJob;
    try {
      job=await request('/api/jobs',{action,...(migrationId?{migration_id:migrationId}:{}),request_id:intent.requestId,...intent.extra});
      uncertainRequests.delete(key);submissions[key]={action,state:'accepted',job};
      // An older polling response must not erase the accepted job acknowledgment.
      refreshVersion++;
      onupdate({...data,jobs:[job,...(data.jobs||[]).filter(j=>j.id!==job.id)]});
    } catch (e) {
      const rejected=e instanceof RequestError && [400,401,403,404,409,422].includes(e.status);
      if (rejected) uncertainRequests.delete(key);
      const conflictMessage=e instanceof Error?e.message.toLowerCase():'';
      const jobConflict=Boolean(migrationId) && (e instanceof RequestError && e.status===409 ||
        conflictMessage.includes('conflicting job') || conflictMessage.includes('another job owns') ||
        conflictMessage.includes('belongs to a guided run'));
      if (jobConflict && migrationId) {
        try {
          const latest: WorkspaceData = await request('/api/workspace');
          onupdate(latest); refreshVersion++;
          const prior=latest.jobs
            ?.filter(j=>j.migration_id===migrationId && ['QUEUED','RUNNING','WAITING'].includes(j.status))
            .sort((a,b)=>Date.parse(b.created_at)-Date.parse(a.created_at))[0];
          if (prior) {
            const note=`This migration already has ${prior.status==='WAITING'?'a check waiting for you':'work in progress'}: ${prior.stage}. No duplicate job was started.`;
            submissions[key]={action:prior.action,state:'accepted',job:prior,message:note};
            return prior;
          }
        } catch { /* Preserve the original rejection when current state is unavailable. */ }
      }
      submissions[key]={action,state:rejected?'rejected':'uncertain',message:e instanceof Error?e.message:'No server acknowledgment received'};
      throw e;
    } finally { submitting=false; }
    // Losing the status refresh does not turn an accepted operation into a failed submission.
    // Drain any pre-submission poll, then fetch state newer than the receipt.
    if (refreshInFlight) { try { await refreshInFlight; } catch {} }
    try { await refresh(); } catch {}
    message=`${action.replaceAll('-',' ')} accepted. Follow its status in the migration panel.`;
    return job;
  }
  async function retrySubmission(migrationId:string) {
    const intent=uncertainRequests.get(migrationId);
    if (intent) await submit(intent.action,intent.migrationId,intent.extra);
  }
  $effect(() => { if (!editing) form = { ...data.environment }; });
  $effect(() => {
    if (!destinationNameEdited) {
      const source = data.inventory.sources.find(item => item.id === sourceId);
      destinationName = source ? source.name : '';
    }
  });
  let rows = $derived(data.migrations.filter(m => `${m.name} ${m.host} ${m.phase}`.toLowerCase().includes(query.toLowerCase())));
  let selected = $derived(data.migrations.find(m => m.id === selectedId));
  let selectedSourceMigration = $derived(existingForSource(sourceId));
  const date = (value: string | null) => value ? new Date(value).toLocaleString('en-GB', {timeZone:'UTC',hour12:false}) + ' UTC' : 'No observation';
  class RequestError extends Error { status:number; constructor(message:string, status:number) { super(message); this.status=status; } }
  function existingForSource(id: string) {
    const source = data.inventory.sources.find(item => item.id === id);
    return source && data.migrations.find(m => m.source_id === source.id && m.host === source.host && m.phase !== 'CLOSED');
  }
  function openExistingMigration(migration: WorkspaceData['migrations'][number]) {
    selectedId = migration.id; report = null; creating = false; error = '';
    const url = new URL(window.location.href);
    url.searchParams.set('migration', migration.id);
    window.history.pushState({view:'Migrations', migrationId:migration.id}, '', url);
  }
  async function createMigration() {
    try {
      const result = await request('/api/migrations',{source_id:sourceId,guest_profile:profile||null,destination_name:destinationName.trim()});
      selectedId=result.id;report=null;creating=false;
      const url = new URL(window.location.href);
      url.searchParams.set('migration', result.id);
      window.history.pushState({view:'Migrations', migrationId:result.id}, '', url);
      await refresh();
      message='Migration record created. No VM operation has been started yet.';
    } catch (e) {
      if (e instanceof RequestError && e.status === 409 && /migration already exists/i.test(e.message)) {
        let existing: WorkspaceData['migrations'][number] | undefined;
        try {
          const latest: WorkspaceData = await request('/api/workspace');
          onupdate(latest);
          const source = latest.inventory.sources.find(item => item.id === sourceId);
          existing = source && latest.migrations.find(m => m.source_id === source.id && m.host === source.host && m.phase !== 'CLOSED');
        }
        catch { /* Keep the conflict actionable even if its refresh also fails. */ }
        if (existing) { openExistingMigration(existing); return; }
        throw new Error('This source already has a migration record. Refresh the migration list and open that record; no new record was created.');
      }
      throw e;
    }
  }
  async function request(path: string, payload?: object) {
    const response = await fetch(path, {signal:AbortSignal.timeout(15000),...(payload ? {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)} : {})});
    if (response.status===401) sessionExpired=true;
    const result = await response.json();
    if (!response.ok) throw new RequestError(response.status===401?'Your session expired. Sign in again to continue.':result.error || 'Request failed',response.status);
    return result;
  }
  async function refresh() {
    // Coalesce polls so a slow/unreachable server cannot accumulate requests or
    // continually invalidate the timeout that should warn the operator.
    if (refreshInFlight) return refreshInFlight;
    const version=++refreshVersion;
    refreshInFlight=(async () => {
      try {
        const latest=await request('/api/workspace');
        if(version===refreshVersion){onupdate(latest);connectionError='';sessionExpired=false;}
      } catch(e) {
        if(version===refreshVersion) connectionError=e instanceof Error?e.message:'Status updates unavailable';
        throw e;
      } finally { refreshInFlight=null; }
    })();
    return refreshInFlight;
  }
  async function run(operation: () => Promise<void>) {
    if (busy) return;
    busy = true; error = ''; message = '';
    try { await operation(); } catch (e) { error = e instanceof Error ? e.message : 'Request failed'; }
    finally { busy = false; }
  }
  function returnToQueue() {
    selectedId = ''; report = null; creating = false; message = ''; error = '';
    const url = new URL(window.location.href);
    url.searchParams.delete('migration');
    window.history.pushState({view:'Migrations'}, '', url);
  }
</script>

<div class="workbench">
  <div class="workbench-toolbar"><span class="subtle">Inventory observed · {date(data.inventory.observed_at)}</span><button class="secondary" disabled={busy} onclick={() => run(async () => { await refresh(); message = 'Latest inventory observation and migration states loaded.'; })}>↻ Refresh data</button></div>
  {#if connectionError && !selected}<p class="workspace-error" role="alert">Status updates unavailable: {connectionError} {#if sessionExpired}<a href="/">Sign in again</a>{/if}</p>{/if}
  {#if error}<p class="workspace-error" role="alert">{error}</p>{/if}
  {#if message}<p class="workspace-message" role="status">{message}</p>{/if}
  {#if data.console && !data.environment.name}<p class="workspace-message">Start with your environment name and host addresses. Connect the hosts, then discover storage and networks.</p>{/if}
  {#if view === 'Environment'}
    <section class="detail workspace-settings"><div class="section-heading"><h2>Environment settings</h2><span class="subtle">Non-secret configuration</span></div><p>Configure where migrations will run. Credentials remain managed on the appliance.</p>
      <form onsubmit={(event) => { event.preventDefault(); run(async () => { await request('/api/environment',form); editing=false; await refresh(); message='Environment settings saved.'; }); }}>
        <div class="settings-grid">{#each [['name','Workspace name'],['description','Description'],['hyperv_host','Hyper-V host'],['proxmox_host','Proxmox host'],['proxmox_node','Proxmox node'],['storage','Destination storage'],['test_vnet','Isolated test network'],['production_vnet','Production network']] as [key,label]}<label>{label}{#if data.console && ((key==='storage'&&data.inventory.storages.length)||(['test_vnet','production_vnet'].includes(key)&&data.inventory.networks?.length))}<select aria-label={label} value={form[key as keyof Environment]} onchange={event=>{editing=true;form[key as keyof Environment]=event.currentTarget.value;}}><option value="">Select {label.toLowerCase()}</option>{#each (key==='storage'?data.inventory.storages:(data.inventory.networks||[])) as value}<option {value}>{value}</option>{/each}</select>{:else}<input aria-label={label} value={form[key as keyof Environment]} oninput={(event) => { editing=true; form[key as keyof Environment]=event.currentTarget.value; }} placeholder={key === 'production_vnet' ? 'Set from the intended source network' : ''} />{/if}</label>{/each}</div>
        <div class="form-footer"><span class="subtle">Test and production networks must differ.</span><button class="primary" disabled={busy||activeJobs}>Save settings</button></div>
      </form>
    </section>
    {#if data.console}<ConsoleSetup {data} {request} {refresh} {run} {submit}/>{/if}
  {:else if view === 'Migrations'}
    {#if !selected}
    <div class="section-heading"><h2>Migration queue <span>{data.migrations.length}</span></h2><button class="primary" disabled={busy || !data.inventory.sources.length} onclick={() => {const next=!creating;creating=next;destinationNameEdited=false;error='';if(next){sourceId='';profile='';}}}>+ New migration</button></div>
    {#if creating}
      <section class="detail create-panel">
        <h2>Create migration</h2>
        <p>Choose an observed source. Existing migrations open their current record; a new record does not start VM work.</p>
        <form onsubmit={(event) => {event.preventDefault();run(createMigration);}}>
          <label>Source VM
            <select aria-label="Source VM" required bind:value={sourceId} onchange={() => {profile='';destinationNameEdited=false;}}>
              <option value="">Select a source VM</option>
              {#each data.inventory.sources as source}
                <option value={source.id}>{source.name} · {source.host}{existingForSource(source.id)?' · already tracked':''}</option>
              {/each}
            </select>
          </label>
          {#if selectedSourceMigration}
            <div class="existing-migration" role="status">
              <div><strong>Already tracked · {selectedSourceMigration.phase.replaceAll('_',' ').toLowerCase()}</strong>
                <p>This source already has a migration record. No duplicate record or job will be created.</p></div>
              <button type="button" class="primary" onclick={() => openExistingMigration(selectedSourceMigration!)}>Open existing migration</button>
            </div>
          {:else}
            <div class="settings-grid">
              <label>Guest profile<select aria-label="Guest profile" bind:value={profile}><option value="">Choose before creating destination</option>{#each profiles as p}<option value={p.id}>{p.name}</option>{/each}</select></label>
              <label>Proxmox VM name<input aria-label="Proxmox VM name" required minlength="1" maxlength="100" pattern="[A-Za-z0-9][A-Za-z0-9_.-]*" bind:value={destinationName} oninput={() => destinationNameEdited=true} placeholder="Same as source by default" /></label>
            </div>
            <div class="form-footer"><span class="subtle">One source VM maps to one Proxmox VM. Review guest and network checks before migration starts.</span><button class="primary" disabled={busy||!sourceId||!profile||!destinationName.trim()}>Create migration record</button></div>
          {/if}
        </form>
      </section>
    {/if}
    <div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input aria-label="Search controller migrations" placeholder="Search migrations…" bind:value={query}/></label></div>
    <section class="queue" aria-label="Controller migration queue"><div class="queue-labels"><span>Virtual machine</span><span>Destination</span><span>Stage</span><span>Readiness</span></div>{#each rows as migration}<button class="queue-row" aria-label={`Open migration ${migration.name}`} onclick={() => openExistingMigration(migration)}><span class="vm-cell"><span class="vm-icon">▱</span><span><strong>{migration.name}</strong><small>{migration.host} · {migration.disk_count} disk(s)</small></span></span><span class="destination">{migration.destination_vmid ? `VM ${migration.destination_vmid}` : (migration.destination_name || 'Not allocated')}</span><span class="stage">{migration.phase.replaceAll('_',' ').toLowerCase()}</span><span class="subtle">{migration.workflow?.completion ? migration.workflow.completion.outcome.replaceAll('_',' ').toLowerCase() : migration.workflow?.title || (migration.validation.baseline_verified ? 'Baseline recorded' : 'Baseline pending')}</span></button>{:else}<div class="empty"><strong>{query ? 'No migrations match' : 'No migration records yet'}</strong><p>{query ? 'Try a different search.' : 'Create a record from the observed source inventory.'}</p></div>{/each}</section>
    {/if}
    {#if selected}<div class="migration-detail-nav"><button type="button" class="text-button" onclick={returnToQueue}><span aria-hidden="true">←</span> All migrations</button><span>{selected.name}</span></div><section class="detail migration-detail-page"><div class="detail-heading"><div><div class="eyebrow">MIGRATION STATUS</div><h2>{selected.name}</h2></div><button class="secondary" disabled={busy} onclick={() => run(async () => {report=await request(`/api/migrations/${selected!.id}/preflight`);})}>Check source</button></div><div class="workspace-state"><p>{selected.phase.replaceAll('_',' ').toLowerCase()} <span class="note-divider">·</span> Updated {date(selected.updated_at)}</p><div class="state-facts"><span>{selected.processor_count} vCPU</span><span>{selected.memory_startup_bytes / 1073741824} GiB RAM</span><span>Generation {selected.generation}</span><span>{selected.guest_profile || 'Guest profile not selected'}</span></div>{#if data.console}<MigrationActions migration={selected} {data} {run} {submit} submission={submissions[selected.id]} requestBusy={busy} {submitting} {connectionError} {sessionExpired} {refresh} {retrySubmission}/>{:else}<p>No destination allocation or execution is performed from this workspace yet.</p>{/if}
      {#if report}<details class="flow-details status-details" open><summary>Source checks</summary><div class="preflight-report">{#each report.checks as check}<div class="gate"><span class:passed={check.passed} class="gate-icon">{check.passed?'✓':'—'}</span><div><strong>{check.name}</strong><p>{check.detail}</p></div><span class="subtle">{check.passed?'Ready':'Needs attention'}</span></div>{/each}{#if report.guest_preparation}<h3 class="preparation-title">{report.guest_preparation.profile.name} preparation</h3>{#each report.guest_preparation.blockers as blocker}<p>{blocker}</p>{/each}{/if}<p class="preflight-note">{report.note}</p></div></details>{/if}
      {#if selected.storage}<details class="flow-details status-details" open={!selected.storage.passed}><summary>Storage details <span class="detail-state">{selected.storage.passed ? 'Ready' : 'Needs attention'}</span></summary><div class="storage-summary" role="status"><strong>{(selected.storage.free_bytes/1073741824).toFixed(1)} GiB free of {(selected.storage.total_bytes/1073741824).toFixed(1)} GiB</strong><p class:workspace-error={!selected.storage.passed}>{selected.storage.detail}</p></div></details>{/if}
      {#if data.console}<TaskCleanup migration={selected} jobs={(data.jobs||[]).filter(j=>j.migration_id===selected!.id)} busy={busy||submitting} {request} {run} {refresh}/>{/if}
      <details class="flow-details"><summary>State history</summary>{#each selected.history as event}<p class="history-line">{event.event.replaceAll('_',' ')} <small>{date(event.at)}</small></p>{/each}</details></div></section>{/if}
  {:else if view === 'Infrastructure'}
    {#if data.appliance_storage}<section class="detail storage-summary"><h2>Appliance storage</h2><p>{(data.appliance_storage.free_bytes/1073741824).toFixed(1)} GiB free of {(data.appliance_storage.total_bytes/1073741824).toFixed(1)} GiB</p><p>Use a staging volume of 512 GiB or larger as a starting point. Each migration checks its actual disk sizes and available capacity before capturing data.</p></section>{/if}
    <section class="inventory"><div class="section-heading"><h2>Hyper-V sources</h2><span class="subtle">{data.inventory.sources.length} observed</span></div>{#each data.inventory.sources as source}<div class="inventory-row"><span class="vm-icon">▱</span><div><h3>{source.name}</h3><p>{source.host} · {source.processor_count} vCPU · {source.memory_startup_bytes / 1073741824} GiB · {source.status}</p></div><button class="secondary" onclick={() => {sourceId=source.id;destinationNameEdited=false;creating=true;onnavigate('Migrations');}}>Plan migration</button></div>{:else}<p>No source inventory is available.</p>{/each}</section>
    <section class="inventory"><div class="section-heading"><h2>Proxmox destinations</h2><span class="subtle">{data.inventory.destinations.length} observed</span></div>{#each data.inventory.destinations as vm}<div class="inventory-row"><span class="vm-icon">▱</span><div><h3>{vm.name}</h3><p>VM {vm.vmid} · {vm.node} · {vm.status}</p></div></div>{/each}<p class="inventory-note">Observed storage: {data.inventory.storages.join(', ') || 'None'}</p></section>
  {:else}<section class="validation-page"><GuestSupport /><div class="detail-footer"><span>Qualification guidance applies to the selected guest and workload.</span></div></section>{/if}
{#if data.console && view !== 'Migrations'}<section class="detail workspace-settings"><div class="section-heading"><h2>Jobs</h2><span class="subtle">Updates automatically</span></div>{#each (data.jobs||[]).filter(j=>!selectedId||view!=='Migrations'||j.migration_id===selectedId).slice(0,15) as job}<div class="job-row"><div><strong>{job.action.replaceAll('-',' ')}</strong><p>{job.stage} · {date(job.created_at)}</p>{#if job.error}<p class="workspace-error">{job.error}</p>{/if}{#if job.status==='SUCCEEDED'&&job.result&&['test-connections','prepare-source','sync','baseline'].includes(job.action)}<details class="job-detail"><summary>Result details</summary><pre>{JSON.stringify(job.result,null,2)}</pre></details>{/if}</div><div class="task-controls"><span class="stage">{job.cancel_requested&&['QUEUED','RUNNING'].includes(job.status)?'Cancellation requested':job.status.toLowerCase()}</span>{#if !job.migration_id}{#if ['QUEUED','RUNNING'].includes(job.status)}<button class="secondary" disabled={busy||job.cancel_requested} onclick={()=>run(async()=>{await request(`/api/jobs/${job.id}/cancel`,{confirm:true});await refresh();})}>Cancel after current operation</button>{:else if ['SUCCEEDED','FAILED','CANCELLED'].includes(job.status)&&!job.recovery_required}<button class="text-button" disabled={busy} onclick={()=>run(async()=>{await request(`/api/jobs/${job.id}/archive`,{confirm:true});await refresh();message='Finished task cleared; audit record retained.';})}>Clear finished task</button>{/if}{/if}</div></div>{:else}<p>No jobs yet. Connection tests and migration actions appear here.</p>{/each}</section>{/if}
</div>
