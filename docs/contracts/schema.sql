-- RunnerData 数据契约（schema.sql）· v1.5
-- 角色：字段、约束、索引的唯一事实源。文档说明“为什么”，本文件锁“是什么”。
-- 规则：任何模型变更必须先改本文件，再写 Alembic 迁移，二者必须一致（CI 校验）。
-- 引擎：MySQL 8.0 / utf8mb4_0900_ai_ci / InnoDB

SET NAMES utf8mb4;

-- ---------- 用户与画像 ----------
CREATE TABLE users (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  username      VARCHAR(64)  NOT NULL,
  email         VARCHAR(128) NULL,
  password_hash VARCHAR(255) NULL COMMENT 'MVP 单用户可为空；多用户启用时必填',
  is_active     TINYINT(1)   NOT NULL DEFAULT 1,
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_users_username (username),
  UNIQUE KEY uk_users_email (email)
) ENGINE=InnoDB COMMENT='用户主体；MVP 单用户但全链路带 user_id';

CREATE TABLE user_profiles (
  user_id            BIGINT UNSIGNED NOT NULL,
  display_name       VARCHAR(64)  NULL,
  weight_kg          DECIMAL(5,2) NULL,
  height_cm          SMALLINT     NULL,
  birth_year         SMALLINT     NULL,
  hr_max             SMALLINT     NULL COMMENT '最大心率，用于区间计算',
  hr_rest            SMALLINT     NULL COMMENT '静息心率',
  hr_lthr            SMALLINT     NULL COMMENT '乳酸阈心率；hr_zone_model=lthr 时必需',
  timezone           VARCHAR(64)  NOT NULL DEFAULT 'Asia/Shanghai' COMMENT 'IANA 时区标识，用于自然日/周统计与展示',
  hr_zone_model      ENUM('percent_max','karvonen','lthr','manual') NOT NULL DEFAULT 'percent_max',
  hr_zones_json      JSON         NULL COMMENT '五区上下界，手动或按模型生成后固化',
  preferred_units    ENUM('metric','imperial') NOT NULL DEFAULT 'metric',
  week_start         TINYINT      NOT NULL DEFAULT 1 COMMENT '1=周一',
  exclude_simulated  TINYINT(1)   NOT NULL DEFAULT 1 COMMENT '统计默认排除模拟数据',
  custom_activity_types JSON      NULL COMMENT '用户自定义训练类型映射',
  created_at         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at         DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id),
  CONSTRAINT fk_profiles_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='生理基线：心率分析的前置条件';

