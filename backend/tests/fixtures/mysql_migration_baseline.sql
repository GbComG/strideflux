CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Running upgrade  -> 32787f496365

CREATE TABLE imported_files (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    sync_job_id BIGINT UNSIGNED, 
    file_name VARCHAR(255) NOT NULL, 
    file_size BIGINT NOT NULL, 
    file_hash CHAR(64) NOT NULL, 
    file_format ENUM('csv','json') NOT NULL, 
    mapping_json JSON, 
    total_rows INTEGER, 
    success_rows INTEGER, 
    failed_rows INTEGER, 
    skipped_rows INTEGER, 
    error_summary JSON, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    CONSTRAINT pk_imported_files PRIMARY KEY (id)
)COMMENT='导入文件元信息';

CREATE INDEX idx_file_user ON imported_files (user_id, created_at);

CREATE TABLE users (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    username VARCHAR(64) NOT NULL, 
    email VARCHAR(128), 
    password_hash VARCHAR(255) COMMENT 'MVP 单用户可为空；多用户启用时必填', 
    is_active TINYINT(1) NOT NULL DEFAULT 1, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, 
    CONSTRAINT pk_users PRIMARY KEY (id), 
    CONSTRAINT uk_users_email UNIQUE (email), 
    CONSTRAINT uk_users_username UNIQUE (username)
)COMMENT='用户主体；MVP 单用户但全链路带 user_id';

CREATE TABLE activities (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    activity_type VARCHAR(32) NOT NULL COMMENT '内部枚举，来源映射后写入', 
    started_at DATETIME NOT NULL COMMENT 'UTC', 
    tz_offset_min SMALLINT NOT NULL DEFAULT 0, 
    duration_s INTEGER UNSIGNED NOT NULL, 
    moving_duration_s INTEGER UNSIGNED, 
    distance_m DECIMAL(12, 2) NOT NULL, 
    avg_pace_s_per_km DECIMAL(8, 2) COMMENT '派生：duration/distance', 
    best_pace_s_per_km DECIMAL(8, 2), 
    avg_hr SMALLINT, 
    max_hr SMALLINT, 
    elevation_gain_m DECIMAL(8, 2), 
    elevation_loss_m DECIMAL(8, 2), 
    calories INTEGER, 
    title VARCHAR(128), 
    note TEXT, 
    is_simulated TINYINT(1) NOT NULL DEFAULT 0, 
    is_manual_edited TINYINT(1) NOT NULL DEFAULT 0, 
    manual_override_fields JSON COMMENT '被用户覆盖的字段名数组', 
    raw_extras JSON COMMENT '平台独有字段', 
    deleted_at DATETIME, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, 
    CONSTRAINT pk_activities PRIMARY KEY (id), 
    CONSTRAINT fk_act_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)COMMENT='统一训练记录（去重合并后）';

CREATE INDEX idx_act_user_sim ON activities (user_id, is_simulated, started_at);

CREATE INDEX idx_act_user_time ON activities (user_id, started_at);

CREATE INDEX idx_act_user_type_time ON activities (user_id, activity_type, started_at);

CREATE TABLE agent_conversations (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    title VARCHAR(128), 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, 
    CONSTRAINT pk_agent_conversations PRIMARY KEY (id), 
    CONSTRAINT fk_conv_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)COMMENT='Agent 会话';

CREATE INDEX idx_conv_user ON agent_conversations (user_id, updated_at);

CREATE TABLE data_sources (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    source_type ENUM('manual','coros_mcp','garmin_mcp') NOT NULL, 
    name VARCHAR(64) NOT NULL, 
    implementation VARCHAR(64) COMMENT '同一平台的不同 MCP 实现标识', 
    config_json JSON COMMENT '地址/协议/非敏感参数', 
    credentials_enc VARBINARY(2048) COMMENT 'AES-GCM 密文，禁止明文', 
    status ENUM('unconfigured','configured','connecting','connected','syncing','sync_failed','reauthorization_required','disabled') NOT NULL DEFAULT 'unconfigured', 
    is_enabled TINYINT(1) NOT NULL DEFAULT 0, 
    schedule_enabled TINYINT(1) NOT NULL COMMENT '定时同步，默认关闭' DEFAULT 0, 
    schedule_cron VARCHAR(64), 
    incremental_supported TINYINT(1), 
    last_connected_at DATETIME, 
    last_synced_at DATETIME, 
    last_sync_result VARCHAR(255), 
    watermark_at DATETIME COMMENT '增量水位：最后一条记录时间', 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, 
    CONSTRAINT pk_data_sources PRIMARY KEY (id), 
    CONSTRAINT fk_ds_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
    CONSTRAINT uk_ds UNIQUE (user_id, source_type, name)
)COMMENT='数据源实例配置';

