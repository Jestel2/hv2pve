export type Environment = Record<'name' | 'description' | 'hyperv_host' | 'proxmox_host' | 'proxmox_node' | 'storage' | 'test_vnet' | 'production_vnet', string>;
export interface Source { id: string; name: string; host: string; generation: number; status: string; processor_count: number; memory_startup_bytes: number; disks: { Path: string; VirtualSizeBytes: number }[] }
export interface StagingCapacity { total_bytes:number; free_bytes:number; used_bytes:number; recommended_bytes:number; required_bytes?:number|null; passed?:boolean; detail?:string }
export interface Migration { storage?:StagingCapacity; workflow?: Workflow; id: string; phase: string; source_id: string; name: string; host: string; guest_profile: string | null; generation: number; processor_count: number; memory_startup_bytes: number; disk_count: number; destination_name: string | null; destination_vmid: number | null; destination_node: string | null; updated_at: string; validation: Record<string, boolean>; history: { at: string; event: string }[] }
export interface WorkspaceData { appliance_storage?:StagingCapacity; environment: Environment; inventory: { observed_at: string | null; sources: Source[]; destinations: { vmid: number; name: string; node: string; status: string }[]; storages: string[]; networks?: string[]; error?: string }; migrations: Migration[]; execution_enabled: boolean; read_at: string; console?: boolean; connections?: {settings: ConnectionSettings; public_key: string | null; trusted: Record<string, {host:string; fingerprint:string}>}; jobs?: ConsoleJob[] }
export interface Preflight { phase: string; inventory_observed_at: string; checks: { name: string; passed: boolean; detail: string }[]; guest_preparation: { blockers: string[]; profile: { name: string } } | null; note: string }

export interface ConnectionSettings { source_mode: string; hyperv_user: string; proxmox_user: string; hyperv_port: number; proxmox_port: number; parent_vmid: number; source_tools: string; source_exports: string; native_helper: string; artifact_url: string; artifact_manifest: string; staging_root: string }
export interface ConsoleJob { cancel_requested?:boolean; guided?: GuidedPlan; id: string; migration_id: string | null; action: string; status: string; stage: string; created_at: string; finished_at?: string; started_at?: string; error?: string; result?: any; recovery_required?: boolean; resumable?: boolean; recovery_inspected_at?: string; source_terminal_failure?: boolean; recovery_resolution?: {kind: string; message: string}; recovery_resolved?: {kind: string}; checkpoints?: {label: string; status: string}[] }

// Browser acknowledgment is separate from the server-owned job result. A lost
// response remains uncertain; retrying uses the same request ID and payload.
export interface Submission {
  action: string; state: 'sending' | 'accepted' | 'rejected' | 'uncertain';
  message?: string; job?: ConsoleJob;
}

export interface GuidedPlan {
  version: number; cutover_policy: 'automatic'|'pause'; scope: string;
  cursor: number; steps: {action?:string; gate?:string; status?:string; job_id?:string}[];
  approvals: Record<string,{at:string;checks:string[]}>;
}

export interface GuestInspection {
  passed: boolean; observed_at: string; sequence: number; setup: number; oobe: number; audit: number;
  machine_guid: string; identity_error?: string; desktop_session_present: boolean;
  device_errors: {Name: string; DeviceID: string; ConfigManagerErrorCode: number}[];
  drivers: {catalog: string; sha256: string; valid: boolean; publisher: string}[];
}
export interface Workflow {
  title: string; steps: {id: string; label: string; status: string}[]; scope: string | null;
  source_state: string; destination_powered_on: boolean; test_network: string; cutover_network: string;
  source_stopped_at: string | null; final_sync_at: string | null; destination_started_at: string | null;
  checkpoints: Record<string, {at: string; [key: string]: unknown}>; sequence: number; pending_sync: boolean;
  guest_inspection?: GuestInspection; driver_iso?: string; production_qualified: boolean;
  retained_snapshot?: string; completion?: {outcome: string; scope: string; completed_at: string};
  legacy_rehearsal_available?: boolean;
}
