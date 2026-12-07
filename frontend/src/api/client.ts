/**
 * One invalid request field, per `docs/validation-contract.md`. `field` is the request
 * body key (dotted for nesting, e.g. `variants.0.name`) and matches a form control's name.
 */
export interface FieldError {
  field: string;
  reason: string;
  message: string;
  rule?: string | null;
  suggestion?: string | null;
}
export interface ApiError { error: { code: string; message: string; recovery?: string; fields?: FieldError[] } }
export type AppRole = "owner" | "viewer"
export interface Session { username: string; role?: AppRole; csrf_token?: string }
export interface Account { id: string; username: string; role: AppRole; disabled: boolean }
export interface SavedSetupVariant {
  id: string;
  profile_id: string;
  name: string;
  distribution: string;
  minecraft_version: string | null;
  loader_version: string | null;
  paper_build?: number | null;
  source_profile_id: string | null;
  protection_backup_id: string | null;
  protection_status: "verified" | "missing";
  copied_paths: string[];
  created_at: string;
  active: boolean;
}
export interface SavedSetup { id: string; name: string; created_at: string; updated_at: string; variants: SavedSetupVariant[] }
export interface SavedSetupVariantReview {
  review_id: string;
  setup_id: string;
  source_profile_id: string;
  name: string;
  directory_name: string;
  target_distribution: string;
  loader_version: string | null;
  world_copy_operations: Array<{ source_path: string; destination_relative_path: string; detail: string }>;
  world_size_bytes: number | null;
  disk_free_bytes: number;
  protection: { verified: boolean; backup_id: string | null; age_hours: number | null; detail: string };
  java_ready: boolean;
  stopped: boolean;
  blockers: string[];
  modded_world_warning: boolean;
  ready: boolean;
}
export interface SavedSetupSwitchReview {
  review_id: string;
  setup_id: string;
  target_profile_id: string;
  target_name: string;
  target_distribution: string;
  target_port: string;
  current_profile_id: string | null;
  current_profile_name: string | null;
  current_backup_id: string | null;
  current_backup_verified: boolean;
  downtime_expected: boolean;
  eula_ready: boolean;
  java_ready: boolean;
  launch_ready: boolean;
  blockers: string[];
  ready: boolean;
}
export interface NotificationIntegration { id: string; kind: "discord_webhook"; enabled: boolean; webhook_configured: boolean; webhook_display: string; created_at: string; updated_at: string }
export interface NotificationDelivery { id: string; alert_id: string; status: "pending" | "delivered" | "failed"; attempts: number; response_status: number | null; detail: string; created_at: string; delivered_at: string | null }
export interface DiscordBotStatus {
  application_id: string | null;
  public_key_configured: boolean;
  bot_ready: boolean;
  relay_configured: boolean;
  relay_url: string | null;
  relay_error?: string | null;
  relay_online: boolean;
  discord_online: boolean;
  installation_id: string | null;
  connector_configured: boolean;
  connector_environment_managed?: boolean;
  legacy_token_present: boolean;
  install_url: string | null;
  application_error: string | null;
  public_key_error: string | null;
  mode: "central_relay" | "not_configured";
  pairings: DiscordPairing[];
  connections: DiscordConnection[];
}
export interface DiscordPairing {
  id: string;
  profile_id: string;
  profile_name: string;
  status: "pending" | "claimed" | "confirmed" | "expired" | "replaced";
  expires_at: string;
  claimed: boolean;
  claimed_application_id: string | null;
  claimed_guild_id: string | null;
  claimed_channel_id: string | null;
  claimed_user_id: string | null;
  claimed_role_ids: string[];
  claimed_at: string | null;
  confirmed_at: string | null;
}
export interface DiscordConnection {
  id: string;
  profile_id: string;
  profile_name: string;
  application_id: string;
  guild_id: string;
  channel_id: string;
  owner_user_id: string;
  authorized_user_ids: string[];
  authorized_role_ids: string[];
  enabled: boolean;
  share_address: boolean;
  publish_address: boolean;
  status_message_configured: boolean;
  last_heartbeat_at: string | null;
  relay_connection_id?: string | null;
  relay_connected?: boolean;
  last_relay_heartbeat_at?: string | null;
  last_delivery_result?: "retrying" | "delivered" | "failed" | null;
  last_delivery_at?: string | null;
  last_delivery_detail?: string | null;
  created_at: string | null;
  updated_at: string | null;
}
export interface Profile { id: string; name: string; server_directory: string; distribution: string; minecraft_version: string | null; loader_version: string | null; paper_build?: number | null; is_fixture: boolean }
export interface JavaRuntimeOption {
  path: string;
  version: string;
  major: number;
}
export interface ProfileRuntimeSettings {
  profile_id: string;
  jvm_min_memory_mb: number | null;
  jvm_max_memory_mb: number | null;
  jvm_gc_preset: "default" | "aikar_g1gc";
  java_executable: string | null;
  auto_restart_on_crash: boolean;
  auto_restart_max_retries: number;
  required_java_major: number | null;
  recommended_java_executable: string | null;
  available_java_runtimes: JavaRuntimeOption[];
  host_total_memory_mb: number;
  safe_max_memory_mb: number;
  restart_required: boolean;
  restart_detail: string;
}
export interface ProfileRuntimeUpdate {
  jvm_min_memory_mb: number | null;
  jvm_max_memory_mb: number | null;
  jvm_gc_preset: "default" | "aikar_g1gc";
  java_executable: string | null;
  auto_restart_on_crash: boolean;
  auto_restart_max_retries: number;
}
export interface ProfileRemovalReview {
  id: string;
  name: string;
  server_directory: string;
  worlds: Array<{ name: string; path: string; size_bytes: number | null }>;
  local_backup_directory: string;
  local_backups_present: boolean;
  external_backup_directories: string[];
  can_remove_record: boolean;
  can_delete_files: boolean;
  blockers: string[];
  delete_files_blockers: string[];
}
export interface ProfileDeleteResult {
  id: string;
  name: string;
  files_deleted: boolean;
  server_directory: string;
  local_backup_directory: string;
  external_backup_directories: string[];
  detail: string;
}
export interface ProcessState { state: "STOPPED" | "STARTING" | "RUNNING" | "STOPPING" | "CRASHED" | "DEGRADED" | "UNKNOWN"; pid: number | null; exit_code: number | null; reason: string; started_at?: string | null; profile_id?: string | null }
export interface LogEvent { sequence: number; timestamp: string; line: string; profile_id: string | null }
export interface ImportScan { canonical_path: string; distribution: string; minecraft_version: string | null; detected_files: string[]; is_fixture: boolean; plan: string[] }
export interface ImportUploadStartResult { upload_id: string }
export interface ImportUploadResult extends ImportScan { id: string; name: string }
export type SettingCategory = "Gameplay" | "Players" | "World" | "Network" | "Performance"
export type SettingValue = string | number | boolean
export interface SettingEntry { key: string; label: string; category: SettingCategory; description: string; type: "string" | "integer" | "boolean"; value: SettingValue | null; minimum: number | null; maximum: number | null; options: string[]; restart_required: boolean }
export interface SettingsView { present: boolean; revision: string | null; settings: SettingEntry[]; other_keys: string[] }
export interface SettingChange { key: string; value: SettingValue }
export interface SettingDiff { key: string; label: string; category: SettingCategory; before: SettingValue | null; after: SettingValue; restart_required: boolean }
export interface SettingsPreview { revision: string; changes: SettingDiff[]; restart_required: boolean }
export interface SettingsApplyResult extends SettingsPreview { snapshot_name: string; previous_revision: string; view: SettingsView }
export interface RawSettingsView { present: boolean; editable: boolean; problem: string | null; revision: string | null; content: string | null; secret_keys: string[] }
export interface RawSettingsPreview { revision: string; valid: boolean; problems: string[]; no_changes: boolean; changed_known: SettingDiff[]; removed_known: string[]; other_lines_changed: boolean; restart_required: boolean }
export interface RawSettingsApplyResult { snapshot_name: string; previous_revision: string; revision: string; changed_known: SettingDiff[]; removed_known: string[]; other_lines_changed: boolean; restart_required: boolean; view: SettingsView }
export interface PlayerEntry { name: string; uuid: string | null; level: number | null; reason: string | null }
export interface PlayerFile { present: boolean; readable: boolean; players: PlayerEntry[] }
export interface PlayersView { allowlist: PlayerFile; operators: PlayerFile; bans: PlayerFile }
export type PlayerAction = "whitelist_add" | "whitelist_remove" | "op" | "deop" | "ban" | "pardon" | "kick"
export interface RosterEntry { name: string; uuid: string | null; online: boolean | null; allowlisted: boolean; operator: boolean; banned: boolean; ban_reason: string | null; tracked_online: boolean; last_seen: string | null; session_seconds: number | null }
export interface RosterView { entries: RosterEntry[]; status_available: boolean; online_count: number | null; max_players: number | null }
export interface CommandOption { value: string; label: string; icon?: string }
export interface CommandArgument {
  key: string;
  label: string;
  kind: "text" | "player" | "integer" | "choice" | "resource" | "boolean";
  required: boolean;
  placeholder?: string;
  source?: "players";
  allow_selectors?: boolean;
  options?: Array<string | CommandOption>;
  suggestions?: number[];
  minimum?: number;
  maximum?: number;
  max_length?: number;
}
export interface GuidedCommand { id: string; label: string; root: string; category: string; description: string; safety: "normal" | "caution" | "danger"; arguments: CommandArgument[]; provider_id?: string }
export interface CommandCatalog { schema_version: number; revision: string; source: "curated" | "runtime"; complete: boolean; commands: GuidedCommand[] }
export interface SystemMetrics { cpu_percent: number; memory: { total_bytes: number; used_bytes: number; percent: number }; disk: { total_bytes: number; used_bytes: number; percent: number }; process: { uptime_seconds: number | null; memory_bytes: number | null }; storage: { data_dir: string; server_root: string } }
export interface DiagnosticLogEntry { at: string; level: string; logger: string; message: string; occurrences?: number; first_at?: string; last_at?: string }
export interface DiagnosticsReport {
  report_version: number;
  generated_at: string;
  application: { version: string; python: string; platform: string };
  settings: { bind_host: string; port: number; data_dir: string; server_root: string; secure_cookies: boolean; session_hours: number; allowed_origins: string[]; static_dir_present: boolean };
  host: { cpu_percent: number; memory: { total_bytes: number; used_bytes: number; percent: number }; disk: { total_bytes: number; used_bytes: number; percent: number }; uptime_seconds: number | null };
  network: {
    public_ip: { available: boolean; address_family: number | null; outcome: string; checked_at: string | null; address_redacted: boolean };
    profiles: Array<{ profile_id: string; profile_name: string; directory_safety: { state: string; detail: string }; server_properties_present: boolean; configured_bind: string | null; server_port: number; enable_status: boolean; local_only: boolean; local_address: string | null; candidate_hosts: string[]; public_state: string; last_local_status_probe: Record<string, unknown> | null }>;
  };
  java_runtimes: JavaRuntime[];
  server: ProcessState;
  profiles: Array<{ id: string; name: string; distribution: string; minecraft_version: string | null; loader_version: string | null; is_fixture: boolean; directory: string }>;
  schedules: Array<{ profile_id: string; enabled: boolean; start_time: string | null; stop_time: string | null; backup_before_stop: boolean; power_off_after_stop: boolean; wake_time: string | null; weekdays: string; only_when_empty: boolean }>;
  recent_automation_runs: Array<{ profile_id: string; trigger: string; action: string; status: string; detail: string; steps: string; duration_ms: number; started_at: string }>;
  recent_backups: Array<{ profile_id: string; status: string; trigger: string; size_bytes: number | null; duration_ms: number | null; result: string; created_at: string }>;
  audit_tail: Array<{ category: string; result: string; detail: string; created_at: string }>;
  recent_errors: DiagnosticLogEntry[];
  recent_log: DiagnosticLogEntry[];
}
export type MaintenanceChangeId = "extension_update" | "extension_install" | "settings_change" | "world_files" | "server_upgrade";
export interface MaintenanceChange {
  id: MaintenanceChangeId;
  title: string;
  summary: string;
  workspace: string;
  requires_stopped_server: boolean;
  version_changing: boolean;
  destructive: boolean;
  restart_expectation: "required" | "recommended" | "not_needed" | "unknown";
  checks: string[];
}
export interface MaintenanceCatalog { version: string; changes: MaintenanceChange[] }
export interface MaintenanceFinding {
  id: string;
  label: string;
  status: "ready" | "attention" | "blocked" | "unknown" | "info";
  detail: string;
  recommendation: string | null;
}
export interface MaintenanceStep {
  id: string;
  label: string;
  detail: string;
  requirement: "required" | "recommended" | "not_needed";
  performed_by: "owner";
  route: string | null;
}
export interface MaintenanceProtection {
  verified: boolean;
  detail: string;
  backup_id: string | null;
  created_at: string | null;
  age_hours: number | null;
}
export interface UpgradeCandidate {
  minecraft_version: string;
  paper_build?: number | null;
  loader_version?: string | null;
  step: "patch" | "minor" | "major" | "unknown";
  required_java_major: number | null;
  java_available: boolean | null;
  installable: boolean;
  detail: string;
}
export interface UpgradeReview {
  distribution: string;
  distribution_label: string;
  current_version: string | null;
  source: "available" | "unavailable" | "not_supported";
  source_detail: string;
  /** null whenever Blockstead could not establish the ordering itself. */
  up_to_date: boolean | null;
  latest_version: string | null;
  current_paper_build?: number | null;
  paper_build_detail?: string | null;
  /** Recorded profile value; the active Fabric jar is not verified from this field. */
  current_loader_version?: string | null;
  loader_version_detail?: string | null;
  candidates: UpgradeCandidate[];
  installable_here: boolean;
  install_detail: string;
  warnings: string[];
}
export interface MaintenanceBooking {
  id: string;
  profile_id: string;
  run_at: string;
  plan_id: string;
  change_id: MaintenanceChangeId;
  only_when_empty: boolean;
  backup_before_stop: boolean;
  detail: string;
}
export interface MaintenancePlan {
  catalog_version: string;
  plan_id: string;
  profile_id: string;
  change: MaintenanceChange;
  readiness: "ready" | "ready_with_warnings" | "blocked" | "not_applicable";
  headline: string;
  detail: string;
  findings: MaintenanceFinding[];
  steps: MaintenanceStep[];
  protection: MaintenanceProtection;
  restart: "required" | "recommended" | "not_needed" | "unknown";
  restart_detail: string;
  blockers: string[];
  /** The exact published Minecraft release this upgrade review considered. */
  upgrade_target?: string | null;
  /** The exact Paper build pinned by this upgrade review, when applicable. */
  upgrade_paper_build?: number | null;
  /** The exact Fabric loader version pinned by this upgrade review, when applicable. */
  upgrade_loader_version?: string | null;
  reviewed_at: string;
}
export interface LoaderMigrationExtension {
  file_name: string;
  name: string;
  version: string | null;
  identifier: string | null;
  source_kind: string;
  classification: "compatible_candidate" | "replacement_needed" | "client_only" | "unknown";
  detail: string;
}
export interface LoaderMigrationReview {
  review_id: string;
  profile_id: string;
  source_distribution: string;
  target_distribution: "paper" | "fabric" | "forge" | "quilt" | "neoforge";
  minecraft_version: string;
  loader_version: string | null;
  level_name: string;
  worlds: string[];
  source_directory: string;
  destination_root: string;
  world_copy_operations: Array<{ source_path: string; destination_relative_path: string; detail: string }>;
  world_size_bytes: number | null;
  disk_free_bytes: number;
  required_java_major: number | null;
  java_ready: boolean;
  stopped: boolean;
  protection: { verified: boolean; backup_id: string | null; age_hours: number | null; detail: string };
  extensions: LoaderMigrationExtension[];
  modded_world_warning: boolean;
  blockers: string[];
  ready: boolean;
}
export interface LoaderMigrationResult {
  id: string;
  name: string;
  distribution: string;
  minecraft_version: string;
  loader_version: string | null;
  worlds_copied: string[];
  source_directory: string;
  destination_directory: string;
  world_copy_operations: Array<{ source_path: string; destination_relative_path: string; detail: string }>;
  source_profile_id: string;
  source_unchanged: boolean;
  extensions: LoaderMigrationExtension[];
  next_route: string;
  eula_accepted: false;
}
export type TroubleshootingProblemId = "player_cannot_join" | "local_connection" | "public_connection" | "server_wont_start" | "timeouts_or_lag";
export interface TroubleshootingSource { id: string; title: string; url: string; publisher: string; checked_at: string }
export interface TroubleshootingProblem {
  id: TroubleshootingProblemId;
  title: string;
  summary: string;
  requires_player_name: boolean;
  checks: string[];
  possible_solutions: string[];
  source_ids: string[];
}
export interface TroubleshootingCatalog { version: string; problems: TroubleshootingProblem[]; sources: TroubleshootingSource[] }
export interface TroubleshootingCheck {
  id: string;
  label: string;
  status: "passed" | "flagged" | "unknown" | "info";
  certainty: "confirmed" | "possible" | "none";
  detail: string;
  source_ids: string[];
}
export interface TroubleshootingAction {
  id: "allowlist_add" | "pardon_player" | "enable_lan";
  label: string;
  description: string;
  impact: string;
  confirmation: string;
  available: boolean;
  blockers: string[];
  destructive: false;
}
export interface TroubleshootingAssessment {
  catalog_version: string;
  problem: TroubleshootingProblem;
  outcome: "problem_found" | "possible_cause" | "no_problem_found" | "incomplete";
  headline: string;
  detail: string;
  checks: TroubleshootingCheck[];
  actions: TroubleshootingAction[];
  next_steps: string[];
  sources: TroubleshootingSource[];
}
export interface UpdateBuild { version: string; commit: string | null; short_commit: string | null; committed_at: string | null; label: string; source: string }
export interface UpdateLatest { commit: string; short_commit: string; committed_at: string; summary: string }
export interface UpdateAnnouncement { version: string; label: string; commit: string; short_commit: string; previous_commit: string; summary: string | null }
export interface UpdateStatus {
  build: UpdateBuild;
  automatic: boolean;
  /** Whether this installation has the privileged helper that can install an update. */
  supported: boolean;
  decision: "current" | "install" | "stop_server_first" | "waiting_for_players" | "manual" | "failed";
  latest: UpdateLatest | null;
  checked_at: string | null;
  error: string | null;
  installing: boolean;
  last_result: {
    state: "downloading" | "installing" | "succeeded" | "failed";
    commit: string | null;
    detail: string;
    at: string;
    rolled_back?: boolean;
    retryable?: boolean;
    retry_after?: string | null;
    attempt?: string;
  } | null;
  announcement: UpdateAnnouncement | null;
}
export interface OverviewMetricPoint { at: string; cpu_percent: number; memory_percent: number; disk_percent: number; process_memory_bytes: number | null; world_size_bytes: number | null }
export interface OverviewWarning { code: string; title: string; detail: string; to: string; severity: "warning" | "danger" }
export interface OverviewActivity { id: string; category: string; result: string; detail: string; created_at: string; to: string }
export interface DailySummaryFact { label: string; detail: string; evidence: string }
export interface DailySummary {
  playable: DailySummaryFact & { state: string };
  join: DailySummaryFact & { address: string | null };
  players: DailySummaryFact & { online: number | null; max: number };
  backup: DailySummaryFact & { state: string; created_at: string | null; to: string };
  next_operation: DailySummaryFact & { at: string | null; to: string };
  focus: { kind: string; title: string; detail: string; to: string; severity: "success" | "warning" | "danger"; evidence: string };
}
export interface PerformanceEvidence {
  state: "available" | "partial" | "waiting" | "not_running" | "unsupported";
  available: boolean;
  source: string | null;
  sampling_period_seconds: number | null;
  sampled_at: string | null;
  tps: { one_minute: number | null; five_minutes: number | null; fifteen_minutes: number | null } | null;
  mspt: { five_seconds: number | null; ten_seconds: number | null; sixty_seconds: number | null } | null;
  detail: string;
}
export interface ActivityEvent { id: string; category: string; group: string; title: string; result: string; severity: "success" | "warning" | "danger"; detail: string; actor: string; profile: { id: string; name: string } | null; created_at: string; recovery_to: string; report_url: string }
export interface ActivityFeed { events: ActivityEvent[]; total: number; limit: number; offset: number }
export interface IncidentLogEntry { at: string; level: string; logger: string; message: string }
export interface ActivityIncident {
  anchor: ActivityEvent;
  recorded_facts: ActivityEvent[];
  observed_timing: { label: string; detail: string };
  possible_explanation: { state: string; detail: string };
  log_context: { state: string; detail: string; entries: IncidentLogEntry[] };
  safe_next_action: { label: string; detail: string; to: string };
}
export interface NotificationPreferences { server_crashes: boolean; failed_backups: boolean; failed_automations: boolean; low_disk_space: boolean; completed_updates: boolean; show_player_avatars: boolean; last_seen_at: string | null }
export interface LocalAlert { id: string; kind?: string; title: string; detail: string; severity: "success" | "warning" | "danger"; created_at: string; recovery_to: string }
export interface LocalNotifications { alerts: LocalAlert[]; unread_count: number }
export interface ProfileOverview {
  state: { value: ProcessState["state"]; reason: string; uptime_seconds: number | null };
  join: {
    host: string | null;
    port: number;
    address: string | null;
    bind_address: string | null;
    candidate_hosts: string[];
    local_only: boolean;
    public: {
      state: "unavailable" | "local_only" | "port_unverified";
      detected_ip: string | null;
      server_port: number;
      address: null;
      detail: string;
    };
  };
  players: {
    online: number | null;
    max: number;
    sample: string[];
    available: boolean;
    status_outcome: "responded" | "disabled" | "closed_early" | "timeout" | "unreachable" | "invalid_bind" | "invalid_response" | "not_running";
    status_detail: string;
  };
  metrics: { current: OverviewMetricPoint & { memory_used_bytes: number; memory_total_bytes: number; disk_used_bytes: number; disk_total_bytes: number }; history: OverviewMetricPoint[] };
  performance: PerformanceEvidence;
  last_backup: BackupRecord | null;
  next_operation: { label: string; at: string } | null;
  warnings: OverviewWarning[];
  activity: OverviewActivity[];
  capabilities: { tps: boolean; mspt: boolean; distribution_label: string };
  daily_summary: DailySummary;
}
export interface WorldCareStorageDisk { state: "available" | "missing" | "unavailable"; path: string; total_bytes: number | null; free_bytes: number | null; used_bytes: number | null; used_percent: number | null }
export interface BackupDestinationCheck { state: "available" | "missing" | "unavailable"; write_verified: boolean; read_verified: boolean; detail: string; checked_at: string }
export interface WorldCareDestination { label: string; configured_path: string; stored_bytes: number | null; disk: WorldCareStorageDisk; last_check: BackupDestinationCheck | null }
export interface WorldCleanupTarget { path: string; label: string; size_bytes: number | null; reason: string; recovery_effect: string }
export interface WorldCleanupPlan { plan_id: string | null; created_at: string | null; expires_at: string | null; can_apply: boolean; blockers: string[]; targets: WorldCleanupTarget[]; protected: Array<{ label: string; detail: string }> }
export interface WorldCareView {
  worlds: Array<{ name: string; size_bytes: number | null }>;
  world_size_bytes: number | null;
  disk: WorldCareStorageDisk;
  last_verified_backup: BackupRecord | null;
  backup_destinations: WorldCareDestination[];
  recovery: { entries: Array<{ label: string; size_bytes: number | null; state: "available" | "unknown" }>; total_bytes: number };
  cleanup: { available: boolean; detail: string };
}
export interface DiagnosticCapture { id: string; profile_id: string; source: string; kind: "spark_profiler"; duration_seconds: number; status: "in_progress" | "completed" | "failed" | "expired"; size_bytes: number | null; detail: string; created_at: string; completed_at: string | null; output_available: boolean; download_url: string | null }
export interface AutomationExecution { kind: "recurring" | "one_time"; action: "start" | "maintenance"; label: string; at: string; steps: string[] }
export interface AutomationEvent { id: string; run_at: string; backup_before_stop: boolean; power_off_after_stop: boolean; wake_time: string | null; only_when_empty: boolean }
export interface AutomationRun { id: string; trigger: "scheduled" | "one_time" | "manual"; action: "start" | "maintenance"; status: "success" | "failed" | "skipped"; steps: string[]; detail: string; duration_ms: number; started_at: string; completed_at: string }
export interface Schedule { id: string; profile_id: string; enabled: boolean; start_time: string | null; stop_time: string | null; backup_before_stop: boolean; power_off_after_stop: boolean; wake_time: string | null; weekdays: number[]; only_when_empty: boolean; power_capable: boolean; maintenance_steps: string[]; next_executions: AutomationExecution[]; one_time_events: AutomationEvent[]; history: AutomationRun[] }
export interface AutomationCapabilities { host_power: boolean }
export interface BackupRecord { id: string; profile_id: string; status: "in_progress" | "completed" | "failed" | "expired"; method: "world_archive"; trigger: "manual" | "schedule"; file_name: string | null; size_bytes: number | null; duration_ms: number | null; sha256: string | null; included_paths: string[]; archive_available: boolean; result: string; created_at: string; completed_at: string | null }
export interface RestorePreview { backup_id: string; verified: boolean; sha256: string; size_bytes: number; included_paths: string[]; worlds_replaced: string[]; required_bytes: number; available_bytes: number; backup_created_at: string | null; minecraft_version: string | null; can_restore: boolean; blockers: string[] }
export interface RestoreResult { restored_paths: string[]; preserved_paths: string[]; result: string }
export interface RecoveryDrillResult { backup_id: string; verified: boolean; staged_paths: string[]; staged_bytes: number; duration_ms: number; result: string }
export interface BackupPolicy {
  keep_count: number | null;
  keep_days: number | null;
  max_total_mb: number | null;
  redundancy_enabled: boolean;
  destinations: string[];
  compression: "fast" | "balanced" | "none";
  exclude_caches: boolean;
  deduplicate: boolean;
  storage_path: string | null;
}
export interface JavaRuntime { path: string; version: string; major: number }
export interface PrerequisitesView { distribution: string; label: string; minecraft_version: string | null; is_fixture: boolean; eula_accepted: boolean; required_java_major: number | null; java_runtimes: JavaRuntime[]; selected_java: JavaRuntime | null; java_satisfied: boolean; launch_files_ready: boolean; launch_problem: string | null; extension_directory: string | null; extension_directory_present: boolean }
export interface ExtensionEntry { file_name: string; size_bytes: number; sha256: string | null; sha512?: string | null; kind: "paper-plugin" | "fabric-mod" | "quilt-mod" | "neoforge-mod" | "forge-mod" | "unknown"; loaders: string[]; identifier: string | null; display_name: string | null; version: string | null; minecraft_constraint: string | null; environment: string | null; dependencies: string[]; readable: boolean }
export interface ManualImportReview {
  created_at: number;
  review_id: string;
  profile_id: string;
  distribution: string;
  destination: "plugins" | "mods";
  files: ExtensionEntry[];
  unknown_files: string[];
  blockers: string[];
  missing_dependencies: string[];
  requires_acknowledgement: boolean;
  expires_in_seconds: number;
}
export interface ManualImportResult {
  installed: ExtensionEntry[];
  destination: "plugins" | "mods";
  restart_required: boolean;
  source_verified: false;
  batch_id: string | null;
  warnings: string[];
}
export interface ExtensionUpdate { file_name: string; installed_version: string | null; new_version_number: string | null; new_file_name: string; project_id: string; version_id: string }
export interface ExtensionUpdates { updates: ExtensionUpdate[]; up_to_date: number; unknown: string[]; checked: number }
export interface ExtensionUpdateReviewFile {
  file_name: string;
  version_number: string | null;
  role: "replacement" | "dependency";
  action: "replace" | "install" | "already_present";
  required_by: string | null;
}
export interface ExtensionUpdateReview {
  review_id: string;
  file_name: string;
  installed_version: string | null;
  new_file_name: string;
  new_version_number: string | null;
  project_id: string;
  version_id: string;
  minecraft_version: string | null;
  distribution: string;
  required_java_major: number | null;
  files: ExtensionUpdateReviewFile[];
  dependencies: string[];
  restart_required: true;
  rollback_detail: string;
}
export interface ExtensionUpdateReviewResponse {
  review: ExtensionUpdateReview;
  maintenance_plan: MaintenancePlan;
}
export interface ExtensionUpdateResult {
  file_name: string;
  replaced: string;
  version_number: string | null;
  dependencies_installed: string[];
  recovery_id: string;
  rollback_detail: string;
  restart_required: true;
  batch_id: string | null;
  warnings: string[];
}
export interface ExtensionUpdateRecovery {
  recovery_id: string;
  old_file: string;
  new_files: string[];
  created_at: string | null;
}
export interface ServerUpgradeResult {
  minecraft_version: string | null;
  loader_version: string | null;
  recovery_id: string;
  restart_required: true;
  detail: string;
}
export interface ServerUpgradeRecovery {
  recovery_id: string;
  previous_version: string | null;
  new_version: string | null;
  previous_loader_version: string | null;
  new_loader_version: string | null;
  previous_paper_build: number | null;
  new_paper_build: number | null;
  created_at: string | null;
}
export interface ExtensionWarning { code: string; message: string; files: string[] }
export interface ExtensionsView { directory: string | null; present: boolean; entries: ExtensionEntry[]; disabled_entries: ExtensionEntry[]; warnings: ExtensionWarning[]; truncated: boolean }
export interface ExtensionRecommendation {
  id: string;
  project_id: string;
  source: "modrinth" | "hangar";
  title: string;
  purpose: string;
  state: "active" | "disabled" | "available" | "bundled" | "unknown" | "unavailable" | "needs-dependency";
  availability: "available" | "bundled" | "unknown" | "unavailable";
  detail: string;
  active: boolean;
  installed: boolean;
  disabled: boolean;
  dependencies: string[];
  missing_dependencies: string[];
  conflict_group: string | null;
  command_pack_id: string | null;
  latest_version: CatalogVersion | null;
  project_url: string;
}
export interface ExtensionRecommendations { distribution: string; minecraft_version: string | null; recommendations: ExtensionRecommendation[] }
export interface SharedMapView { config_present: boolean; config_path: string | null; internal_webserver_enabled: boolean; bind: string; port: number; normal_render_threads?: number | null; background_render_threads?: number | null; problem: string | null; health?: { state: "not_running" | "available" | "unavailable" | "unreachable" | "unhealthy"; detail: string; checked_at: string | null } }
export interface SharedMapLowResourceResult { config_path: string; backup_path: string; normal_render_threads: number; background_render_threads: number; detail: string }
export interface CatalogProject { project_id: string; slug: string | null; title: string | null; description: string | null; downloads: number | null; icon_url?: string | null; author?: string | null; project_type?: string | null; source?: string; page_url?: string | null; installable?: boolean }
export interface CatalogSearch { minecraft_version?: string | null; source?: string; projects: CatalogProject[]; total?: number; offset?: number; limit?: number }
export interface CatalogVersion { version_id: string; version_number: string | null; version_type: string | null; date_published: string | null; game_versions: string[]; loaders: string[]; external_url?: string | null; required_plugins?: string[] }
export interface ModpackInstallResult { id: string; name: string; directory: string; distribution: string; minecraft_version: string; loader_version: string | null; installed_files: number; override_files: number; skipped_unsupported: string[]; notes: string[]; eula_accepted: boolean }
export interface ProvisionVersions { distribution: string; versions: string[] }
export interface ProvisionResult { id: string; name: string; distribution: string; minecraft_version: string; loader_version: string | null; paper_build?: number | null; directory: string; notes: string[]; eula_accepted: boolean }
export interface ModConfigEntry { path: string; size_bytes: number }
export interface ModConfigsView { distribution: string; directory: string; files: ModConfigEntry[] }
export interface ModConfigDocument { path: string; content: string; revision: string; size_bytes: number; restart_required?: boolean }
export type FileCategory = "config" | "logs" | "extensions" | "world" | "backups"
export interface FileNode { name: string; path: string; is_dir: boolean; size_bytes: number | null; modified_at: string | null; viewable: boolean; editable: boolean }
export interface FileListing { category: string; path: string; entries: FileNode[]; writable: boolean; stopped_required: boolean; host_path: string }
export interface FileContent { path: string; content: string; revision: string; editable: boolean; host_path: string }
export interface FileEditPreview { revision: string; valid: boolean; problems: string[]; no_changes: boolean }
export interface FileEditResult { path: string; snapshot_name: string; previous_revision: string; revision: string }
export interface FileRenameResult { path: string }
export interface FileDeleteResult { snapshot_name: string | null; preserved_name: string | null }
export interface FileUploadResult { uploaded: string[]; received_bytes: number }
export interface ArchiveExtractResult { promoted: string[]; preserved: string[] }

