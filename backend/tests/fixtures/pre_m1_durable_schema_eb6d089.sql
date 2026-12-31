-- DDL exported from SQLite after init_db at git commit eb6d089dcc8a167f0fb0cee8d1fbdd9954c6adc2.
CREATE TABLE agent_definition_versions (
	agent_id VARCHAR(100) NOT NULL, 
	version INTEGER NOT NULL, 
	fingerprint VARCHAR(64) NOT NULL, 
	definition_json TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (agent_id, version)
);

CREATE TABLE agent_execution_checkpoints (
	id VARCHAR(36) NOT NULL, 
	owner_id VARCHAR(80) NOT NULL, 
	job_id VARCHAR(36) NOT NULL, 
	task_id VARCHAR(36) NOT NULL, 
	execution_id VARCHAR(36) NOT NULL, 
	version INTEGER NOT NULL, 
	ownership_generation INTEGER NOT NULL, 
	reservation_generation INTEGER NOT NULL, 
	phase VARCHAR(30) NOT NULL, 
	next_step_index INTEGER NOT NULL, 
	active_step_id INTEGER, 
	task_steps_sha256 VARCHAR(64) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(job_id) REFERENCES background_jobs (id) ON DELETE RESTRICT, 
	FOREIGN KEY(task_id) REFERENCES agent_tasks (id) ON DELETE RESTRICT, 
	FOREIGN KEY(execution_id) REFERENCES agent_executions (id) ON DELETE RESTRICT
);

CREATE TABLE agent_executions (
	id VARCHAR(36) NOT NULL, 
	owner_id VARCHAR(80) NOT NULL, 
	agent_id VARCHAR(100) NOT NULL, 
	registry_version INTEGER NOT NULL, 
	definition_fingerprint VARCHAR(64) NOT NULL, 
	privacy_ceiling VARCHAR(20) NOT NULL, 
	parent_execution_id VARCHAR(36), 
	task_id VARCHAR(36) NOT NULL, 
	job_id VARCHAR(36), 
	status VARCHAR(20) NOT NULL, 
	checkpoint_version INTEGER DEFAULT 0 NOT NULL, 
	ownership_generation INTEGER DEFAULT 0 NOT NULL, 
	error_classification VARCHAR(60) NOT NULL, 
	created_at DATETIME NOT NULL, 
	started_at DATETIME, 
	completed_at DATETIME, 
	PRIMARY KEY (id)
);

