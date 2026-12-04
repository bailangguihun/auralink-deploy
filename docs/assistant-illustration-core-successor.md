# Assistant 插图版 Core 后继发布

本入口把一个已审核的 Core Actions 制品绑定到已经提交的 Assistant 插图版 R25。原 Core 是恢复目标。Critic 和 Guide 沿用已提交的 AI 事务及其代码、配置和依赖。Community 沿用原数据、进程身份和监督记录。新版 Web 在新 Core 提交后使用同一制品发布，Critic 启动同时校验 Web 的提交、构建标识、制品摘要和重新切换的回执。回退新 Core 前，先用托管入口恢复原 Web。

## 准备输入

通过受保护的 Deploy `release` 生成 Core 控制器、VMM 和 Community 三个同一运行的官方包。按现有 R25 安装目录放置三个包和各自 manifest，并将新 Community 模块放在其 manifest SHA 命名的目录下。保留旧包。核对同一个 Core Actions 运行的 JAR、候选 manifest 和验证报告，再存放到 `core_publish.py prepare-incoming` 返回的目录。

在 Core 发布存储的 `assistant-rollout-successor-requests/<请求 SHA-256>/` 写入 0600 的 `request.json` 和独立的 `review.json`。请求须含以下字段。

| 字段 | 内容 |
| --- | --- |
| `schema` | `R25_ASSISTANT_ILLUSTRATION_CORE_SUCCESSOR_REQUEST_V1` |
| `deploy` | 官方 Core 控制器包的 `repository`、`ref`、`commit`、`run_id`、`run_attempt`、`archive_sha256`、`manifest_sha256`、`tool_sha256` |
| `vmm`、`community` | 同一次 Deploy Actions 运行的对应包信息，字段同上，省略 `tool_sha256` |
| `core` | 目标 Core 的 `commit`、`run_id`、`run_attempt`、`artifact_sha256`、`report_sha256`、`manifest_sha256` |
| `web` | 已完成发布验证的候选回执使用的 `commit_sha`、`github_run_id`、`github_run_attempt`、`archive_sha256`、`build_id`、`selection_sha256`、`reference_sha256`、`receipt_stamp`、`receipt_sha256` |
| `review_evidence_sha256` | 私有审核记录 `review.json` 的摘要 |
| `migration_target` | 需要启用 Catalog Admin 迁移时设为 `V019`。从已绑定的 V017 或 V018 继续 |
| `retrieval_profile` | 本轮首次启用联网搜索时设为 `tavily-v1`。Core、迁移和配置摘要均随本轮审批绑定 |
| `critic_preflight_request_sha256` | 可选。绑定已验证的 Critic 预检请求和唯一 AI 候选。Tavily 配置在 Critic 提交后的下一轮审批启用 |

`receipt_stamp` 是旧 Web 至候选 Web 的已提交切换目录名后缀。准备阶段的线上选择必须是原 Web。候选回执、选择和引用文件均应留存。新 Core 提交后，使用同一 Web Actions 制品再次发布，以取得时间晚于 Core 提交的新回执。

要升级至 V019，从目标 Core 的正式发布提交提取待迁移 SQL，存放在 Core 发布存储的 `catalog-admin-migrations/`。从 V017 升级需要 `V018__assistant_web_citations.sql` 和 `V019__catalog_admin.sql`，从 V018 升级只需后者。计划保留前序迁移条目并绑定新增 SQL 和校验器的摘要。Core 发布器在持有共享租约且已停止 Java 与监督器后，一次事务提交所有待迁移 SQL。启动新版 Core 前核验 V019 账本、引用类型约束及目录管理表和索引。恢复旧 Core 时保留已提交的数据库结构。

启用 Tavily 前，运行中的 Critic 必须已发布并通过当前 Core 的认证模型接口声明 `WEB_RESULT`，同时提供已配置的 `text` 和 `vision` 模型。准备阶段只读取模型接口。数据库已绑定 V018 或更高版本时可沿用现有迁移，否则同轮使用 `migration_target: V019`。生产密钥文件须预先按现有密钥管理流程配置。审批计划只绑定配置及其摘要，Core 发布事务才写入新配置。验收要求模型接口返回 `webSearch.state=AVAILABLE`。后续 Core 发布沿用已启用的配置及其摘要。