CREATE TABLE user_profiles (
    user_id BIGINT UNSIGNED NOT NULL, 
    display_name VARCHAR(64), 
    weight_kg DECIMAL(5, 2), 
    height_cm SMALLINT, 
    birth_year SMALLINT, 
    hr_max SMALLINT COMMENT '最大心率，用于区间计算', 
    hr_rest SMALLINT COMMENT '静息心率', 
    hr_lthr SMALLINT COMMENT '乳酸阈心率；hr_zone_model=lthr 时必需', 
    timezone VARCHAR(64) NOT NULL COMMENT 'IANA 时区标识' DEFAULT 'Asia/Shanghai', 
    hr_zone_model ENUM('percent_max','karvonen','lthr','manual') NOT NULL DEFAULT 'percent_max', 
    hr_zones_json JSON COMMENT '五区上下界', 
    preferred_units ENUM('metric','imperial') NOT NULL DEFAULT 'metric', 
    week_start TINYINT NOT NULL COMMENT '1=周一' DEFAULT 1, 
    exclude_simulated TINYINT(1) NOT NULL COMMENT '统计默认排除模拟数据' DEFAULT 1, 
    custom_activity_types JSON, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, 
    CONSTRAINT pk_user_profiles PRIMARY KEY (user_id), 
    CONSTRAINT fk_profiles_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)COMMENT='生理基线：心率分析的前置条件';

CREATE TABLE user_settings (
    user_id BIGINT UNSIGNED NOT NULL, 
    preferences_json JSON, 
    llm_base_url VARCHAR(512), 
    llm_model VARCHAR(128), 
    llm_api_key_enc VARBINARY(2048) COMMENT 'LLM API Key 加密存储，禁止明文', 
    llm_temperature DECIMAL(3, 2), 
    llm_max_tokens INTEGER, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, 
    CONSTRAINT pk_user_settings PRIMARY KEY (user_id), 
    CONSTRAINT fk_settings_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)COMMENT='用户界面、分析与大模型设置';

CREATE TABLE activity_laps (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    activity_id BIGINT UNSIGNED NOT NULL, 
    lap_index SMALLINT NOT NULL, 
    distance_m DECIMAL(12, 2) NOT NULL, 
    duration_s INTEGER UNSIGNED NOT NULL, 
    avg_pace_s_per_km DECIMAL(8, 2), 
    avg_hr SMALLINT, 
    max_hr SMALLINT, 
    elevation_gain_m DECIMAL(8, 2), 
    CONSTRAINT pk_activity_laps PRIMARY KEY (id), 
    CONSTRAINT fk_lap_act FOREIGN KEY(activity_id) REFERENCES activities (id) ON DELETE CASCADE, 
    CONSTRAINT uk_lap UNIQUE (activity_id, lap_index)
)COMMENT='训练分段';

CREATE TABLE activity_sources (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    activity_id BIGINT UNSIGNED NOT NULL, 
    user_id BIGINT UNSIGNED NOT NULL, 
    data_source_id BIGINT UNSIGNED, 
    source_type ENUM('manual','coros_mcp','garmin_mcp') NOT NULL, 
    source_record_id VARCHAR(191) NOT NULL, 
    source_name VARCHAR(64), 
    raw_payload JSON COMMENT '原始记录，只写不改', 
    payload_hash CHAR(64), 
    started_at DATETIME NOT NULL, 
    fetched_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    CONSTRAINT pk_activity_sources PRIMARY KEY (id), 
    CONSTRAINT fk_src_act FOREIGN KEY(activity_id) REFERENCES activities (id) ON DELETE CASCADE, 
    CONSTRAINT fk_src_ds FOREIGN KEY(data_source_id) REFERENCES data_sources (id) ON DELETE SET NULL, 
    CONSTRAINT uk_src UNIQUE (user_id, source_type, source_record_id)
)COMMENT='来源记录：一次训练可对多来源';