CREATE TABLE agent_tasks (
	id VARCHAR(36) NOT NULL, 
	owner_id VARCHAR(80) DEFAULT 'owner' NOT NULL, 
	agent_id VARCHAR(100) DEFAULT 'orbit.generalist' NOT NULL, 
	registry_version INTEGER DEFAULT 1 NOT NULL, 
	definition_fingerprint VARCHAR(64) DEFAULT '' NOT NULL, 
	privacy_ceiling VARCHAR(20) DEFAULT 'local_only' NOT NULL, 
	objective TEXT NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	steps_json TEXT NOT NULL, 
	result_summary TEXT NOT NULL, 
	requires_approval BOOLEAN NOT NULL, 
	execution_owner_id VARCHAR(80), 
	execution_token VARCHAR(80), 
	execution_generation INTEGER NOT NULL, 
	execution_lease_expires_at DATETIME, 
	last_execution_id VARCHAR(36), 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE approval_requests (
	id VARCHAR(36) NOT NULL, 
	action_type VARCHAR(100) NOT NULL, 
	zone VARCHAR(20) NOT NULL, 
	resource_summary VARCHAR(300) NOT NULL, 
	payload_json TEXT NOT NULL, 
	action_hash VARCHAR(64) NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	requested_by VARCHAR(120) NOT NULL, 
	owner_id VARCHAR(80) NOT NULL, 
	agent_task_id VARCHAR(36), 
	agent_step_id INTEGER, 
	decision_note TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	decided_at DATETIME, 
	consumed_at DATETIME, 
	expires_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE background_job_events (
	id VARCHAR(36) NOT NULL, 
	job_id VARCHAR(36) NOT NULL, 
	owner_id VARCHAR(80) NOT NULL, 
	event_type VARCHAR(60) NOT NULL, 
	detail VARCHAR(300) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE background_jobs (
	id VARCHAR(36) NOT NULL, 
	owner_id VARCHAR(80) NOT NULL, 
	job_type VARCHAR(80) NOT NULL, 
	resource_key VARCHAR(120) NOT NULL, 
	input_json TEXT NOT NULL, 
	state VARCHAR(20) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	scheduled_at DATETIME, 
	started_at DATETIME, 
	completed_at DATETIME, 
	attempt_count INTEGER NOT NULL, 
	max_attempts INTEGER NOT NULL, 
	next_retry_at DATETIME, 
	lease_expires_at DATETIME, 
	cancellation_requested_at DATETIME, 
	worker_token VARCHAR(80), 
	ownership_generation INTEGER NOT NULL, 
	retry_safe BOOLEAN NOT NULL, 
	error_classification VARCHAR(60) NOT NULL, 
	error_summary VARCHAR(500) NOT NULL, 
	idempotency_key VARCHAR(120) NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE conversations (
	id VARCHAR(36) NOT NULL, 
	owner_id VARCHAR(80) DEFAULT 'owner' NOT NULL, 
	title VARCHAR(200) NOT NULL, 
	language VARCHAR(20) NOT NULL, 
	is_private BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE daily_policy_limits (
	id VARCHAR(36) NOT NULL, 
	action_type VARCHAR(100) NOT NULL, 
	max_per_day INTEGER NOT NULL, 
	used_today INTEGER NOT NULL, 
	quota_date VARCHAR(10) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	notes TEXT NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE email_drafts (
	id VARCHAR(36) NOT NULL, 
	to_address VARCHAR(255) NOT NULL, 
	subject VARCHAR(300) NOT NULL, 
	body TEXT NOT NULL, 
	tone VARCHAR(40) NOT NULL, 
	category VARCHAR(40) NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE freelance_leads (
	id VARCHAR(36) NOT NULL, 
	client_name VARCHAR(200) NOT NULL, 
	company VARCHAR(200) NOT NULL, 
	contact_email VARCHAR(255) NOT NULL, 
	source VARCHAR(100) NOT NULL, 
	project_title VARCHAR(300) NOT NULL, 
	budget_inr FLOAT NOT NULL, 
	status VARCHAR(40) NOT NULL, 
	score INTEGER NOT NULL, 
	notes TEXT NOT NULL, 
	proposal_text TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE income_entries (
	id VARCHAR(36) NOT NULL, 
	source VARCHAR(200) NOT NULL, 
	description VARCHAR(300) NOT NULL, 
	amount_inr FLOAT NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	recorded_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE memories (
	id VARCHAR(36) NOT NULL, 
	owner_id VARCHAR(80) DEFAULT 'owner' NOT NULL, 
	memory_type VARCHAR(40) NOT NULL, 
	content TEXT NOT NULL, 
	tags VARCHAR(300) NOT NULL, 
	importance INTEGER NOT NULL, 
	is_private BOOLEAN NOT NULL, 
	memory_key VARCHAR(120), 
	source_conversation_id VARCHAR(36), 
	source_message_id VARCHAR(36), 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	expires_at DATETIME, 
	PRIMARY KEY (id)
);

CREATE TABLE messages (
	id VARCHAR(36) NOT NULL, 
	conversation_id VARCHAR(36) NOT NULL, 
	role VARCHAR(20) NOT NULL, 
	content TEXT NOT NULL, 
	provider VARCHAR(60) NOT NULL, 
	model VARCHAR(120) NOT NULL, 
	latency_ms INTEGER NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(conversation_id) REFERENCES conversations (id) ON DELETE CASCADE
);

CREATE TABLE paired_devices (
	id VARCHAR(36) NOT NULL, 
	device_name VARCHAR(120) NOT NULL, 
	platform VARCHAR(40) NOT NULL, 
	pairing_code VARCHAR(64) NOT NULL, 
	token_preview VARCHAR(24) NOT NULL, 
	token_hash VARCHAR(64), 
	permissions VARCHAR(300) NOT NULL, 
	is_active BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	last_seen_at DATETIME, 
	PRIMARY KEY (id)
);

CREATE TABLE social_accounts (
	id VARCHAR(36) NOT NULL, 
	platform VARCHAR(40) NOT NULL, 
	handle VARCHAR(120) NOT NULL, 
	display_name VARCHAR(200) NOT NULL, 
	connection_status VARCHAR(30) NOT NULL, 
	notes TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE social_posts (
	id VARCHAR(36) NOT NULL, 
	platform VARCHAR(40) NOT NULL, 
	title VARCHAR(250) NOT NULL, 
	content TEXT NOT NULL, 
	hashtags VARCHAR(300) NOT NULL, 
	scheduled_for VARCHAR(60) NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE system_control_state (
	id VARCHAR(24) NOT NULL, 
	mode VARCHAR(30) NOT NULL, 
	reason TEXT NOT NULL, 
	triggered_by VARCHAR(120) NOT NULL, 
	triggered_at DATETIME, 
	resumed_at DATETIME, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE tool_executions (
	id VARCHAR(36) NOT NULL, 
	tool_name VARCHAR(100) NOT NULL, 
	input_json TEXT NOT NULL, 
	output_json TEXT NOT NULL, 
	approval_status VARCHAR(30) NOT NULL, 
	execution_status VARCHAR(30) NOT NULL, 
	agent_execution_id VARCHAR(36), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(agent_execution_id) REFERENCES agent_executions (id) ON DELETE SET NULL
);

CREATE TABLE video_projects (
	id VARCHAR(36) NOT NULL, 
	title VARCHAR(250) NOT NULL, 
	topic TEXT NOT NULL, 
	platform VARCHAR(40) NOT NULL, 
	duration_seconds INTEGER NOT NULL, 
	language VARCHAR(20) NOT NULL, 
	script_text TEXT NOT NULL, 
	scenes_json TEXT NOT NULL, 
	status VARCHAR(30) NOT NULL, 
	output_path VARCHAR(500) NOT NULL, 
	render_log TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE INDEX ix_agent_execution_checkpoint_owner_job ON agent_execution_checkpoints (owner_id, job_id, execution_id);

CREATE INDEX ix_agent_execution_checkpoints_execution_id ON agent_execution_checkpoints (execution_id);

CREATE INDEX ix_agent_execution_checkpoints_job_id ON agent_execution_checkpoints (job_id);

CREATE INDEX ix_agent_execution_checkpoints_owner_id ON agent_execution_checkpoints (owner_id);

CREATE INDEX ix_agent_execution_checkpoints_task_id ON agent_execution_checkpoints (task_id);

CREATE INDEX ix_agent_executions_agent_id ON agent_executions (agent_id);

CREATE INDEX ix_agent_executions_job_id ON agent_executions (job_id);

CREATE INDEX ix_agent_executions_owner_id ON agent_executions (owner_id);

CREATE INDEX ix_agent_executions_parent_execution_id ON agent_executions (parent_execution_id);

CREATE INDEX ix_agent_executions_status ON agent_executions (status);

CREATE INDEX ix_agent_executions_task_id ON agent_executions (task_id);

CREATE INDEX ix_agent_tasks_agent_id ON agent_tasks (agent_id);

CREATE INDEX ix_agent_tasks_execution_owner_id ON agent_tasks (execution_owner_id);

CREATE INDEX ix_agent_tasks_execution_token ON agent_tasks (execution_token);

CREATE INDEX ix_agent_tasks_last_execution_id ON agent_tasks (last_execution_id);

CREATE INDEX ix_agent_tasks_owner_id ON agent_tasks (owner_id);

CREATE INDEX ix_agent_tasks_status ON agent_tasks (status);

CREATE INDEX ix_approval_requests_action_hash ON approval_requests (action_hash);

CREATE INDEX ix_approval_requests_action_type ON approval_requests (action_type);

CREATE INDEX ix_approval_requests_agent_task_id ON approval_requests (agent_task_id);

CREATE INDEX ix_approval_requests_owner_id ON approval_requests (owner_id);

CREATE INDEX ix_approval_requests_status ON approval_requests (status);

CREATE INDEX ix_background_job_events_job_id ON background_job_events (job_id);

CREATE INDEX ix_background_job_events_owner_id ON background_job_events (owner_id);

CREATE INDEX ix_background_jobs_claim ON background_jobs (state, scheduled_at, next_retry_at);

CREATE INDEX ix_background_jobs_job_type ON background_jobs (job_type);

CREATE INDEX ix_background_jobs_owner_id ON background_jobs (owner_id);

CREATE INDEX ix_background_jobs_state ON background_jobs (state);

CREATE INDEX ix_background_jobs_worker_token ON background_jobs (worker_token);

CREATE INDEX ix_conversations_is_private ON conversations (is_private);

CREATE INDEX ix_conversations_owner_id ON conversations (owner_id);

CREATE UNIQUE INDEX ix_daily_policy_limits_action_type ON daily_policy_limits (action_type);

CREATE INDEX ix_freelance_leads_status ON freelance_leads (status);

CREATE INDEX ix_memories_memory_type ON memories (memory_type);

CREATE INDEX ix_memories_owner_id ON memories (owner_id);

CREATE INDEX ix_messages_conversation_id ON messages (conversation_id);

CREATE UNIQUE INDEX ix_paired_devices_pairing_code ON paired_devices (pairing_code);

CREATE UNIQUE INDEX ix_paired_devices_token_hash ON paired_devices (token_hash);

CREATE INDEX ix_tool_executions_agent_execution_id ON tool_executions (agent_execution_id);

CREATE INDEX ix_tool_executions_tool_name ON tool_executions (tool_name);

CREATE UNIQUE INDEX uq_agent_execution_checkpoint_version ON agent_execution_checkpoints (execution_id, version);

CREATE UNIQUE INDEX uq_background_jobs_active_resource ON background_jobs (owner_id, job_type, resource_key) WHERE state IN ('queued', 'running', 'retry_wait') AND resource_key <> '';

CREATE UNIQUE INDEX uq_background_jobs_owner_idempotency ON background_jobs (owner_id, idempotency_key);

CREATE UNIQUE INDEX uq_memories_owner_type_key_private ON memories (owner_id, memory_type, memory_key, is_private);

CREATE TRIGGER agent_definition_versions_no_delete
                BEFORE DELETE ON agent_definition_versions
                BEGIN
                    SELECT RAISE(ABORT, 'agent_definition_versions is immutable');
                END;

CREATE TRIGGER agent_definition_versions_no_update
                BEFORE UPDATE ON agent_definition_versions
                BEGIN
                    SELECT RAISE(ABORT, 'agent_definition_versions is immutable');
                END;

CREATE TRIGGER agent_execution_checkpoints_no_delete BEFORE DELETE ON agent_execution_checkpoints BEGIN SELECT RAISE(ABORT, 'agent_execution_checkpoints is append-only'); END;

CREATE TRIGGER agent_execution_checkpoints_no_update BEFORE UPDATE ON agent_execution_checkpoints BEGIN SELECT RAISE(ABORT, 'agent_execution_checkpoints is append-only'); END;

CREATE TRIGGER background_job_events_no_delete
                BEFORE DELETE ON background_job_events
                BEGIN
                    SELECT RAISE(ABORT, 'background_job_events is append-only');
                END;

CREATE TRIGGER background_job_events_no_update
                BEFORE UPDATE ON background_job_events
                BEGIN
                    SELECT RAISE(ABORT, 'background_job_events is append-only');
                END;

CREATE TRIGGER background_jobs_valid_state_transition
                BEFORE UPDATE OF state ON background_jobs
                WHEN OLD.state <> NEW.state AND NOT (
                    (OLD.state = 'queued' AND NEW.state IN ('running', 'cancelled')) OR
                    (OLD.state = 'running' AND NEW.state IN ('retry_wait', 'succeeded', 'failed', 'cancelled')) OR
                    (OLD.state = 'retry_wait' AND NEW.state IN ('running', 'failed', 'cancelled'))
                )
                BEGIN
                    SELECT RAISE(ABORT, 'invalid background job state transition');
                END;

CREATE TRIGGER tool_executions_no_delete
                BEFORE DELETE ON tool_executions
                BEGIN
                    SELECT RAISE(ABORT, 'tool_executions is append-only');
                END;

CREATE TRIGGER tool_executions_no_update
                BEFORE UPDATE ON tool_executions
                BEGIN
                    SELECT RAISE(ABORT, 'tool_executions is append-only');
                END;