### Critic 后继候选的只读预检

将正式 AI 候选的 manifest 和 archive 放入原 AI publisher 为该提交和运行产生的 incoming 目录。由操作方在 Core 发布存储的 `assistant-critic-preflight-requests/<请求 SHA-256>/request.json` 保存 0600 的请求文件。请求包含 `schema: R25_ILLUSTRATION_CRITIC_PREFLIGHT_REQUEST_V1` 和 `candidate`。候选包含 `commit`、`run_id`、`run_attempt`、`manifest_sha256` 与 `archive_sha256`。

使用正式控制器包的 `assistant_rollout_prepare.py inspect-critic-successor --request-sha256 <请求摘要>`。命令在原共享锁下验证当前生产 Core、AI、已安装审批和 AI 候选，拒绝 Guide、依赖或源码清单变化。输出包含当前版本、相关指针摘要和候选文件变更，供私有审批核对。`CRITIC_SUCCESSOR_PREFLIGHT_VERIFIED_NOT_APPROVED` 只表示预检通过。

将同一请求摘要作为 `critic_preflight_request_sha256` 加入后继控制器申请。准备程序在共享锁内重核输入，生成绑定候选和回退前像的控制器计划。批准并安装后继控制器，再提交已绑定的 Core 与 Web。之后可用现有 `ai_publish.py publish` 提交该计划指定的同一 AI 提交、Actions 运行和尝试号。候选启动后必须经当前 Core 的认证模型接口确认 `WEB_RESULT` 以及 `text`、`vision` 可用。旧 Critic 无需通过新能力验收。

中断时按原 `ai_publish.py recover --transaction <事务 ID>` 处理。若已提交，使用同一事务的 `rollback`。含 Critic 切换的 Core 回滚必须先完成 Critic 恢复。下一轮 Core 计划可以沿用已提交的新 Critic 及其原始快照，再启用 Tavily。

## 安装和验收

1. 从已核验的 Deploy 控制器候选目录运行 `assistant_rollout_prepare.py prepare-successor --request-sha256 <请求摘要>`。它通过现有共享锁读取安装状态、制品和回执，生成 `UNSIGNED_PLAN.json`。原 Core、AI 必须都已提交，且当前兼容性和服务身份能通过预检。
2. 走现有私有计划审核，将批准的原始字节保存为同目录的 `approval.json`。使用 `assistant_rollout_prepare.py install --approval-sha256 <批准摘要>`。安装要求现有 Community 返回 `READY_PRESERVED`，并确认原监督器、服务身份、控制文件和事务回执。遇到缺失启动回执，应沿现有 Community 恢复流程处理。
3. 在 controller journal 为 `INSTALLED` 后，放行已绑定的 Core Actions 运行。查验原 Core 发布器的事务是否 `COMMITTED`，再用托管 Web 发布入口切换已绑定的制品。分别查看 Core 与 Web 回执、线上版本及服务健康。
4. 如果控制器安装中断，保留 journal，执行 `assistant_rollout_prepare.py recover --approval-sha256 <同一摘要>`。恢复仅接受计划记录的前后镜像。应用发布开始后，使用现有 Core/Web 恢复入口及其各自事务回执。

## 基于已提交版本继续发布

现有后继版本的 Core 和 Web 均须已提交并通过当前托管校验。使用新一轮经过保护分支审核的正式 Core、Web 和 Deploy 制品，按上面的流程重新准备与审核。每轮的回退目标以当前已提交的 Core 和 Web 为准。此前的 Core、Web 发布回执仍按原摘要保存。

仍使用 `prepare-successor`。准备阶段沿各次批准记录和已安装日志核验原始链路，将 AI 快照最初绑定的 Core 身份沿用到新计划。AI 日志和快照摘要在每一环都须一致。Community 继续核验原始发布证明和首次后继发布保留的 Core 发布器前像。已安装的兼容生命周期文件按原摘要保留。