/**
 * A failed request that keeps its parsed body.
 *
 * Some refusals are informative rather than fatal — a stale maintenance plan
 * answers 409 with the fresh review attached — and a caller that only ever saw
 * `message` would have to throw that away and ask again.
 */
export class ApiRequestError extends Error {
  /** The stable machine code from the envelope, e.g. `REQUEST_INVALID` — `""` when the body wasn't a parsed error envelope. */
  readonly code: string;
  readonly recovery?: string;
  /** Per-field validation failures, keyed by request body field name. Empty when the server didn't send any. */
  readonly fields: FieldError[];
  constructor(message: string, readonly status: number, readonly body: unknown) {
    super(message);
    this.name = "ApiRequestError";
    const envelope = (body as ApiError | null)?.error;
    this.code = envelope?.code ?? "";
    this.recovery = envelope?.recovery;
    this.fields = envelope?.fields ?? [];
  }
}

/** Maps a caught error's per-field failures by `field`, so a form can look up its own controls. Returns an empty map for anything else. */
export function fieldErrorsOf(error: unknown): Map<string, FieldError> {
  if (!(error instanceof ApiRequestError) || error.fields.length === 0) return new Map();
  return new Map(error.fields.map(field => [field.field, field]));
}

let csrfToken = sessionStorage.getItem("blockstead_csrf") ?? "";
export const setCsrf = (value: string) => { csrfToken = value; sessionStorage.setItem("blockstead_csrf", value); };
export const clearCsrf = () => { csrfToken = ""; sessionStorage.removeItem("blockstead_csrf"); };
export const getCsrf = () => csrfToken;

