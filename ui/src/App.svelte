<script lang="ts">
  import demo from './demo.json';
  import GuestSupport from './GuestSupport.svelte';
  import Workbench from './Workbench.svelte';
  import type { WorkspaceData } from './workspace-types';
  let workspace = $state<WorkspaceData | null>(null);
  let needsLogin = $state(false);
  let commissioning = $state(false);
  let username = $state('');
  let password = $state('');
  let loginBusy = $state(false);
  let loginError = $state('');
  function navigateWorkspace(nextView: string) {
    const url = new URL(window.location.href);
    url.searchParams.delete('migration');
    window.history.pushState({view:nextView}, '', url);
    view = nextView;
    query = '';
    window.dispatchEvent(new PopStateEvent('popstate', {state:window.history.state}));
  }
  function syncNavigation(event: PopStateEvent) {
    const url = new URL(window.location.href);
    view = url.searchParams.has('migration') ? 'Migrations' : (event.state?.view || 'Migrations');
    query = '';
  }
  async function loadWorkspace() {
    const response = await fetch('/api/workspace');
    if (response.ok) {
      workspace = await response.json();
      if (workspace?.console && !workspace.environment.name) view = 'Environment';
    }
  }
  async function login(event: SubmitEvent) {
    event.preventDefault(); loginBusy = true; loginError = '';
    try {
      const response = await fetch('/api/login', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({username,password})});
      password = '';
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Sign-in failed');
      needsLogin = false; await loadWorkspace();
    } catch (error) { loginError = error instanceof Error ? error.message : 'Sign-in failed'; }
    finally { password=''; loginBusy=false; }
  }

  import { onMount } from 'svelte';
  let snapshot = $state<typeof demo | null>(null);
  let loadError = $state('');
  // Theme belongs to this browser; it never changes environment or migration state.
  let darkMode = $state(document.documentElement.dataset.theme === 'dark');
  function toggleTheme() {
    darkMode = !darkMode;
    const theme = darkMode ? 'dark' : 'light';
    document.documentElement.dataset.theme = theme;
    document.querySelector<HTMLMetaElement>('meta[name="theme-color"]')!.content = darkMode ? '#10151d' : '#f7f8fa';
    try { localStorage.setItem('hv2pve:theme', theme); } catch { /* Switching still works when storage is unavailable. */ }
  }
  const demoMode = location.protocol === 'file:' || new URLSearchParams(location.search).get('demo') === '1';
  onMount(async () => {
    window.addEventListener('popstate', syncNavigation);
    if (new URL(window.location.href).searchParams.has('migration')) view = 'Migrations';
    if (demoMode) { snapshot = demo; selectedCapture = demo.validation.captures.length - 1; return; }
    try {
      const session = await fetch('/api/session');
      if (session.ok) {
        const state = await session.json();
        if (!state.authenticated) { needsLogin=true; commissioning=state.commissioning; return; }
      }
      await loadWorkspace();
    } catch {}
    try {
      const response = await fetch('/api/snapshot');
      if (!response.ok) throw new Error('No environment receipt is available.');
      snapshot = await response.json();
      selectedCapture = (snapshot?.validation.captures.length ?? 1) - 1;
    } catch { loadError = 'Connect an environment receipt to view verified migration evidence.'; }
  });
  // Embedded examples are synthetic. Imported receipts remain read-only observations.
  let view = $state('Migrations');
  let tab = $state('Overview');
  let query = $state('');
  let filter = $state('All migrations');
  let selectedCapture = $state(0);
  let showDetails = $state(true);
  let captures = $derived(snapshot?.validation.captures ?? []);
  let checked = $derived(new Date(snapshot?.checked_at ?? 0).toLocaleString('en-GB', { timeZone: 'UTC', day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }));
  const gates = [
    ['Application consistency', 'The provider returns crash consistency. Application-consistent capture remains blocked.'],
    ['Recovery and transport', 'Resumable network transfer and interrupted destination writes need qualification.'],
    ['Controller authority', 'Unattended execution, ownership and locking are not established.'],
    ['Production readiness', 'Multi-disk guests, fleet scale, cutover and rollback need separate validation.']
  ];
  let matches = $derived(`${snapshot?.migration.name} ${snapshot?.migration.destination_node} native rct isolated verified`.toLowerCase().includes(query.toLowerCase()) && filter !== 'Needs attention');
  function downloadReceipt() {
    const url = URL.createObjectURL(new Blob([JSON.stringify(snapshot, null, 2)], { type: 'application/json' }));
    const a = document.createElement('a'); a.href = url; a.download = demoMode ? 'hv2pve-synthetic-example.json' : 'hv2pve-receipt.json'; a.click(); URL.revokeObjectURL(url);
  }