CREATE INDEX idx_src_activity ON activity_sources (activity_id);

CREATE INDEX idx_src_ds ON activity_sources (data_source_id);

CREATE TABLE activity_streams (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    activity_id BIGINT UNSIGNED NOT NULL, 
    stream_type ENUM('gps','pace','hr','elev','cadence') NOT NULL, 
    sample_index INTEGER UNSIGNED NOT NULL, 
    t_offset_s INTEGER UNSIGNED, 
    value DECIMAL(10, 3), 
    lat DECIMAL(9, 6), 
    lon DECIMAL(9, 6), 
    altitude_m DECIMAL(8, 2), 
    CONSTRAINT pk_activity_streams PRIMARY KEY (id), 
    CONSTRAINT fk_stream_act FOREIGN KEY(activity_id) REFERENCES activities (id) ON DELETE CASCADE, 
    CONSTRAINT uk_stream UNIQUE (activity_id, stream_type, sample_index)
)COMMENT='采样序列；返回时按需抽稀';

CREATE INDEX idx_stream_type ON activity_streams (activity_id, stream_type);

CREATE TABLE agent_messages (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    conversation_id BIGINT UNSIGNED NOT NULL, 
    `role` ENUM('user','assistant','system','tool') NOT NULL, 
    content MEDIUMTEXT, 
    structured_json JSON COMMENT '表格/图表/指标卡的载荷', 
    meta_json JSON COMMENT '数据范围、记录数、口径、模拟标识', 
    token_count INTEGER, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    CONSTRAINT pk_agent_messages PRIMARY KEY (id), 
    CONSTRAINT fk_msg_conv FOREIGN KEY(conversation_id) REFERENCES agent_conversations (id) ON DELETE CASCADE
)COMMENT='Agent 消息';

CREATE INDEX idx_msg_conv ON agent_messages (conversation_id, created_at);

CREATE TABLE sync_jobs (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    data_source_id BIGINT UNSIGNED NOT NULL, 
    trigger_type ENUM('manual','agent','scheduled','manual_import') NOT NULL, 
    status ENUM('pending','running','succeeded','partial','failed','cancelled') NOT NULL DEFAULT 'pending', 
    requested_since DATETIME, 
    requested_until DATETIME, 
    checkpoint JSON COMMENT '游标+水位，用于续跑', 
    fetched INTEGER NOT NULL DEFAULT 0, 
    created_count INTEGER NOT NULL DEFAULT 0, 
    updated_count INTEGER NOT NULL DEFAULT 0, 
    merged_count INTEGER NOT NULL DEFAULT 0, 
    skipped_duplicate INTEGER NOT NULL DEFAULT 0, 
    skipped_invalid INTEGER NOT NULL DEFAULT 0, 
    failed_records INTEGER NOT NULL DEFAULT 0, 
    pages INTEGER NOT NULL DEFAULT 0, 
    duration_ms INTEGER, 
    error_code VARCHAR(64), 
    error_message VARCHAR(512), 
    started_at DATETIME, 
    finished_at DATETIME, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    CONSTRAINT pk_sync_jobs PRIMARY KEY (id), 
    CONSTRAINT fk_job_ds FOREIGN KEY(data_source_id) REFERENCES data_sources (id) ON DELETE CASCADE
)COMMENT='同步任务状态与统计';

CREATE INDEX idx_job_ds ON sync_jobs (data_source_id, created_at);

CREATE INDEX idx_job_user ON sync_jobs (user_id, created_at);