// Sessions expire server-side; without this hook a signed-out dashboard keeps
// rendering its last successful data forever. App registers a handler that
// returns the owner to the sign-in screen the moment any request comes back 401.
let onAuthExpired: (() => void) | null = null;
export const setOnAuthExpired = (handler: (() => void) | null) => { onAuthExpired = handler; };
export const notifyAuthExpired = () => { clearCsrf(); onAuthExpired?.(); };
const reportAuthExpired = (status: number) => { if (status === 401) notifyAuthExpired(); };

export async function apiBlob(path: string): Promise<Blob> {
  const response = await fetch(`/api/v1${path}`);
  reportAuthExpired(response.status);
  if (!response.ok) {
    const body = await response.json().catch(() => null) as ApiError | null;
    throw new ApiRequestError(body?.error?.message ?? `Request failed (${response.status})`, response.status, body);
  }
  return response.blob();
}

/** POST a FormData body with upload progress, which fetch cannot report. */
export function apiUpload<T>(path: string, form: FormData, onProgress?: (loadedBytes: number, totalBytes: number) => void): Promise<T> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", `/api/v1${path}`);
    request.responseType = "json";
    request.setRequestHeader("X-CSRF-Token", csrfToken);
    if (onProgress) request.upload.onprogress = event => { if (event.lengthComputable) onProgress(event.loaded, event.total); };
    request.onerror = () => reject(new Error("The upload could not reach Blockstead. Check that the dashboard is still running and try again."));
    request.onload = () => {
      const body = request.response as (ApiError & T) | null;
      if (request.status >= 200 && request.status < 300) resolve(body as T);
      else {
        reportAuthExpired(request.status);
        const message = body?.error?.recovery ? `${body.error.message} ${body.error.recovery}` : body?.error?.message ?? "Upload failed.";
        reject(new ApiRequestError(message, request.status, body));
      }
    };
    request.send(form);
  });
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const method = init.method ?? "GET";
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) headers.set("X-CSRF-Token", csrfToken);
  const response = await fetch(`/api/v1${path}`, { ...init, headers, credentials: "same-origin" });
  if (!response.ok) {
    reportAuthExpired(response.status);
    const body = await response.json().catch(() => null) as ApiError | null;
    const message = body?.error?.recovery
      ? `${body.error.message} ${body.error.recovery}`
      : body?.error?.message ?? "Request failed.";
    throw new ApiRequestError(message, response.status, body);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function getProfileRuntime(profileId: string): Promise<ProfileRuntimeSettings> {
  return api<ProfileRuntimeSettings>(`/profiles/${profileId}/runtime`);
}

export function updateProfileRuntime(
  profileId: string,
  payload: ProfileRuntimeUpdate,
): Promise<ProfileRuntimeSettings> {
  return api<ProfileRuntimeSettings>(`/profiles/${profileId}/runtime`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}