</script>

{#if needsLogin}
<div class="login-page"><section class="detail login-card"><div class="brand"><span class="brand-symbol">H<span>→</span>P</span><span>HV2PVE</span></div><h1>{commissioning ? 'Set up your console' : 'Welcome back'}</h1><p>{commissioning ? 'Create the operator account, then connect your environment.' : 'Sign in to manage your migration environment.'}</p><form onsubmit={login}><label>Username<input aria-label="Operator username" autocomplete="username" required bind:value={username}/></label><label>Password<input aria-label="Operator password" type="password" autocomplete={commissioning ? 'new-password' : 'current-password'} required minlength="12" bind:value={password}/></label>{#if loginError}<p role="alert" class="workspace-error">{loginError}</p>{/if}<button class="primary" disabled={loginBusy}>{commissioning ? 'Create operator account' : 'Sign in'}</button></form></section></div>
{:else}
<div class="shell">
  <aside class="sidebar">
    <button class="brand" onclick={() => navigateWorkspace('Migrations')} aria-label="HV2PVE home"><span class="brand-symbol">H<span>→</span>P</span><span>HV2PVE</span></button>
    <div class="workspace"><span class="workspace-icon">N</span><div>{workspace?.environment.name || snapshot?.environment.name || 'Environment'}<small>{workspace?.environment.description || snapshot?.environment.description || 'Not configured'}</small></div><span class="chevron">⌄</span></div>
    <nav aria-label="Main navigation">
      {#each [['Migrations', '⇄'], ['Infrastructure', '▤'], ['Validation', '✓'], ['Environment', '⚙']].filter(([label]) => label !== 'Environment' || workspace) as [label, icon]}
        <button class:active={view === label} onclick={() => navigateWorkspace(label)} aria-current={view === label ? 'page' : undefined}><span class="nav-icon" aria-hidden="true">{icon}</span>{label}{#if label === 'Migrations'}<span class="count" aria-hidden="true">{workspace?.migrations.length ?? 1}</span>{/if}</button>
      {/each}
    </nav>
    <div class="sidebar-bottom"><span class="small-dot"></span>{workspace ? 'Controller workspace' : 'Read-only preview'}<small>{workspace ? (workspace.console ? 'Authenticated operator' : 'Local records · execution unavailable') : 'Migration controls are unavailable'}</small></div>
  </aside>

  <div class="body">
    <header class="topbar"><span>Workspace <span class="slash">/</span> <strong>{view}</strong></span><div class="topbar-actions">{#if workspace?.console}<button class="text-button" onclick={async () => {await fetch('/api/logout',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});workspace=null;needsLogin=true;commissioning=false;}}>Sign out</button>{/if}<span class="snapshot-label"><span class="small-dot"></span>{workspace ? 'Controller workspace' : snapshot ? (demoMode ? 'Demo · synthetic data' : 'Saved receipt') : 'Not connected'}</span><button class="theme-toggle" role="switch" aria-label="Dark mode" aria-checked={darkMode} title={darkMode ? 'Switch to light mode' : 'Switch to dark mode'} onclick={toggleTheme}><svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">{#if darkMode}<path d="M20.5 13.2A8.5 8.5 0 0 1 10.8 3.5 8.5 8.5 0 1 0 20.5 13.2Z" />{:else}<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5" />{/if}</svg><span>{darkMode ? 'Dark' : 'Light'}</span></button></div></header>
    <main>
      <div class="page-heading"><div><div class="eyebrow">HYPER-V → PROXMOX</div><h1>{view}</h1><p>{view === 'Migrations' ? 'A clear path from source to verified destination.' : view === 'Infrastructure' ? 'Observed source and destination systems.' : view === 'Environment' ? 'Configure source, storage and isolated networks.' : 'Evidence first. Production readiness comes next.'}</p></div><button class="secondary export" disabled={!snapshot} onclick={downloadReceipt}><span>↓</span> Export receipt</button></div>
      {#if workspace}<Workbench data={workspace} {view} onupdate={value => workspace=value} onnavigate={navigateWorkspace} />{:else}
      {#if snapshot}
      <div class="snapshot-note"><span>{demoMode ? 'Demonstration' : 'Saved observation'}</span><span>{demoMode ? 'Synthetic examples only — no real environment or verification results.' : checked + ' UTC · Saved evidence; no live polling'}</span></div>

      {#if view === 'Migrations'}
        <section class="summary" aria-label="Migration summary"><div><span>VMs in validation</span><strong>01</strong><small>{snapshot.migration.guest_os} · single-disk guest</small></div><div><span>Verified captures</span><strong>{String(captures.length).padStart(2, "0")}<span class="success-inline">✓</span></strong><small>Full-disk digests match</small></div><div><span>Latest delta</span><strong>{((captures.at(-1)?.bytes_written ?? 0) / 1000000).toFixed(2)} <em>MB</em></strong><small>{captures.at(-1)?.ranges} changed ranges</small></div><div><span>Production cutovers</span><strong>00</strong><small>Source remains running</small></div></section>
        <div class="section-heading"><h2>Migration queue <span>1</span></h2><span class="subtle">Configured environment</span></div>
        <div class="toolbar"><label class="search"><span aria-hidden="true">⌕</span><input aria-label="Search migrations" placeholder="Search migrations…" bind:value={query} /></label><select aria-label="Filter migrations" bind:value={filter}><option>All migrations</option><option>Verified copy</option><option>Needs attention</option></select></div>
        <section class="queue" aria-label="Migration queue">
          <div class="queue-labels"><span>Virtual machine</span><span>Destination</span><span>Stage</span><span>Verification</span></div>
          {#if matches}<button class="queue-row" class:selected={showDetails} onclick={() => showDetails = !showDetails} aria-expanded={showDetails} aria-controls="migration-details"><span class="vm-cell"><span class="vm-icon">▱</span><span><strong>{snapshot.migration.name}</strong><small>{snapshot.migration.guest_os} · {snapshot.migration.vcpus} vCPU · {snapshot.migration.memory_gib} GiB · {snapshot.migration.disk_gib} GiB disk</small></span></span><span class="destination"><strong>{snapshot.migration.destination_node}</strong><small>VM {snapshot.migration.destination_vmid} · {snapshot.migration.destination_storage}</small></span><span class="stage">Isolated test</span><span class="verified"><span>✓</span> Verified <span class="row-arrow">{showDetails ? '⌄' : '›'}</span></span></button>{:else}<div class="empty"><strong>No migrations match</strong><p>Try another search or filter.</p><button class="secondary" onclick={() => {query = ''; filter = 'All migrations';}}>Clear filters</button></div>{/if}
        </section>
        {#if showDetails && matches}
          <section class="detail" id="migration-details"><div class="detail-heading"><div><div class="eyebrow">MIGRATION DETAIL</div><h2>{snapshot.migration.name}</h2></div><span class="pill">{demoMode ? 'Example result' : 'Recorded result'}</span></div>
            <div class="tabs" role="tablist" aria-label="Migration details">{#each ['Overview', 'Captures', 'Readiness'] as name}<button role="tab" id={'tab-' + name} aria-controls="detail-panel" aria-selected={tab === name} class:active={tab === name} onclick={() => tab = name}>{name}{#if name === 'Readiness'}<span>4</span>{/if}</button>{/each}</div>
            <div id="detail-panel" role="tabpanel" aria-labelledby={'tab-' + tab}>
            {#if tab === 'Overview'}
              <div class="route"><div><div class="eyebrow">SOURCE</div><h3>{snapshot.migration.source_platform}</h3><p>{snapshot.migration.name}</p><small>{snapshot.migration.source_host} · {snapshot.migration.source_network}</small></div><span class="route-arrow">→<small>Native RCT</small></span><div><div class="eyebrow">DESTINATION</div><h3>Proxmox</h3><p>{snapshot.migration.destination_name}</p><small>{snapshot.migration.destination_node} · VM {snapshot.migration.destination_vmid} · isolated {snapshot.migration.destination_network}</small></div></div>
              <div class="checks"><div><span class="check-icon">✓</span><div><strong>Disk integrity verified</strong><p>All {captures.length} full {snapshot.migration.disk_gib} GiB digests match the frozen source.</p></div></div><div><span class="check-icon">✓</span><div><strong>Isolated boot verified</strong><p>Latest destination image passed the lab health check.</p></div></div><div><span class="check-icon">✓</span><div><strong>Replay and staging verified</strong><p>Exact replay passed; truncated staging was rejected before opening the target.</p></div></div></div>
              <div class="detail-footer"><span>Crash-consistent lab capture <span class="note-divider">·</span> Source kept running</span><button class="text-button" onclick={() => tab = 'Readiness'}>Review remaining gates <span>→</span></button></div>
            {:else if tab === 'Captures'}
              <div class="capture-layout"><div class="capture-list">{#each captures as capture, i}<button class:active={selectedCapture === i} onclick={() => selectedCapture = i}><span class="check-icon">✓</span><div><strong>Capture {i + 1}</strong><small>{capture.ranges} ranges · {(capture.bytes_written / 1000000).toFixed(2)} MB</small></div><span>›</span></button>{/each}</div><div class="receipt"><div class="eyebrow">VERIFIED RECEIPT · CAPTURE {selectedCapture + 1}</div><h3>Full-disk match</h3><dl><dt>Payload sequence</dt><dd>{captures[selectedCapture].payload_sequence}</dd><dt>Reference point</dt><dd class="mono">{captures[selectedCapture].reference_to}</dd><dt>Full {snapshot.migration.disk_gib} GiB SHA-256</dt><dd class="mono">{captures[selectedCapture].full_sha256}</dd></dl></div></div>
            {:else}<div class="readiness"><h3>Before production</h3><p>Lab verification does not authorize a cutover.</p>{#each gates as [title, description]}<div class="gate"><span class="gate-icon">—</span><div><strong>{title}</strong><p>{description}</p></div><span class="subtle">Pending</span></div>{/each}</div>{/if}
            </div>
          </section>
        {/if}
      {:else if view === 'Infrastructure'}
        <section class="inventory"><div class="section-heading"><h2>Lab systems</h2><span class="subtle">{snapshot.vms.length} observed VMs</span></div>{#each snapshot.vms as vm}<div class="inventory-row"><span class="vm-icon">▱</span><div><h3>{vm.name}</h3><p>VM {vm.vmid} · {vm.node} · {vm.maxcpu} vCPU · {vm.maxmem / 1073741824} GiB</p></div><span class="verified">● {vm.status} at observation</span></div>{/each}<p class="inventory-note">System names, roles and placement come from this environment’s receipt.</p></section>
      {:else}
        <section class="validation-page"><div class="validation-banner"><span class="check-icon">✓</span><div><h2>Disk transfer checks passed</h2><p>{captures.length} captures. {captures.length} full-disk matches. One isolated guest.</p></div></div><GuestSupport /><div class="readiness"><h3>Qualification still required</h3>{#each gates as [title, description]}<div class="gate"><span class="gate-icon">—</span><div><strong>{title}</strong><p>{description}</p></div><span class="subtle">Pending</span></div>{/each}</div></section>
      {/if}
      {:else}<section class="setup-empty"><div class="eyebrow">ENVIRONMENT SETUP</div><h2>Bring your own environment</h2><p>{loadError || "Loading environment receipt…"}</p><p>Configure source hosts, Proxmox storage and isolated networks in the appliance configuration. This read-only interface displays saved evidence; execution is not connected yet.</p><a class="secondary" href="?demo=1">Explore verified lab demo →</a></section><GuestSupport />{/if}
      {/if}
      <footer class="page-footer"><span>HV2PVE <span class="note-divider">/</span> Migration workspace</span><span>{workspace ? (workspace.console ? "Authenticated jobs · Explicit migration checkpoints" : "Controller records · Execution unavailable") : "Read-only · No production cutover"}</span></footer>
    </main>
  </div>
</div>

{/if}
