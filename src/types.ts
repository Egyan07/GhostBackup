/* ─── API Response Types ──────────────────────────────────────────────────── */

export interface RunSummary {
  id: number;
  status: string;
  started_at: string;
  files_transferred: number;
  files_failed?: number;
  full_backup?: number | boolean;
  duration_seconds?: number;
  duration_human?: string;
  bytes_human?: string;
  total_size_gb?: number;
  folder_summary?: Record<string, FolderStatus>;
  library_summary?: Record<string, FolderStatus>;
  snapshot_summary?: Record<string, FolderStatus>;
}

export interface FolderStatus {
  status?: string;
  files_transferred: number;
  files_failed?: number;
  size_gb?: number;
  pct?: number;
}

export interface DashboardData {
  runs: RunSummary[];
  last_run: RunSummary | null;
  active_run: ActiveRun | null;
  ssd_storage: SsdStorage;
  schedule: ScheduleInfo;
  next_run: string | null;
  protection?: DashboardProtection;
}

export interface VssStatus {
  enabled: boolean;
  supported: boolean;
  installed: boolean;
  available: boolean;
  reason: string;
  running?: boolean;
  service_version?: string;
}

export interface CloudConfig {
  enabled?: boolean;
  endpoint?: string;
  region?: string;
  bucket?: string;
  prefix?: string;
  access_key_id?: string;
  path_style?: boolean;
  allow_http?: boolean;
  sync_after_backup?: boolean;
  lock_days?: number;
}

export interface CloudSyncResult {
  uploaded_chunks: number;
  uploaded_files: number;
  uploaded_manifest: boolean;
  deleted: number;
  locked_kept?: number;
  bytes_uploaded: number;
  chunks?: number;
  files?: number;
  synced_at: string;
}

export interface CloudStatus {
  enabled: boolean;
  configured: boolean;
  available: boolean;
  ready: boolean;
  reason: string;
  encryption_required: boolean;
  encryption_ok: boolean;
  engine_available: boolean;
  endpoint: string;
  region: string;
  bucket: string;
  prefix: string;
  access_key_id: string;
  has_secret: boolean;
  path_style: boolean;
  allow_http: boolean;
  sync_after_backup: boolean;
  lock_days?: number;
  syncing: boolean;
  started_at?: string | null;
  last_sync?: string | null;
  last_result?: CloudSyncResult | null;
  last_error?: string | null;
}

export interface SecurityConfig {
  ransomware_guard?: boolean;
  mass_change_guard?: boolean;
  ransom_extensions?: boolean;
  canary_files?: boolean;
  mass_change_percent?: number;
  mass_change_min_files?: number;
}

export interface OfflineConfig {
  enabled?: boolean;
  path?: string;
  auto_eject?: boolean;
}

export interface SecurityGuardStatus {
  enabled: boolean;
  mass_change_guard: boolean;
  ransom_extensions: boolean;
  canary_files: boolean;
  mass_change_percent: number;
  mass_change_min_files: number;
}

export interface SecurityPause {
  paused?: boolean;
  reason?: string;
  reasons?: string[];
  source_label?: string;
  run_id?: number | null;
  detected_at?: string;
}

export interface OfflineCopyResult {
  copied: number;
  deleted: number;
  skipped: number;
  bytes_copied: number;
  bytes_human?: string;
  files?: number;
  target?: string;
  manifest_saved?: boolean;
  ejected?: boolean;
  eject_error?: string | null;
  copied_at?: string;
}

export interface OfflineStatus {
  enabled: boolean;
  path: string;
  auto_eject: boolean;
  connected: boolean;
  engine_available: boolean;
  reason: string;
  marker?: string;
  copying: boolean;
  started_at?: string | null;
  last_copy?: string | null;
  last_result?: OfflineCopyResult | null;
  last_error?: string | null;
}

export interface SecurityStatus {
  paused: boolean;
  pause: SecurityPause | null;
  engine_available: boolean;
  canary_filename?: string;
  baseline?: {
    sources: { source_label: string; files: number; updated_at: string }[];
    total_files: number;
    updated_at: string | null;
  };
  guard: SecurityGuardStatus;
  offline: OfflineStatus;
}

export interface DashboardProtection {
  encryption_enabled: boolean;
  secondary_ssd: boolean;
  vss?: VssStatus;
  cloud?: CloudStatus;
  ransomware?: SecurityStatus;
  last_verify: {
    ran_at: string;
    verified: number;
    failed: number;
    missing: number;
  } | null;
  last_drill: string | null;
  retention?: RetentionConfig;
}

