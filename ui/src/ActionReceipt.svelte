<script lang="ts">
  import type { ConsoleJob, Submission } from './workspace-types';
  import { actionLabel } from './action-labels';
  let {submission, jobs, retry, disabled=false}: {
    submission?: Submission; jobs: ConsoleJob[]; retry: () => void; disabled?: boolean;
  } = $props();
  // Polling owns current job status; the POST receipt fills the gap before the
  // first poll. Reloads show the latest retained server job instead.
  let job=$derived(submission?.job ? jobs.find(j=>j.id===submission.job!.id)||submission.job : !submission ? jobs[0] : undefined);
  let label=$derived(actionLabel(job?.action||submission?.action||''));
  let state=$derived(submission && submission.state!=='accepted' ? submission.state : job?.status);
  let failed=$derived(['rejected','uncertain','FAILED','INTERRUPTED'].includes(state||''));
</script>

{#if state}
  <div class="action-receipt" class:receipt-error={failed} role={failed?'alert':'status'} aria-live={failed?'assertive':'polite'} aria-atomic="true">
    <strong>{label} · {state==='sending'?'Sending request…':state==='rejected'?'Not accepted':state==='uncertain'?'Not confirmed':state==='QUEUED'?'Queued':state==='RUNNING'?'Running':state==='SUCCEEDED'?'Completed':state==='WAITING'?'Waiting for verification':state==='INTERRUPTED'?'Interrupted':'Failed'}</strong>
    {#if state==='sending'}<p>Your click registered. Waiting for the server to acknowledge it.</p>
    {:else if state==='rejected'}<p>{submission?.message}</p>
    {:else if state==='uncertain'}<p>The response was lost or timed out. The operation may have been accepted. Check this same request before taking another action.</p><button class="secondary" {disabled} onclick={retry}>Check submission</button>
    {:else if job}<p>{submission?.message||job.error|| (job.status==='SUCCEEDED'?'The server finished this operation.':job.stage)}</p><small>Job {job.id} · recorded {new Date(job.created_at).toLocaleString()}</small>{/if}
  </div>
{/if}