CREATE TABLE agent_tool_calls (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    message_id BIGINT UNSIGNED NOT NULL, 
    tool_name VARCHAR(64) NOT NULL, 
    args_json JSON COMMENT '脱敏', 
    result_summary JSON, 
    result_refs JSON COMMENT '涉及的 activity_id 列表', 
    status ENUM('ok','error','timeout') NOT NULL, 
    error_code VARCHAR(64), 
    duration_ms INTEGER, 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    CONSTRAINT pk_agent_tool_calls PRIMARY KEY (id), 
    CONSTRAINT fk_tool_msg FOREIGN KEY(message_id) REFERENCES agent_messages (id) ON DELETE CASCADE
)COMMENT='工具调用审计';

CREATE INDEX idx_tool_msg ON agent_tool_calls (message_id, created_at);

CREATE TABLE sync_events (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    sync_job_id BIGINT UNSIGNED NOT NULL, 
    level ENUM('info','warning','error') NOT NULL DEFAULT 'info', 
    event_type VARCHAR(32) NOT NULL COMMENT 'connect/discover/page/normalize/dedup/insert/retry/resumed/error', 
    code VARCHAR(64), 
    message VARCHAR(512) NOT NULL, 
    record_ref VARCHAR(191), 
    payload JSON COMMENT '已脱敏', 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    CONSTRAINT pk_sync_events PRIMARY KEY (id), 
    CONSTRAINT fk_evt_job FOREIGN KEY(sync_job_id) REFERENCES sync_jobs (id) ON DELETE CASCADE
)COMMENT='同步日志明细（已脱敏）';

CREATE INDEX idx_evt_job ON sync_events (sync_job_id, created_at);

INSERT INTO alembic_version (version_num) VALUES ('32787f496365');

-- Running upgrade 32787f496365 -> 0002_file_user_fk

ALTER TABLE imported_files ADD CONSTRAINT fk_file_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE;

UPDATE alembic_version SET version_num='0002_file_user_fk' WHERE alembic_version.version_num = '32787f496365';

-- Running upgrade 0002_file_user_fk -> 0003_phase1_core_schema

ALTER TABLE activities ADD COLUMN display_source VARCHAR(16) COMMENT '由主来源派生的展示来源；唯一真相在 activity_sources.is_primary';

ALTER TABLE activities ADD COLUMN merge_status VARCHAR(16) NOT NULL COMMENT 'single/linked/conflict' DEFAULT 'single';

ALTER TABLE activity_sources ADD COLUMN match_confidence DECIMAL(3, 2) COMMENT '跨源匹配置信度（0–1）；同源恒 NULL';

ALTER TABLE activity_sources ADD COLUMN match_method VARCHAR(16) COMMENT 'fingerprint/time_distance/manual';

ALTER TABLE activity_sources ADD COLUMN is_primary TINYINT(1) NOT NULL COMMENT '每活动至多 1 条主来源；唯一性由部分唯一索引兜底' DEFAULT 0;

ALTER TABLE activity_sources ADD COLUMN match_status VARCHAR(16) NOT NULL COMMENT 'single/auto/confirmed/rejected/ambiguous' DEFAULT 'single';

CREATE TABLE metric_definitions (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    metric_code VARCHAR(48) NOT NULL, 
    name VARCHAR(64) NOT NULL COMMENT 'M1：展示名，NOT NULL', 
    algorithm_version VARCHAR(32) NOT NULL COMMENT 'M4：与 metric_code 组成唯一键', 
    formula_ref VARCHAR(128) COMMENT 'M2：公式文档锚点，如 docs/02 §9', 
    inputs_json JSON COMMENT 'M4：输入声明；MySQL JSON 列不设 DEFAULT', 
    unit VARCHAR(16) COMMENT 'M4：口径单位，可空', 
    status VARCHAR(16) NOT NULL DEFAULT 'active', 
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    notes TEXT COMMENT 'M3：自由备注', 
    CONSTRAINT pk_metric_definitions PRIMARY KEY (id), 
    CONSTRAINT uk_metric_def UNIQUE (metric_code, algorithm_version)
)COMMENT='指标定义与算法版本注册表；deprecated 只标记不删除';