export interface ActiveRun {
  status: string;
  overall_pct: number;
  phase?: string;
  current_file?: string;
  files_transferred: number;
  files_failed?: number;
  bytes_done?: number;
  bytes_total?: number;
  files_total?: number;
}

export interface RestoreProgress {
  active: boolean;
  status: string;
  phase?: string;
  current_file?: string;
  files_total?: number;
  bytes_total?: number;
  bytes_done?: number;
  overall_pct?: number;
  restored?: number;
  failed?: number;
  skipped?: number;
  error?: string;
}

export interface SsdStorage {
  status: string;
  used_gb: number;
  total_gb: number;
  available_gb?: number;
  path?: string;
  error?: string;
  fs_type?: string;
}

export interface ScheduleInfo {
  label?: string;
  time?: string;
  timezone?: string;
}

export interface HealthData {
  status?: string;
  scheduler_running?: boolean;
  next_run?: string;
  key_storage?: string;
}

export interface RunStatus {
  status: string;
  overall_pct: number;
  phase?: string;
  current_file?: string;
  files_transferred: number;
  files_failed: number;
  bytes_transferred?: number;
  bytes_done?: number;
  files_total?: number;
  bytes_total?: number;
  started_at?: string;
  feed: FeedItem[];
  libraries: Record<
    string,
    {
      pct: number;
      phase?: string;
      files_total?: number;
      bytes_total?: number;
      bytes_done?: number;
    }
  >;
}

export interface FeedItem {
  time: string;
  file: string;
  size_mb: number;
  library: string;
}

export interface LogEntry {
  logged_at: string;
  level: string;
  message: string;
}

export interface BackupConfig {
  ssd_path?: string;
  secondary_ssd_path?: string;
  smb_primary_username?: string;
  smb_secondary_username?: string;
  has_smb_primary_password?: boolean;
  has_smb_secondary_password?: boolean;
  encryption_active?: boolean;
  hkdf_salt_active?: boolean;
  schedule?: { time?: string; timezone?: string };
  performance?: { concurrency?: number; max_file_size_gb?: number };
  backup?: {
    verify_checksums?: boolean;
    vss_enabled?: boolean;
    dedup_enabled?: boolean;
    compression_level?: number;
    exclude_patterns?: string[];
  };
  sources?: SourceFolder[];
  sites?: SourceFolder[];
  smtp?: SmtpConfig;
  retention?: RetentionConfig;
  cloud?: CloudConfig;
  security?: SecurityConfig;
  offline?: OfflineConfig;
}

export interface SourceFolder {
  label?: string;
  name?: string;
  path: string;
  enabled?: boolean;
}

export interface SmtpConfig {
  host?: string;
  port?: number;
  user?: string;
  recipients?: string[];
}

export interface RetentionConfig {
  daily_days?: number;
  all_versions_days?: number;
  weekly_days?: number;
  compliance_years?: number;
  guard_days?: number;
  auto_prune?: boolean;
}

export interface RunFile {
  name: string;
  original_path: string;
  size?: number;
  source_label?: string;
  backup_path?: string;
}

export interface FileVersion {
  file_id: number;
  run_id: number;
  source_label: string;
  name: string;
  original_path: string;
  size: number;
  xxhash?: string;
  last_modified?: number;
  transferred_at?: string;
  storage_format?: string;
  backed_up_at: string;
  run_status?: string;
}

export interface VersionedFile extends FileVersion {
  version_count: number;
}

export interface DiskPartition {
  number: number;
  offset: number;
  size: number;
  drive: string;
  type: string;
}

export interface DiskInfo {
  disk: number;
  model: string;
  serial: string;
  size: number;
  sector_size: number;
  is_system: boolean;
  partition_style: string;
  partitions: DiskPartition[];
}

export interface ImageRecord {
  id: number;
  created_at: string;
  finished_at?: string | null;
  status: string;
  source_disk?: number | null;
  disk_model?: string;
  disk_serial?: string;
  disk_size: number;
  sector_size: number;
  partition_style?: string;
  partitions?: DiskPartition[];
  recipe_path?: string;
  chunks_count: number;
  data_bytes: number;
  stored_bytes: number;
  duration_seconds?: number | null;
  error?: string;
  verified_at?: string | null;
  size_human?: string;
  data_human?: string;
}

