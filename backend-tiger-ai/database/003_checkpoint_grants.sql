-- 必须先在 search_path=agent_checkpoint 的专用连接上 await saver.setup()。
-- 内部表由框架创建；此脚本不维护或覆写内部 DDL。
BEGIN;
GRANT SELECT, INSERT, UPDATE, DELETE ON agent_checkpoint.checkpoints,
  agent_checkpoint.checkpoint_blobs, agent_checkpoint.checkpoint_writes TO sm_checkpoint;
GRANT SELECT ON agent_checkpoint.checkpoint_migrations TO sm_checkpoint;
COMMIT;