每次续发都要把新的 Core 和 Web 制品绑定到本轮审批，并核验上一轮的实际运行身份及回退目标。

### 保留线上 Web 并更新 Core

已安装并提交上一轮 Core 后，可以在后继请求中设置 `retain_web: true`。本轮 `core` 仍指向新的正式 Core 候选。将线上 Web 的提交、制品、构建标识及其实际 `COMMITTED` 切换回执填入 `web`。控制器会核对该回执能从上一轮已审批的 Web 沿托管记录追溯，生成同时绑定在用 Web 对和上一轮已提交 Core 事务的待审计划。

保留模式要求数据库实际账本已完整提交。该请求只接受 Core 制品更新，拒绝同时指定迁移、Critic 候选或 Tavily 配置。控制器安装前复查数据库账本和助手备份事务，随后更新本轮正式制品绑定的助手运行、备份和运维模块。Core 事务在停 Java 前再次核验账本，随后留存现有数据库和附件备份，沿用核验后的数据库结构。

正式 Core 制品来自受保护的 `release` 工作流。先核对该次运行的生产发布门禁和原始制品的完整身份，再把原始提交、运行和尝试号绑定到发布计划。维护窗口需计入原备份流程和 Java 启动验收时间。

由可访问 `GET /api/v1/admin/session` 的现有验收会话参加停机前和启动后的认证核验。发布器在提交 Core 指针前确认管理员读取返回 HTTP 200，并在回执中只记录状态码。提交后复核 Core `COMMITTED`、公网、管理员接口和当前 Web 构建及指针。回退 Core 时核对同一计划绑定的 Web 对，遇到后续独立 Web 更新时按现有托管记录先处理该依赖。

## 单独发布 Web

首次启用时，可用下面的控制器升级入口保留当前 Core。若使用上文的 Core 联合发布流程，先完成已审批的 Core 和 Web 切换。使用 `web_artifact_overlay.py --independent-upgrade` 和原始受信输入生成 Web 发布器升级候选。候选清单中的前像必须与已安装的制品发布器一致。受审维护窗口内按清单更新入口和序列化器，使用原共享发布锁，并保留旧文件供恢复。随后提升包含新版部署工作流的 Web `release`。

日常 Web 更新走 Web `release` 和 GitHub `production` 审批。制品传输中断后，Actions 核对已有内容并续传。重跑失败的发布任务会复用同一运行已经打包的制品。Actions 摘要会记录上传、发布和监督状态。

独立入口 `prepare-independent-artifact` 在上传前核验已安装的控制器支持。`deploy-independent-artifact` 持有原共享发布锁，要求 Core 已提交，并且当前 Web 与本轮已审批的 Web 之间有完整的受管制品发布记录。进行下一次 Core 联合发布前，按 `prepare-successor` 的要求确认已审批的 Web 锚点和预计回退版本。

### 保留当前 Core 的控制器升级

将同一受保护的 Deploy `release` 运行产生的 Core 控制器和 VMM 官方包放进前文约定的候选目录。当前 Core 和已审批的 Web 必须已提交，现有监督器及 Community 必须健康。

在 `runtime/core-publications/assistant-rollout-refresh-requests/<请求摘要>/` 保存权限为 0600 的 `request.json` 和 `review.json`。请求的 `schema` 为 `R25_ILLUSTRATION_CONTROLLER_REFRESH_REQUEST_V1`，`deploy` 和 `vmm` 采用前文正式制品身份，`review_evidence_sha256` 绑定审核记录。用正式包中的 `assistant_rollout_prepare.py prepare-refresh --request-sha256 <请求摘要>` 生成 `UNSIGNED_PLAN.json`。

核对批准记录、原应用身份、两个 guard 副本、VMM 控制器和 handoff 的前后摘要。把批准的原始计划字节保存为同目录的 `approval.json`，然后运行 `assistant_rollout_prepare.py install-refresh --approval-sha256 <批准摘要>`。安装在原锁下更新控制文件和控制器指针，核验应用进程和 Community，再启动应用监督器。发生中断时，先核对日志，再用 `recover-refresh --approval-sha256 <同一摘要>` 恢复批准的原像。