export interface ImageJobState {
  running: boolean;
  image_id: number | null;
  phase: string | null;
  bytes_done: number;
  bytes_total: number;
  started_at?: string | null;
  last_result?: ImageRecord | null;
  last_error?: string | null;
}

export interface ImagesStatus {
  images: ImageRecord[];
  disks: DiskInfo[];
  disk_error?: string;
  helper_available: boolean;
  engine_available: boolean;
  paused: boolean;
  state: ImageJobState;
}

export interface ImageVerifyResult {
  image_id: number;
  verified: boolean;
  chunks: number;
  data_bytes: number;
  data_human: string;
}

export interface ImageRestoreResult {
  image_id: number;
  restored_bytes: number;
  restored_human: string;
  target_size: number;
  path?: string;
  image?: ImageRecord;
}

export interface AdkStatus {
  available: boolean;
  platform_supported: boolean;
  root: string;
  copype: string;
  make_winpe_media: string;
  dism: string;
  tool_available: boolean;
  tool_path: string;
  tool_error: string;
  install_url: string;
  message: string;
  default_iso_path: string;
  min_usb_bytes: number;
}

export interface RecoveryDrive {
  disk: number;
  drive_letter: string;
  model: string;
  size: number;
  partition_size: number;
  label: string;
  bus_type: string;
  is_system: boolean;
  is_boot: boolean;
}

export interface RecoveryMediaResult {
  mode: string;
  drive_letter: string;
  iso_path: string;
  work_dir: string;
  log_path: string;
  log_tail: string[];
}

export interface RecoveryMediaState {
  running: boolean;
  mode: string | null;
  drive_letter: string | null;
  iso_path: string | null;
  phase: string | null;
  started_at: string | null;
  finished_at: string | null;
  last_result: RecoveryMediaResult | null;
  last_error: string | null;
  log_path: string | null;
}

export interface RecoveryMediaStatus {
  adk: AdkStatus;
  tool_available: boolean;
  tool_error: string;
  drives: RecoveryDrive[];
  drive_error: string;
  state: RecoveryMediaState;
  log_tail: string[];
}

export interface RestoreResult {
  dry_run: boolean;
  files_to_restore?: number;
  files_count?: number;
  files_skipped?: number;
  existing_files?: number;
  files?: { name: string; size: number; exists?: boolean }[];
  destination: string;
}

export interface AlertData {
  alerts: Alert[];
  unread_count: number;
}

export interface Alert {
  id: number;
  level: string;
  title: string;
  body: string;
  ts?: string;
  run_id?: number;
  dismissed?: boolean;
}

export interface WatcherStatus {
  running: boolean;
  debounce_seconds?: number;
  cooldown_seconds?: number;
  sources?: WatcherSource[];
}

export interface WatcherSource {
  label: string;
  path: string;
  pending_changes?: number;
  last_triggered?: string;
}

export interface DrillError {
  file?: string;
  error?: string;
}

export interface DrillSampleFile {
  library?: string;
  name?: string;
  size?: number;
}

export interface DrillRecord {
  id: number;
  due_date: string;
  completed_at: string | null;
  restore_run_id: number | null;
  notes: string | null;
  kind: string;
  status: string;
  files_checked: number;
  files_failed: number;
  files_skipped: number;
  duration_seconds: number;
  details?: {
    run_id?: number | null;
    files_restored?: number;
    errors?: DrillError[];
    sample?: DrillSampleFile[];
    temp_dir_removed?: boolean;
  };
}

export interface DrillResult {
  id?: number | null;
  kind: string;
  status: string;
  checked_at: string;
  run_id?: number | null;
  files_checked: number;
  files_restored?: number;
  files_failed: number;
  files_skipped: number;
  duration_seconds?: number;
  errors?: DrillError[];
  notes?: string;
}

export interface DrillRunState {
  running: boolean;
  kind?: string | null;
  phase?: string;
  started_at?: string | null;
  last_error?: string | null;
  last_result?: DrillResult | null;
}

export interface DrillStatus {
  enabled?: boolean;
  interval_days?: number;
  files_count?: number;
  email_report?: boolean;
  running?: boolean;
  state?: DrillRunState;
  last_completed: string | null;
  last_result?: DrillRecord | null;
  days_since_last: number | null;
  next_due: string | null;
  overdue: boolean;
  history?: DrillRecord[];
}

export interface VerifyResult {
  verified: number;
  failed: number;
  missing: number;
}

/* ─── Nav Types ───────────────────────────────────────────────────────────── */

export interface NavItem {
  id: string;
  label: string;
  icon: string;
  sec: string;
}
