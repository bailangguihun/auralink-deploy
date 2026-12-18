# 社区作品档案增量

[Core #79](https://github.com/bailangguihun/auralink-core-api/pull/79) 为 [Web #112](https://github.com/bailangguihun/auralink-web/pull/112) 和 [Web #113](https://github.com/bailangguihun/auralink-web/pull/113) 提供档案接口。`004_expert_archives.sql` 独立于 [schema 3](community-reference-v2-publication.md) 的版本账本。原社区候选包仍只含 001 至 003。[代码发布流程](community-code-publication.md) 不执行这项增量。缺表时档案接口返回 503。

## 本地验证

使用非 root 用户、PostgreSQL 16 和已核对的 Core 提交 `8297816cf9370cf7c674012616fb7a5b9bbc933e`。从 Deploy 仓库根目录运行，`../core` 指向该提交。

```bash
python3 -B scripts/rehearse-community-reference.py --with-archives \
  --pg-bin /usr/lib/postgresql/16/bin --core-source ../core \
  --fixture "$(mktemp -d)/archives"
```

脚本为 schema 1、2 分别创建私有临时集群，先走完原有迁移和恢复检查，再验证 004。检查 `RESULT.json` 的两组结果和 `migrationDigests.004`。演练覆盖提前执行、授权前异常回滚、重复执行、错误操作号、个人记录唯一性、运行角色授权和越权拒绝。去掉 `--with-archives` 可单独复测旧迁移。

## 交付与故障处理

[增量模块](../r25/community_archives.py) 只生成 SQL 字节。合并、打包和启动都不会自动向生产数据库写入。正式发布仍需受管执行入口、独立批准和对应版本的 004 原件。

1. 在共享租约内核对数据库身份和 schema 3 回执，排空写入，验证备份并登记唯一操作号。操作号为 32 位小写十六进制字符串。保留原 001 至 003 回执。
2. 由受管执行方将 Core 的 `community-service/db/004_expert_archives.sql` 原始字节和操作号传入 `archive_schema_sql`。摘要不符时停止。执行方需遇错即停，单个事务创建表、索引、授权和 `community.archive_publication_receipt`。遇到同名对象时拒绝接管。运行角色仅获得档案表的 `SELECT, INSERT, UPDATE` 和标识序列的 `USAGE`。
3. 使用同一操作号执行 `archive_verify_sql` 生成的只读事务。核对建表时记录的列、约束、索引定义摘要，以及运行角色的表、列、序列和模式权限。若提交响应丢失，先做该检查和备份对账。回执缺失、已有来源不明的档案表或权限异常时保留现场，暂停切换，禁止盲目重放。
4. 确认原有社区数据、写入回执和媒体可读，验证作者编辑、已发布内容可见、待审图片隔离及预览审核限制后再启用 Web。出现应用异常时恢复已验证的代码和入口，保留新增数据、媒体和回执。