CREATE TABLE user_settings (
  user_id          BIGINT UNSIGNED NOT NULL,
  preferences_json JSON         NULL COMMENT '非敏感界面与分析偏好',
  llm_base_url     VARCHAR(512) NULL,
  llm_model        VARCHAR(128) NULL,
  llm_api_key_enc  VARBINARY(2048) NULL COMMENT 'LLM API Key 加密存储，禁止明文',
  llm_temperature  DECIMAL(3,2) NULL,
  llm_max_tokens   INT          NULL,
  created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    agent_currency_json JSON NULL,
  PRIMARY KEY (user_id),
  CONSTRAINT fk_settings_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='用户界面、分析与大模型设置';

-- ---------- 训练记录 ----------
CREATE TABLE activities (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id           BIGINT UNSIGNED NOT NULL,
  activity_type     VARCHAR(32)    NOT NULL COMMENT '内部枚举，来源映射后写入',
  started_at        DATETIME       NOT NULL COMMENT 'UTC',
  tz_offset_min     SMALLINT       NOT NULL DEFAULT 0,
  duration_s        INT UNSIGNED   NOT NULL,
  moving_duration_s INT UNSIGNED   NULL,
  distance_m        DECIMAL(12,2)  NOT NULL,
  avg_pace_s_per_km DECIMAL(8,2)   NULL COMMENT '派生：duration/distance',
  best_pace_s_per_km DECIMAL(8,2)  NULL,
  avg_hr            SMALLINT       NULL,
  max_hr            SMALLINT       NULL,
  elevation_gain_m  DECIMAL(8,2)   NULL,
  elevation_loss_m  DECIMAL(8,2)   NULL,
  calories          INT            NULL,
  title             VARCHAR(128)   NULL,
  note              TEXT           NULL,
  is_simulated      TINYINT(1)     NOT NULL DEFAULT 0,
  is_manual_edited  TINYINT(1)     NOT NULL DEFAULT 0,
  manual_override_fields JSON      NULL COMMENT '被用户覆盖的字段名数组，自动同步不覆盖',
  raw_extras        JSON           NULL COMMENT '平台独有字段',
  display_source    VARCHAR(16)    NULL COMMENT '由主来源派生的展示来源；唯一真相在 activity_sources.is_primary',
  merge_status      VARCHAR(16)    NOT NULL DEFAULT 'single' COMMENT 'single/linked/conflict',
  deleted_at        DATETIME       NULL,
  created_at        DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at        DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_act_user_time (user_id, started_at),
  KEY idx_act_user_type_time (user_id, activity_type, started_at),
  KEY idx_act_user_sim (user_id, is_simulated, started_at),
  CONSTRAINT fk_act_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='统一训练记录（去重合并后）';

CREATE TABLE activity_sources (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  activity_id      BIGINT UNSIGNED NOT NULL,
  user_id          BIGINT UNSIGNED NOT NULL,
  data_source_id   BIGINT UNSIGNED NULL COMMENT '手动导入可为空',
  source_type      ENUM('manual','coros_mcp','garmin_mcp') NOT NULL,
  source_record_id VARCHAR(191)    NOT NULL,
  source_name      VARCHAR(64)     NULL,
  raw_payload      JSON            NULL COMMENT '原始记录，只写不改',
  payload_hash     CHAR(64)        NULL,
  match_confidence DECIMAL(3,2)    NULL COMMENT '跨源匹配置信度（0–1）；同源恒 NULL',
  match_method     VARCHAR(16)     NULL COMMENT 'fingerprint/time_distance/manual',
  is_primary       TINYINT(1)      NOT NULL DEFAULT 0 COMMENT '每活动至多 1 条主来源；唯一性由部分唯一索引兜底',
  match_status     VARCHAR(16)     NOT NULL DEFAULT 'single' COMMENT 'single/auto/confirmed/rejected/ambiguous',
  started_at       DATETIME        NOT NULL,
  fetched_at       DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  created_at       DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_src (user_id, source_type, source_record_id),
  KEY idx_src_activity (activity_id),
  KEY idx_src_ds (data_source_id),
  CONSTRAINT fk_src_act FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='来源记录：一次训练可对多来源';

CREATE TABLE activity_laps (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  activity_id BIGINT UNSIGNED NOT NULL,
  lap_index   SMALLINT        NOT NULL,
  distance_m  DECIMAL(12,2)   NOT NULL,
  duration_s  INT UNSIGNED    NOT NULL,
  avg_pace_s_per_km DECIMAL(8,2) NULL,
  avg_hr      SMALLINT        NULL,
  max_hr      SMALLINT        NULL,
  elevation_gain_m DECIMAL(8,2) NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_lap (activity_id, lap_index),
  CONSTRAINT fk_lap_act FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE activity_streams (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  activity_id BIGINT UNSIGNED NOT NULL,
  stream_type ENUM('gps','pace','hr','elev','cadence') NOT NULL,
  sample_index INT UNSIGNED   NOT NULL,
  t_offset_s  INT UNSIGNED    NULL,
  value       DECIMAL(10,3)   NULL,
  lat         DECIMAL(9,6)    NULL,
  lon         DECIMAL(9,6)    NULL,
  altitude_m  DECIMAL(8,2)    NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_stream (activity_id, stream_type, sample_index),
  KEY idx_stream_type (activity_id, stream_type),
  CONSTRAINT fk_stream_act FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='采样序列；返回时按需抽稀';

-- ---------- 数据源与同步 ----------
CREATE TABLE data_sources (
  id                 BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id            BIGINT UNSIGNED NOT NULL,
  source_type        ENUM('manual','coros_mcp','garmin_mcp') NOT NULL,
  name               VARCHAR(64)     NOT NULL,
  implementation     VARCHAR(64)     NULL COMMENT '同一平台的不同 MCP 实现标识',
  config_json        JSON            NULL COMMENT '地址/协议/非敏感参数',
  credentials_enc    VARBINARY(2048) NULL COMMENT 'AES-GCM 密文，禁止明文',
  status             ENUM('unconfigured','configured','connecting','connected','syncing','sync_failed','reauthorization_required','disabled')
                     NOT NULL DEFAULT 'unconfigured',
  is_enabled         TINYINT(1)      NOT NULL DEFAULT 0,
  schedule_enabled   TINYINT(1)      NOT NULL DEFAULT 0 COMMENT '定时同步，默认关闭',
  schedule_cron      VARCHAR(64)     NULL,
  incremental_supported TINYINT(1)   NULL,
  last_connected_at  DATETIME        NULL,
  last_synced_at     DATETIME        NULL,
  last_sync_result   VARCHAR(255)    NULL,
  watermark_at       DATETIME        NULL COMMENT '增量水位：最后一条记录时间',
  created_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at         DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_ds (user_id, source_type, name),
  CONSTRAINT fk_ds_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB;

ALTER TABLE activity_sources
  ADD CONSTRAINT fk_src_ds FOREIGN KEY (data_source_id) REFERENCES data_sources(id) ON DELETE SET NULL;

CREATE TABLE sync_jobs (
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id        BIGINT UNSIGNED NOT NULL,
  data_source_id BIGINT UNSIGNED NOT NULL,
  trigger_type   ENUM('manual','agent','scheduled','manual_import') NOT NULL,
  status         ENUM('pending','running','succeeded','partial','failed','cancelled') NOT NULL DEFAULT 'pending',
  requested_since DATETIME NULL,
  requested_until DATETIME NULL,
  checkpoint     JSON     NULL COMMENT '游标+水位，用于续跑',
  fetched        INT NOT NULL DEFAULT 0,
  created_count  INT NOT NULL DEFAULT 0,
  updated_count  INT NOT NULL DEFAULT 0,
  merged_count   INT NOT NULL DEFAULT 0,
  skipped_duplicate INT NOT NULL DEFAULT 0,
  skipped_invalid   INT NOT NULL DEFAULT 0,
  failed_records    INT NOT NULL DEFAULT 0,
  pages          INT NOT NULL DEFAULT 0,
  duration_ms    INT NULL,
  error_code     VARCHAR(64)  NULL,
  error_message  VARCHAR(512) NULL,
  started_at     DATETIME NULL,
  finished_at    DATETIME NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_job_ds (data_source_id, created_at),
  KEY idx_job_user (user_id, created_at),
  CONSTRAINT fk_job_ds FOREIGN KEY (data_source_id) REFERENCES data_sources(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE sync_events (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  sync_job_id BIGINT UNSIGNED NOT NULL,
  level       ENUM('info','warning','error') NOT NULL DEFAULT 'info',
  event_type  VARCHAR(32) NOT NULL COMMENT 'connect/discover/page/normalize/dedup/insert/retry/resumed/error',
  code        VARCHAR(64) NULL,
  message     VARCHAR(512) NOT NULL,
  record_ref  VARCHAR(191) NULL,
  payload     JSON NULL COMMENT '已脱敏',
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_evt_job (sync_job_id, created_at),
  CONSTRAINT fk_evt_job FOREIGN KEY (sync_job_id) REFERENCES sync_jobs(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE imported_files (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id       BIGINT UNSIGNED NOT NULL,
  sync_job_id   BIGINT UNSIGNED NULL,
  file_name     VARCHAR(255) NOT NULL,
  file_size     BIGINT       NOT NULL,
  file_hash     CHAR(64)     NOT NULL,
  file_format   ENUM('csv','json') NOT NULL,
  mapping_json  JSON         NULL,
  total_rows    INT NULL,
  success_rows  INT NULL,
  failed_rows   INT NULL,
  skipped_rows  INT NULL,
  error_summary JSON NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_file_user (user_id, created_at),
  CONSTRAINT fk_file_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- ---------- 指标层（Phase 1） ----------
CREATE TABLE metric_definitions (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  metric_code       VARCHAR(48)     NOT NULL,
  name              VARCHAR(64)     NOT NULL COMMENT 'M1：展示名，NOT NULL',
  algorithm_version VARCHAR(32)     NOT NULL COMMENT 'M4：与 metric_code 组成唯一键',
  formula_ref       VARCHAR(128)    NULL COMMENT 'M2：公式文档锚点，如 docs/02 §9',
  inputs_json       JSON            NULL COMMENT 'M4：输入声明；MySQL JSON 列不设 DEFAULT',
  unit              VARCHAR(16)     NULL COMMENT 'M4：口径单位，可空',
  status            VARCHAR(16)     NOT NULL DEFAULT 'active',
  created_at        DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  notes             TEXT            NULL COMMENT 'M3：自由备注',
  PRIMARY KEY (id),
  UNIQUE KEY uk_metric_def (metric_code, algorithm_version)
) ENGINE=InnoDB COMMENT='指标定义与算法版本注册表；deprecated 只标记不删除';

CREATE TABLE vendor_metrics (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id           BIGINT UNSIGNED NOT NULL,
  source_type       VARCHAR(16)     NOT NULL COMMENT 'garmin_mcp/coros_mcp，取值校验在 Service 层，不用数据库枚举',
  data_source_id    BIGINT UNSIGNED NULL COMMENT '具体实例（多账号/多部署时可区分）',
  metric_code       VARCHAR(48)     NOT NULL COMMENT '标准化标识，如 hrv.nightly_rmssd',
  source_metric_name VARCHAR(64)    NULL COMMENT '厂商原名',
  granularity       VARCHAR(16)     NOT NULL COMMENT 'instant/daily/period/series；series 语义仍未定义（T05b v2 §9）',
  measured_at       DATETIME        NULL COMMENT 'UTC，秒精度',
  local_date        DATE            NULL COMMENT '归属本地日期',
  period_start      DATETIME        NULL,
  period_end        DATETIME        NULL COMMENT 'D-6：普通可空 DATETIME，参与身份字段，不是生成列',
  value_num         DECIMAL(14,3)   NULL,
  value_text        VARCHAR(128)    NULL COMMENT '枚举/状态文本',
  unit              VARCHAR(16)     NULL COMMENT 'ms、score、s、bpm、pct 等',
  algorithm_name    VARCHAR(64)     NULL COMMENT '厂商算法名',
  algorithm_version VARCHAR(32)     NULL COMMENT '取不到即 NULL，禁止伪造',
  raw_ref           JSON            NULL COMMENT '精简引用（工具名 + 记录键 + raw_sha256），不存整包原文',
  payload_hash      CHAR(64)        NULL COMMENT '幂等/变更判定',
  fetched_at        DATETIME        NOT NULL COMMENT '抓取时间，由写入路径显式赋值',
  idem_key          CHAR(64)        NOT NULL COMMENT 'T05b v2：SHA-256 小写十六进制，身份字段 8 项顺序见契约 §2',
  idem_key_version  SMALLINT        NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE KEY uk_vendor_metric_idem (user_id, idem_key),
  KEY idx_vm_user_code_time (user_id, metric_code, measured_at),
  KEY idx_vm_user_source_date (user_id, source_type, local_date),
  -- CHECK 名为 SQLAlchemy naming_convention（base.py: ck_%(table_name)s_%(constraint_name)s）渲染名；
  -- ORM 声明名 ck_vendor_selector 经约定二次加表名前缀，编译为 ck_vendor_metrics_ck_vendor_selector，表达式不变。
  CONSTRAINT ck_vendor_metrics_ck_vendor_selector CHECK (measured_at IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL),
  CONSTRAINT fk_vm_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_vm_ds FOREIGN KEY (data_source_id) REFERENCES data_sources(id) ON DELETE SET NULL
) ENGINE=InnoDB COMMENT='厂商原生指标（长表）；任何聚合必须 GROUP BY source_type';

CREATE TABLE computed_metrics (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id           BIGINT UNSIGNED NOT NULL,
  metric_code       VARCHAR(48)     NOT NULL,
  granularity       VARCHAR(16)     NOT NULL COMMENT 'activity/daily/period',
  activity_id       BIGINT UNSIGNED NULL COMMENT 'D-7：仅物理 DELETE 触发 CASCADE，软删/恢复不影响本行',
  local_date        DATE            NULL,
  period_start      DATETIME        NULL,
  period_end        DATETIME        NULL COMMENT 'D-6：普通可空 DATETIME，参与身份字段，不是生成列',
  value_num         DECIMAL(14,3)   NULL,
  value_text        VARCHAR(128)    NULL,
  unit              VARCHAR(16)     NULL,
  algorithm_id      BIGINT UNSIGNED NOT NULL COMMENT '必须指向已注册算法；deprecated 定义不删除，故用 RESTRICT',
  params_json       JSON            NULL COMMENT '计算参数快照，如 k/hr_max',
  input_range       JSON            NULL COMMENT '输入范围：活动数/时间窗/来源集合',
  coverage          DECIMAL(5,2)    NULL COMMENT '数据覆盖率',
  status            VARCHAR(16)     NOT NULL COMMENT 'ok/insufficient_data/stale；取值校验在 Service 层',
  computed_at       DATETIME        NOT NULL COMMENT '计算时间，由写入路径显式赋值',
  idem_key          CHAR(64)        NOT NULL COMMENT 'T05b v2：身份字段 8 项顺序见契约 §3（含 activity_id/algorithm_id）',
  idem_key_version  SMALLINT        NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  UNIQUE KEY uk_computed_metric_idem (user_id, idem_key),
  -- CHECK 名为 SQLAlchemy naming_convention（base.py: ck_%(table_name)s_%(constraint_name)s）渲染名；
  -- ORM 声明名 ck_computed_selector 经约定二次加表名前缀，编译为 ck_computed_metrics_ck_computed_selector，表达式不变。
  CONSTRAINT ck_computed_metrics_ck_computed_selector CHECK (activity_id IS NOT NULL OR local_date IS NOT NULL OR period_start IS NOT NULL),
  CONSTRAINT fk_cm_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  CONSTRAINT fk_cm_activity FOREIGN KEY (activity_id) REFERENCES activities(id) ON DELETE CASCADE,
  CONSTRAINT fk_cm_algorithm FOREIGN KEY (algorithm_id) REFERENCES metric_definitions(id) ON DELETE RESTRICT
) ENGINE=InnoDB COMMENT='自算指标；算法版本升级→新 algorithm_id 行并存，旧行保留';

CREATE TABLE daily_health (
  id                BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id           BIGINT UNSIGNED NOT NULL,
  source_type       VARCHAR(16)     NOT NULL COMMENT '按来源隔离，禁止跨源合并',
  local_date        DATE            NOT NULL COMMENT '身份字段，NOT NULL',
  resting_hr        SMALLINT        NULL,
  hrv_rmssd_ms      DECIMAL(6,2)    NULL,
  hrv_status        VARCHAR(16)     NULL COMMENT 'H8：Garmin 四态 balanced/unbalanced/low/no_status；COROS 不映射到 Garmin 四态',
  sleep_total_s     INT             NULL COMMENT 'H1：仅主睡眠实际睡眠时长，不含清醒、不含小睡',
  sleep_score       SMALLINT        NULL,
  sleep_deep_s      INT             NULL,
  sleep_shallow_s   INT             NULL COMMENT 'H2：浅睡命名采用 sleep_shallow_s',
  sleep_rem_s       INT             NULL,
  sleep_awake_s     INT             NULL COMMENT 'H1：清醒时间独立字段',
  sleep_efficiency  DECIMAL(5,2)    NULL COMMENT 'H3：只存厂商直供可靠值，Phase 1 不自算',
  respiration_brpm  DECIMAL(4,1)    NULL COMMENT 'H4：单位 次/分钟',
  spo2_pct          DECIMAL(4,1)    NULL,
  stress_avg        SMALLINT        NULL,
  training_readiness SMALLINT       NULL,
  recovery_time_s   INT             NULL COMMENT 'H6：库内秒，前端转小时；Garmin 小时由适配器换算，COROS 单位未验证前不写入',
  source_metric_ref JSON            NULL COMMENT '来源指标引用（精简，不含整包原文）',
  built_from        JSON            NULL COMMENT 'H7：构建来源版本戳；内部结构留 T09',
  updated_at        DATETIME        NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uk_daily (user_id, source_type, local_date),
  CONSTRAINT fk_dh_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB COMMENT='日粒度健康读优化投影，可由 vendor_metrics 重建';

-- ---------- Agent ----------
CREATE TABLE agent_conversations (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id    BIGINT UNSIGNED NOT NULL,
  title      VARCHAR(128) NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  active_request_key VARCHAR(36) NULL,
  lease_until DATETIME NULL,
  PRIMARY KEY (id),
  KEY idx_conv_user (user_id, updated_at),
  CONSTRAINT fk_conv_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE agent_messages (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  conversation_id BIGINT UNSIGNED NOT NULL,
  role            ENUM('user','assistant','system','tool') NOT NULL,
  content         MEDIUMTEXT NULL,
  structured_json JSON NULL COMMENT '表格/图表/指标卡的载荷',
  meta_json       JSON NULL COMMENT '数据范围、记录数、口径、模拟标识',
  token_count     INT NULL,
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  request_key     VARCHAR(36) NULL,
  state           VARCHAR(16) NULL,
  PRIMARY KEY (id),
  KEY idx_msg_conv (conversation_id, created_at),
  KEY idx_agent_msg_page (conversation_id, id),
  UNIQUE KEY ux_agent_msg_request (conversation_id, request_key, role),
  CONSTRAINT fk_msg_conv FOREIGN KEY (conversation_id) REFERENCES agent_conversations(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE agent_tool_calls (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  message_id   BIGINT UNSIGNED NOT NULL,
  tool_name    VARCHAR(64) NOT NULL,
  args_json    JSON NULL COMMENT '脱敏',
  result_summary JSON NULL,
  result_refs  JSON NULL COMMENT '涉及的 activity_id 列表，用于追溯',
  status       ENUM('ok','error','timeout') NOT NULL,
  error_code   VARCHAR(64) NULL,
  duration_ms  INT NULL,
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  execution_state VARCHAR(16) NULL,
  started_at   DATETIME NULL,
  PRIMARY KEY (id),
  KEY idx_tool_msg (message_id, created_at),
  CONSTRAINT fk_tool_msg FOREIGN KEY (message_id) REFERENCES agent_messages(id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- ---------- Agent C training memory ----------

CREATE TABLE training_profile_facts (
  id                     BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT,
  user_id                BIGINT UNSIGNED  NOT NULL,
  memory_key             VARCHAR(64)      NOT NULL,
  version                INT              NOT NULL,
  status                 VARCHAR(16)      NOT NULL,
  source                 VARCHAR(16)      NOT NULL,
  value_json             JSON             NOT NULL,
  active_slot            SMALLINT         NULL,
  base_version           INT              NULL,
  source_conversation_id BIGINT UNSIGNED  NULL,
  source_message_id      BIGINT UNSIGNED  NULL,
  created_at             DATETIME         NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_at             DATETIME         NULL,
  PRIMARY KEY (id),
  UNIQUE KEY ux_tpf_version (user_id, memory_key, version),
  UNIQUE KEY ux_tpf_active (user_id, memory_key, active_slot),
  KEY idx_tpf_status (user_id, status, id),
  CONSTRAINT fk_tpf_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
  CONSTRAINT fk_tpf_conversation FOREIGN KEY (source_conversation_id) REFERENCES agent_conversations (id) ON DELETE SET NULL,
  CONSTRAINT fk_tpf_message FOREIGN KEY (source_message_id) REFERENCES agent_messages (id) ON DELETE SET NULL,
  CONSTRAINT ck_training_profile_facts_status CHECK (status IN ('proposed', 'confirmed', 'rejected', 'superseded', 'deleted')),
  CONSTRAINT ck_training_profile_facts_source CHECK (source IN ('user', 'device', 'computed', 'agent_inferred')),
  CONSTRAINT ck_training_profile_facts_versions CHECK (
    version >= 1 AND (base_version IS NULL OR (base_version >= 1 AND base_version < version))
  ),
  CONSTRAINT ck_training_profile_facts_active_slot CHECK (
    (status = 'confirmed' AND active_slot IS NOT NULL AND active_slot = 1)
    OR (status <> 'confirmed' AND active_slot IS NULL)
  )
) ENGINE=InnoDB;

CREATE TABLE training_goals (
  id                     BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT,
  user_id                BIGINT UNSIGNED  NOT NULL,
  memory_key             VARCHAR(64)      NOT NULL,
  version                INT              NOT NULL,
  status                 VARCHAR(16)      NOT NULL,
  source                 VARCHAR(16)      NOT NULL,
  value_json             JSON             NOT NULL,
  active_slot            SMALLINT         NULL,
  base_version           INT              NULL,
  source_conversation_id BIGINT UNSIGNED  NULL,
  source_message_id      BIGINT UNSIGNED  NULL,
  created_at             DATETIME         NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_at             DATETIME         NULL,
  PRIMARY KEY (id),
  UNIQUE KEY ux_tg_version (user_id, memory_key, version),
  UNIQUE KEY ux_tg_active (user_id, memory_key, active_slot),
  KEY idx_tg_status (user_id, status, id),
  CONSTRAINT fk_tg_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
  CONSTRAINT fk_tg_conversation FOREIGN KEY (source_conversation_id) REFERENCES agent_conversations (id) ON DELETE SET NULL,
  CONSTRAINT fk_tg_message FOREIGN KEY (source_message_id) REFERENCES agent_messages (id) ON DELETE SET NULL,
  CONSTRAINT ck_training_goals_status CHECK (status IN ('proposed', 'confirmed', 'rejected', 'superseded', 'deleted')),
  CONSTRAINT ck_training_goals_source CHECK (source IN ('user', 'device', 'computed', 'agent_inferred')),
  CONSTRAINT ck_training_goals_versions CHECK (
    version >= 1 AND (base_version IS NULL OR (base_version >= 1 AND base_version < version))
  ),
  CONSTRAINT ck_training_goals_active_slot CHECK (
    (status = 'confirmed' AND active_slot IS NOT NULL AND active_slot = 1)
    OR (status <> 'confirmed' AND active_slot IS NULL)
  )
) ENGINE=InnoDB;

CREATE TABLE training_reviews (
  id                     BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT,
  user_id                BIGINT UNSIGNED  NOT NULL,
  memory_key             VARCHAR(64)      NOT NULL,
  version                INT              NOT NULL,
  status                 VARCHAR(16)      NOT NULL,
  source                 VARCHAR(16)      NOT NULL,
  value_json             JSON             NOT NULL,
  active_slot            SMALLINT         NULL,
  base_version           INT              NULL,
  source_conversation_id BIGINT UNSIGNED  NULL,
  source_message_id      BIGINT UNSIGNED  NULL,
  created_at             DATETIME         NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_at             DATETIME         NULL,
  PRIMARY KEY (id),
  UNIQUE KEY ux_tr_version (user_id, memory_key, version),
  UNIQUE KEY ux_tr_active (user_id, memory_key, active_slot),
  KEY idx_tr_status (user_id, status, id),
  CONSTRAINT fk_tr_user FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
  CONSTRAINT fk_tr_conversation FOREIGN KEY (source_conversation_id) REFERENCES agent_conversations (id) ON DELETE SET NULL,
  CONSTRAINT fk_tr_message FOREIGN KEY (source_message_id) REFERENCES agent_messages (id) ON DELETE SET NULL,
  CONSTRAINT ck_training_reviews_status CHECK (status IN ('proposed', 'confirmed', 'rejected', 'superseded', 'deleted')),
  CONSTRAINT ck_training_reviews_source CHECK (source IN ('user', 'device', 'computed', 'agent_inferred')),
  CONSTRAINT ck_training_reviews_versions CHECK (
    version >= 1 AND (base_version IS NULL OR (base_version >= 1 AND base_version < version))
  ),
  CONSTRAINT ck_training_reviews_active_slot CHECK (
    (status = 'confirmed' AND active_slot IS NOT NULL AND active_slot = 1)
    OR (status <> 'confirmed' AND active_slot IS NULL)
  )
) ENGINE=InnoDB;

-- Agent D training plans and confirmations

CREATE TABLE training_plans (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
  user_id BIGINT UNSIGNED NOT NULL, 
  goal_id BIGINT UNSIGNED, 
  goal_version INTEGER, 
  plan_group_key VARCHAR(36) NOT NULL, 
  version INTEGER NOT NULL, 
  request_key VARCHAR(36) NOT NULL, 
  request_sha256 VARCHAR(64) NOT NULL, 
  title VARCHAR(128) NOT NULL, 
  cycle_phase VARCHAR(16), 
  status VARCHAR(16) NOT NULL, 
  start_date DATE NOT NULL, 
  end_date DATE NOT NULL, 
  created_at DATETIME NOT NULL, 
  confirmed_at DATETIME, 
  activated_at DATETIME, 
  PRIMARY KEY (id), 
  CONSTRAINT ck_training_plans_status CHECK (status IN ('draft','confirmed','active','completed','archived','superseded')), 
  CONSTRAINT ck_training_plans_range CHECK (start_date <= end_date AND version > 0), 
  CONSTRAINT fk_tp_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
  CONSTRAINT fk_tp_goal FOREIGN KEY(goal_id) REFERENCES training_goals (id) ON DELETE SET NULL,
  UNIQUE KEY ux_tp_owner_id (user_id, id),
  UNIQUE KEY ux_tp_request (user_id, request_key),
  UNIQUE KEY ux_tp_version (user_id, plan_group_key, version)
) ENGINE=InnoDB;

CREATE TABLE training_plan_weeks (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
  user_id BIGINT UNSIGNED NOT NULL, 
  plan_id BIGINT UNSIGNED NOT NULL, 
  week_index INTEGER NOT NULL, 
  week_start DATE NOT NULL, 
  week_end DATE NOT NULL, 
  volume_target_m INTEGER, 
  focus VARCHAR(128), 
  PRIMARY KEY (id), 
  CONSTRAINT fk_tpw_plan FOREIGN KEY(user_id, plan_id) REFERENCES training_plans (user_id, id) ON DELETE CASCADE, 
  CONSTRAINT ck_training_plan_weeks_range CHECK (week_start <= week_end AND week_index > 0),
  UNIQUE KEY ux_tpw_index (user_id, plan_id, week_index),
  UNIQUE KEY ux_tpw_owner_id (user_id, id)
) ENGINE=InnoDB;

CREATE TABLE training_plan_sessions (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
  user_id BIGINT UNSIGNED NOT NULL, 
  week_id BIGINT UNSIGNED NOT NULL, 
  session_index INTEGER NOT NULL, 
  session_date DATE NOT NULL, 
  session_type VARCHAR(32) NOT NULL, 
  target_distance_m INTEGER, 
  target_duration_s INTEGER, 
  target_pace_s_per_km INTEGER, 
  target_hr_zone VARCHAR(8), 
  content VARCHAR(512), 
  matched_activity_id BIGINT UNSIGNED, 
  match_evidence JSON, 
  match_revision INTEGER NOT NULL DEFAULT 0, 
  PRIMARY KEY (id), 
  CONSTRAINT fk_tps_week FOREIGN KEY(user_id, week_id) REFERENCES training_plan_weeks (user_id, id) ON DELETE CASCADE, 
  CONSTRAINT ck_training_plan_sessions_index CHECK (session_index > 0), 
  CONSTRAINT fk_tps_matched_activity FOREIGN KEY(matched_activity_id) REFERENCES activities (id) ON DELETE SET NULL,
  UNIQUE KEY ux_tps_activity (matched_activity_id),
  UNIQUE KEY ux_tps_index (user_id, week_id, session_index)
) ENGINE=InnoDB;

CREATE TABLE agent_action_confirmations (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
  user_id BIGINT UNSIGNED NOT NULL, 
  token_sha256 VARCHAR(64) NOT NULL, 
  action VARCHAR(16) NOT NULL, 
  payload_sha256 VARCHAR(64) NOT NULL, 
  expected_version INTEGER, 
  expires_at DATETIME NOT NULL, 
  consumed_at DATETIME, 
  result_plan_id BIGINT UNSIGNED, 
  PRIMARY KEY (id), 
  CONSTRAINT fk_aac_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
  CONSTRAINT fk_aac_result FOREIGN KEY(result_plan_id) REFERENCES training_plans (id) ON DELETE SET NULL,
  KEY idx_aac_expiry (expires_at),
  UNIQUE KEY ux_aac_digest (user_id, token_sha256)
) ENGINE=InnoDB;

CREATE TABLE agent_action_events (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
  user_id BIGINT UNSIGNED NOT NULL, 
  plan_id BIGINT UNSIGNED NOT NULL, 
  confirmation_id BIGINT UNSIGNED NOT NULL, 
  action VARCHAR(16) NOT NULL, 
  from_status VARCHAR(16), 
  to_status VARCHAR(16) NOT NULL, 
  details_json JSON, 
  created_at DATETIME NOT NULL, 
  PRIMARY KEY (id), 
  CONSTRAINT fk_aae_user FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
  CONSTRAINT fk_aae_plan FOREIGN KEY(plan_id) REFERENCES training_plans (id) ON DELETE CASCADE, 
  CONSTRAINT fk_aae_confirmation FOREIGN KEY(confirmation_id) REFERENCES agent_action_confirmations (id) ON DELETE CASCADE,
  UNIQUE KEY ux_aae_confirmation (confirmation_id)
) ENGINE=InnoDB;

-- Agent E ledger and budget counters. Monetary integers are in 10^-8 currency units.

CREATE TABLE agent_budget_counters (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
	user_id BIGINT UNSIGNED NOT NULL, 
	period_type VARCHAR(8) NOT NULL, 
	period_key VARCHAR(10) NOT NULL, 
	limit_units BIGINT NOT NULL, 
	reserved_units BIGINT NOT NULL, 
	spent_units BIGINT NOT NULL, 
	updated_at DATETIME NOT NULL, 
    budget_currency VARCHAR(3) NOT NULL DEFAULT 'CNY',
	PRIMARY KEY (id), 
	CONSTRAINT ck_agent_budget_counters_period CHECK (period_type IN ('day', 'month')), 
	CONSTRAINT ck_agent_budget_counters_amounts CHECK (limit_units > 0 AND reserved_units >= 0 AND spent_units >= 0), 
	CONSTRAINT fk_agent_budget_counters_user_id FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE,
    UNIQUE KEY uk_budget_counter (user_id, period_type, period_key)
) ENGINE=InnoDB;

CREATE TABLE agent_usage (
	id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT, 
	user_id BIGINT UNSIGNED NOT NULL, 
	run_id VARCHAR(36) NOT NULL, 
	attempt_no INTEGER NOT NULL, 
	conversation_id BIGINT UNSIGNED, 
	message_id BIGINT UNSIGNED, 
	purpose VARCHAR(16) NOT NULL, 
	provider VARCHAR(32) NOT NULL, 
	model VARCHAR(128) NOT NULL, 
	response_model VARCHAR(128), 
	price_version VARCHAR(32), 
	currency VARCHAR(3), 
	prompt_price_units BIGINT, 
	completion_price_units BIGINT, 
	cached_price_units BIGINT, 
	fx_rate_units BIGINT, 
	prompt_bound INTEGER, 
	completion_bound INTEGER, 
	prompt_tokens INTEGER, 
	completion_tokens INTEGER, 
	cached_tokens INTEGER, 
	reasoning_tokens INTEGER, 
	total_tokens INTEGER, 
	reserved_units BIGINT NOT NULL, 
	cost_units BIGINT NOT NULL, 
	cost_original_units BIGINT NOT NULL, 
	estimated BOOL NOT NULL, 
	status VARCHAR(24) NOT NULL, 
	error_code VARCHAR(32), 
	latency_ms INTEGER, 
	budget_day DATE NOT NULL, 
	created_at DATETIME NOT NULL, 
	settled_at DATETIME,
    model_profile_id BIGINT UNSIGNED NULL,
    agent_key VARCHAR(32) NULL,
    task_key VARCHAR(32) NULL,
    route_scope VARCHAR(8) NULL,
    pricing_snapshot_json JSON NULL, 
    budget_currency VARCHAR(3) NOT NULL DEFAULT 'CNY',
    display_currency VARCHAR(3) NULL,
    cost_display_units BIGINT NULL,
	PRIMARY KEY (id), 
	CONSTRAINT ck_agent_usage_status CHECK (status IN ('reserved','success','failed','timeout','cancelled','unknown','budget_rejected','price_unavailable','abandoned')), 
	CONSTRAINT ck_agent_usage_amounts CHECK (reserved_units >= 0 AND cost_units >= 0 AND cost_original_units >= 0), 
	CONSTRAINT fk_agent_usage_user_id FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
	CONSTRAINT fk_agent_usage_conversation_id FOREIGN KEY(conversation_id) REFERENCES agent_conversations (id) ON DELETE SET NULL, 
	CONSTRAINT fk_agent_usage_message_id FOREIGN KEY(message_id) REFERENCES agent_messages (id) ON DELETE SET NULL,
    KEY ix_usage_model (user_id, provider, model, budget_day),
    KEY ix_usage_recovery (status, created_at, id),
    KEY ix_usage_retention (created_at, id),
    KEY ix_usage_user_created (user_id, created_at),
    KEY ix_usage_user_day (user_id, budget_day),
    UNIQUE KEY uk_usage_attempt (user_id, run_id, attempt_no),
    KEY ix_usage_profile_day (user_id, model_profile_id, budget_day),
    KEY ix_usage_task_day (user_id, agent_key, task_key, budget_day),
    KEY fk_agent_usage_message_id (message_id),
    KEY fk_agent_usage_conversation_id (conversation_id)
) ENGINE=InnoDB;

-- 模型配置与显式分配（0009）
CREATE TABLE model_profiles (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    user_id BIGINT UNSIGNED NOT NULL,
    name VARCHAR(64) NOT NULL,
    provider_key VARCHAR(32) NOT NULL,
    base_url VARCHAR(512) NULL,
    model VARCHAR(128) NULL,
    api_key_enc VARBINARY(2048) NULL,
    temperature DECIMAL(3,2) NULL,
    max_tokens INT NULL,
    enabled BOOL NOT NULL DEFAULT 1,
    legacy_imported BOOL NOT NULL DEFAULT 0,
    revision INT NOT NULL DEFAULT 1,
    connection_status VARCHAR(32) NULL,
    tested_at DATETIME NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uk_model_profile_name (user_id, name),
    UNIQUE KEY uk_model_profile_owner_id (user_id, id),
    CONSTRAINT fk_model_profile_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE model_routes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    user_id BIGINT UNSIGNED NOT NULL,
    scope VARCHAR(8) NOT NULL,
    agent_key VARCHAR(32) NOT NULL,
    task_key VARCHAR(32) NOT NULL,
    profile_id BIGINT UNSIGNED NOT NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uk_model_route_scope (user_id, scope, agent_key, task_key),
    KEY fk_model_route_profile_owner (user_id, profile_id),
    CONSTRAINT fk_model_route_profile_owner FOREIGN KEY (user_id, profile_id)
        REFERENCES model_profiles(user_id, id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