CREATE TABLE vendor_metrics (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    source_type VARCHAR(16) NOT NULL COMMENT 'garmin_mcp/coros_mcp，取值校验在 Service 层，不用数据库枚举', 
    data_source_id BIGINT UNSIGNED COMMENT '具体实例（多账号/多部署时可区分）', 
    metric_code VARCHAR(48) NOT NULL COMMENT '标准化标识，如 hrv.nightly_rmssd', 
    source_metric_name VARCHAR(64) COMMENT '厂商原名', 
    granularity VARCHAR(16) NOT NULL COMMENT 'instant/daily/period/series；series 语义仍未定义（T05b v2 §9）', 
    measured_at DATETIME COMMENT 'UTC，秒精度', 
    local_date DATE COMMENT '归属本地日期', 
    period_start DATETIME, 
    period_end DATETIME COMMENT 'D-6：普通可空 DATETIME，参与身份字段，不是生成列', 
    value_num DECIMAL(14, 3), 
    value_text VARCHAR(128) COMMENT '枚举/状态文本', 
    unit VARCHAR(16) COMMENT 'ms、score、s、bpm、pct 等', 
    algorithm_name VARCHAR(64) COMMENT '厂商算法名', 
    algorithm_version VARCHAR(32) COMMENT '取不到即 NULL，禁止伪造', 
    raw_ref JSON COMMENT '精简引用（工具名 + 记录键 + raw_sha256），不存整包原文', 
    payload_hash CHAR(64) COMMENT '幂等/变更判定', 
    fetched_at DATETIME NOT NULL COMMENT '抓取时间，由写入路径显式赋值', 
    idem_key CHAR(64) NOT NULL COMMENT 'T05b v2：SHA-256 小写十六进制，身份字段 8 项顺序见契约 §2', 
    idem_key_version SMALLINT NOT NULL DEFAULT 1, 
    CONSTRAINT pk_vendor_metrics PRIMARY KEY (id), 
    CONSTRAINT uk_vendor_metric_idem UNIQUE (user_id, idem_key), 
    CONSTRAINT ck_vendor_metrics_ck_vendor_selector CHECK (measured_at IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL), 
    CONSTRAINT fk_vm_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
    CONSTRAINT fk_vm_ds FOREIGN KEY(data_source_id) REFERENCES data_sources (id) ON DELETE SET NULL
)COMMENT='厂商原生指标（长表）；任何聚合必须 GROUP BY source_type';

CREATE INDEX idx_vm_user_code_time ON vendor_metrics (user_id, metric_code, measured_at);

CREATE INDEX idx_vm_user_source_date ON vendor_metrics (user_id, source_type, local_date);

CREATE TABLE computed_metrics (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    metric_code VARCHAR(48) NOT NULL, 
    granularity VARCHAR(16) NOT NULL COMMENT 'activity/daily/period', 
    activity_id BIGINT UNSIGNED COMMENT 'D-7：仅物理 DELETE 触发 CASCADE，软删/恢复不影响本行', 
    local_date DATE, 
    period_start DATETIME, 
    period_end DATETIME COMMENT 'D-6：普通可空 DATETIME，参与身份字段，不是生成列', 
    value_num DECIMAL(14, 3), 
    value_text VARCHAR(128), 
    unit VARCHAR(16), 
    algorithm_id BIGINT UNSIGNED NOT NULL COMMENT '必须指向已注册算法；deprecated 定义不删除，故用 RESTRICT', 
    params_json JSON COMMENT '计算参数快照，如 k/hr_max', 
    input_range JSON COMMENT '输入范围：活动数/时间窗/来源集合', 
    coverage DECIMAL(5, 2) COMMENT '数据覆盖率', 
    status VARCHAR(16) NOT NULL COMMENT 'ok/insufficient_data/stale；取值校验在 Service 层', 
    computed_at DATETIME NOT NULL COMMENT '计算时间，由写入路径显式赋值', 
    idem_key CHAR(64) NOT NULL COMMENT 'T05b v2：身份字段 8 项顺序见契约 §3（含 activity_id/algorithm_id）', 
    idem_key_version SMALLINT NOT NULL DEFAULT 1, 
    CONSTRAINT pk_computed_metrics PRIMARY KEY (id), 
    CONSTRAINT uk_computed_metric_idem UNIQUE (user_id, idem_key), 
    CONSTRAINT ck_computed_metrics_ck_computed_selector CHECK (activity_id IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL), 
    CONSTRAINT fk_cm_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
    CONSTRAINT fk_cm_activity FOREIGN KEY(activity_id) REFERENCES activities (id) ON DELETE CASCADE, 
    CONSTRAINT fk_cm_algorithm FOREIGN KEY(algorithm_id) REFERENCES metric_definitions (id) ON DELETE RESTRICT
)COMMENT='自算指标；算法版本升级→新 algorithm_id 行并存，旧行保留';

