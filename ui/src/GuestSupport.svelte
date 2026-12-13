<script lang="ts">
  import profiles from './guest-profiles.json';
</script>

<section class="guest-support" aria-label="Guest compatibility">
  <div class="section-heading"><h2>Guest compatibility</h2><span class="subtle">4 support targets</span></div>
  <p class="guest-intro">Preparation profiles are implemented. Each guest still needs an isolated migration rehearsal.</p>
  {#each profiles as profile}
    <details class="guest-profile">
      <summary><span><strong>{profile.name}</strong><small>{profile.family === 'windows' ? 'Windows' : 'Enterprise Linux'}{profile.requires_tpm2 ? ' · TPM 2.0' : ''}</small></span><span class="guest-pending">Pending rehearsal</span></summary>
      <div class="guest-requirements"><p>Initial disk: {profile.disk_bus.toUpperCase()} <span class="note-divider">·</span> Network: {profile.nic_model}</p>{#each profile.notes as note}<p>{note}</p>{/each}<small>Production cutover remains blocked for this profile.</small></div>
    </details>
  {/each}
</section>
