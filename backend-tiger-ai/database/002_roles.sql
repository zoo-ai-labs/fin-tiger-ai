-- 可在专用数据库重复执行；需要 CREATEROLE。NOLOGIN 权限组，不创建账号密码。
-- DBA 单独创建服务 LOGIN，并只授予对应组；不要把所有角色授给一个服务账号。
BEGIN;
DO $$
DECLARE role_name text;
BEGIN
  FOREACH role_name IN ARRAY ARRAY['sm_reader','sm_etl','sm_session','sm_checkpoint','sm_eval'] LOOP
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', role_name);
    END IF;
  END LOOP;
END $$;
GRANT USAGE ON SCHEMA business TO sm_reader, sm_etl, sm_session, sm_eval;
GRANT USAGE ON SCHEMA evaluation TO sm_eval;
GRANT USAGE ON SCHEMA agent_checkpoint TO sm_checkpoint;
GRANT SELECT ON business.data_batches, business.active_snapshot, business.wallets,
  business.tokens, business.wallet_labels, business.trades, business.realized_closures,
  business.wallet_metrics, business.wallet_vectors TO sm_reader, sm_etl, sm_eval;
GRANT INSERT, UPDATE ON business.data_batches, business.active_snapshot, business.wallets,
  business.tokens, business.wallet_labels, business.trades, business.realized_closures,
  business.wallet_metrics, business.wallet_vectors TO sm_etl;
GRANT SELECT, INSERT, UPDATE ON business.chat_sessions, business.conversation_logs TO sm_session;
GRANT INSERT ON business.application_logs TO sm_session, sm_etl, sm_eval;
GRANT USAGE ON SEQUENCE business.application_logs_log_id_seq TO sm_session, sm_etl, sm_eval;
GRANT SELECT, INSERT, UPDATE ON evaluation.evaluation_tasks TO sm_eval;
-- checkpoint 表尚不存在；由同一迁移所有者使用 saver.setup() 创建后执行 003。
-- 不给运行时角色 CREATE；不授予模型 SQL 工具 session / evaluation / checkpoint 访问。
COMMIT;
