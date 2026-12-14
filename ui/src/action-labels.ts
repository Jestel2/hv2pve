// Operator-facing names stay stable across submission, progress and history.
const labels: Record<string, string> = {
  'start-run': 'Guided migration', 'continue-run': 'Continue guided migration',
  'test-start': 'Start isolated test', 'test-stop': 'Stop isolated test',
  'mark-tested': 'Record isolated validation', preflight: 'Live preflight',
  baseline: 'Capture baseline', seed: 'Create isolated destination',
  sync: 'Synchronize changes', 'final-sync': 'Final synchronization',
  'inspect-recovery': 'Inspect interrupted job', 'inspect-workflow': 'Inspect current VM state',
  'inspect-guest': 'Inspect Windows', 'authorize-cutover': 'Authorize staged cutover',
  'stop-source': 'Shut down source', 'activate-destination': 'Activate destination',
  'record-cutover': 'Record successful cutover', 'begin-rollback': 'Stop and preserve destination',
  'restart-source': 'Restart original source', 'record-rollback': 'Record successful rollback',
  'close-migration': 'Close migration record', 'resolve-baseline-failure': 'Acknowledge failed capture',
};
export function actionLabel(action: string) { return labels[action] || action.replaceAll('-', ' '); }
