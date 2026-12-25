CREATE TABLE IF NOT EXISTS activities(
 activity_id TEXT PRIMARY KEY, garmin_activity_id TEXT UNIQUE, raw_fit_sha256 TEXT UNIQUE NOT NULL,
 fingerprint TEXT NOT NULL, conflict_flag INTEGER NOT NULL DEFAULT 0, source_type TEXT NOT NULL,
 sport_category TEXT NOT NULL DEFAULT 'running', run_subtype TEXT NOT NULL, title TEXT NOT NULL,
 start_time_utc TEXT NOT NULL, start_time_local TEXT NOT NULL, raw_distance_m REAL NOT NULL,
 calibrated_distance_m REAL NOT NULL, moving_duration_s REAL NOT NULL, elapsed_duration_s REAL,
 elevation_gain_m REAL, elevation_loss_m REAL, data_quality_grade TEXT NOT NULL,
 calibration_version TEXT NOT NULL, calibration_log_json TEXT NOT NULL, raw_fit_path TEXT NOT NULL,
 parsed_series_path TEXT NOT NULL, full_series_path TEXT,
 series_precision TEXT NOT NULL DEFAULT 'downsampled_legacy',
 summary_hash TEXT NOT NULL, summary_json TEXT NOT NULL, api_list_hash TEXT,
 status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS activity_order ON activities(start_time_local,start_time_utc,activity_id);
CREATE INDEX IF NOT EXISTS activity_fingerprint ON activities(fingerprint);
CREATE TABLE IF NOT EXISTS activity_metrics(
 activity_id TEXT NOT NULL REFERENCES activities, calibration_version TEXT NOT NULL,
 metrics_json TEXT NOT NULL, is_current INTEGER DEFAULT 1, PRIMARY KEY(activity_id,calibration_version));
CREATE TABLE IF NOT EXISTS scoring_runs(
 scoring_run_id TEXT PRIMARY KEY, run_mode TEXT NOT NULL, granularity TEXT NOT NULL,
 frozen_activity_ids_json TEXT NOT NULL, frozen_config_json TEXT NOT NULL, frozen_inputs_json TEXT NOT NULL,
 status TEXT NOT NULL, started_at TEXT NOT NULL, published_at TEXT, baseline_json TEXT);
CREATE TABLE IF NOT EXISTS activity_evaluations(
 scoring_run_id TEXT NOT NULL REFERENCES scoring_runs, activity_id TEXT NOT NULL REFERENCES activities,
 ai_provider TEXT NOT NULL, ai_model TEXT NOT NULL, scoring_version TEXT NOT NULL, prompt_hash TEXT NOT NULL,
 single_ability_score REAL NOT NULL, single_quality_score REAL NOT NULL, output_json TEXT NOT NULL,
 is_current INTEGER DEFAULT 0, created_at TEXT NOT NULL, PRIMARY KEY(scoring_run_id,activity_id));
CREATE UNIQUE INDEX IF NOT EXISTS current_eval ON activity_evaluations(activity_id) WHERE is_current=1;
CREATE TABLE IF NOT EXISTS ability_snapshots(
 scoring_run_id TEXT NOT NULL, activity_id TEXT NOT NULL, road_ability_score REAL NOT NULL,
 trail_ability_score REAL NOT NULL, snapshot_json TEXT NOT NULL, is_current INTEGER DEFAULT 0,
 PRIMARY KEY(scoring_run_id,activity_id),
 FOREIGN KEY(scoring_run_id,activity_id) REFERENCES activity_evaluations(scoring_run_id,activity_id));
CREATE UNIQUE INDEX IF NOT EXISTS current_snapshot ON ability_snapshots(activity_id) WHERE is_current=1;
CREATE TABLE IF NOT EXISTS background_tasks(
 task_id TEXT PRIMARY KEY, task_type TEXT NOT NULL, scoring_run_id TEXT REFERENCES scoring_runs,
 status TEXT NOT NULL, params_json TEXT NOT NULL, cursor_json TEXT NOT NULL DEFAULT '{}',
 total_items INTEGER DEFAULT 0, processed_items INTEGER DEFAULT 0, skipped_items INTEGER DEFAULT 0,
 failed_items INTEGER DEFAULT 0, checkpoint_activity_id TEXT, current_stage TEXT NOT NULL,
 current_message TEXT NOT NULL, pause_requested INTEGER DEFAULT 0, created_at TEXT NOT NULL,
 started_at TEXT, finished_at TEXT);
CREATE TABLE IF NOT EXISTS task_events(
 event_id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT NOT NULL REFERENCES background_tasks,
 event_type TEXT NOT NULL,payload_json TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS task_events_page ON task_events(task_id,event_id);
CREATE TABLE IF NOT EXISTS notification_outbox(
 id INTEGER PRIMARY KEY, biz_key TEXT UNIQUE NOT NULL, card_type TEXT NOT NULL, activity_id TEXT,
 channel_mode TEXT NOT NULL, payload_json TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 attempt_count INTEGER DEFAULT 0, last_error TEXT, created_at TEXT NOT NULL, sent_at TEXT, retry_at REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS app_settings(
 key TEXT PRIMARY KEY,value_json TEXT NOT NULL,config_version INTEGER NOT NULL DEFAULT 1,
 updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS feishu_event_dedup(message_id TEXT PRIMARY KEY,event_id TEXT UNIQUE,received_at TEXT);
CREATE TABLE IF NOT EXISTS scoring_calibrations(
 scoring_run_id TEXT NOT NULL REFERENCES scoring_runs, activity_id TEXT NOT NULL REFERENCES activities,
 revision TEXT NOT NULL, result_json TEXT NOT NULL, PRIMARY KEY(scoring_run_id,activity_id));
CREATE TABLE IF NOT EXISTS periodic_reports(
 report_id TEXT PRIMARY KEY, report_type TEXT NOT NULL, period_key TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1, period_start TEXT NOT NULL, period_end TEXT NOT NULL,
 is_partial INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, ai_provider TEXT NOT NULL DEFAULT '',
 ai_model TEXT NOT NULL DEFAULT '', headline TEXT NOT NULL DEFAULT '', summary_metrics_json TEXT NOT NULL,
 content_markdown TEXT NOT NULL DEFAULT '', structured_json TEXT, last_error TEXT,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS periodic_reports_rev
 ON periodic_reports(report_type,period_key,revision);
CREATE INDEX IF NOT EXISTS periodic_reports_lookup
 ON periodic_reports(report_type,period_start DESC,revision DESC);