CREATE TABLE daily_health (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
    user_id BIGINT UNSIGNED NOT NULL, 
    source_type VARCHAR(16) NOT NULL COMMENT '按来源隔离，禁止跨源合并', 
    local_date DATE NOT NULL COMMENT '身份字段，NOT NULL', 
    resting_hr SMALLINT, 
    hrv_rmssd_ms DECIMAL(6, 2), 
    hrv_status VARCHAR(16) COMMENT 'H8：Garmin 四态 balanced/unbalanced/low/no_status；COROS 不映射到 Garmin 四态', 
    sleep_total_s INTEGER COMMENT 'H1：仅主睡眠实际睡眠时长，不含清醒、不含小睡', 
    sleep_score SMALLINT, 
    sleep_deep_s INTEGER, 
    sleep_shallow_s INTEGER COMMENT 'H2：浅睡命名采用 sleep_shallow_s', 
    sleep_rem_s INTEGER, 
    sleep_awake_s INTEGER COMMENT 'H1：清醒时间独立字段', 
    sleep_efficiency DECIMAL(5, 2) COMMENT 'H3：只存厂商直供可靠值，Phase 1 不自算', 
    respiration_brpm DECIMAL(4, 1) COMMENT 'H4：单位 次/分钟', 
    spo2_pct DECIMAL(4, 1), 
    stress_avg SMALLINT, 
    training_readiness SMALLINT, 
    recovery_time_s INTEGER COMMENT 'H6：库内秒，前端转小时；Garmin 小时由适配器换算，COROS 单位未验证前不写入', 
    source_metric_ref JSON COMMENT '来源指标引用（精简，不含整包原文）', 
    built_from JSON COMMENT 'H7：构建来源版本戳；内部结构留 T09', 
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, 
    CONSTRAINT pk_daily_health PRIMARY KEY (id), 
    CONSTRAINT uk_daily UNIQUE (user_id, source_type, local_date), 
    CONSTRAINT fk_dh_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
)COMMENT='日粒度健康读优化投影，可由 vendor_metrics 重建';

UPDATE activity_sources SET is_primary = 0;

UPDATE activity_sources
        SET is_primary = 1
        WHERE id IN (
            SELECT primary_id
            FROM (
                SELECT g.activity_id, g.primary_id
                FROM (
                    SELECT activity_id,
                           CASE source_type WHEN 'manual' THEN 0 WHEN 'garmin_mcp' THEN 1 WHEN 'coros_mcp' THEN 2 ELSE 3 END AS prio,
                           MIN(id) AS primary_id
                    FROM activity_sources
                    GROUP BY activity_id, prio
                ) AS g
                JOIN (
                    SELECT activity_id,
                           MIN(CASE source_type WHEN 'manual' THEN 0 WHEN 'garmin_mcp' THEN 1 WHEN 'coros_mcp' THEN 2 ELSE 3 END) AS min_prio
                    FROM activity_sources
                    GROUP BY activity_id
                ) AS m
                  ON m.activity_id = g.activity_id AND g.prio = m.min_prio
            ) AS picked
        );

UPDATE activities
        SET display_source = (
            SELECT s.source_type
            FROM activity_sources AS s
            WHERE s.activity_id = activities.id AND s.is_primary = 1
        )
        WHERE EXISTS (
            SELECT 1
            FROM activity_sources AS s
            WHERE s.activity_id = activities.id AND s.is_primary = 1
        );

UPDATE activities SET merge_status = 'single';

UPDATE alembic_version SET version_num='0003_phase1_core_schema' WHERE alembic_version.version_num = '0002_file_user_fk';

