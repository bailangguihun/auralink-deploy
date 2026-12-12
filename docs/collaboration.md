# ArtLIVE 四仓库协作与发布

## 职责与分支

四个仓库各有独立的 Git 历史、`origin` 和工作流。日常变更从最新 `main` 建分支，通过 PR 合入 `main`。发布另提同仓库 `main` → `release` PR。以实际分支、规则集、部署环境和本次运行记录核验执行状态。

| 仓库 | `release` 更新后查哪里 | 生产影响 |
| --- | --- | --- |
| [Web](https://github.com/bailangguihun/auralink-web) | [前端部署](https://github.com/bailangguihun/auralink-web/blob/main/.github/workflows/deploy.yml) | `R25_WEB_ARTIFACT_DEPLOY_ENABLED` 为 `true` 时先打包再发布，否则走原远端部署入口。两条路径都可能切换生产 |
| [Core API](https://github.com/bailangguihun/auralink-core-api) | [Java 候选与发布](https://github.com/bailangguihun/auralink-core-api/blob/main/.github/workflows/deploy.yml) · [社区 Node 包](https://github.com/bailangguihun/auralink-core-api/blob/main/.github/workflows/community-package.yml) | Java 发布需该仓库的 `R25_DEPLOY_ENABLED=true`。社区工作流只打包，迁移与激活另走受管流程 |
| [AI Service](https://github.com/bailangguihun/auralink-ai-service) | [Guide 与 Critic 候选](https://github.com/bailangguihun/auralink-ai-service/blob/main/.github/workflows/release-candidate.yml) | 该仓库的 `R25_DEPLOY_ENABLED=true` 时可调用已安装的 AI 发布器，否则只保留候选 |
| [Deploy](https://github.com/bailangguihun/auralink-deploy) | [工作流清单](../README.md) | `release` 只打包控制器及扩展。助手备份独立触发，可在满足条件时连接生产并写入 |

## 从需求到合并

1. 认领任务，说明涉及哪个仓库及接口依赖。需要跨仓库修改时互相链接 PR。
2. 从对应仓库最新 `main` 创建功能分支；运行该仓库自己的检查。
3. 向 `main` 提 PR，写明具体行为变化和验证证据。界面变化附截图，接口变化说明兼容性。
4. 协作者可提交功能分支和发起 PR。按项目协作约定，仅 `bailangguihun` 通过 PR 合入 `main` 和 `release`。合并前核实账号、PR 最新 SHA、必需检查与审查讨论。
5. 阶段成果准备好后，提交同仓库 `main` 到 `release` 的 PR。来源检查应同时验证分支名和来源仓库。

禁止直接推送、强推或删除 `main` 和 `release`。本仓库的 [CODEOWNERS](../.github/CODEOWNERS) 指定 `@Hang-666-star` 为审查人，自动邀请不决定合并权限或必需批准数。合并时核对 GitHub 生效规则。发布晋级另查 `Verify main-to-release promotion`，生产审批按该次运行的环境配置核实。

## 记录跨组件版本

前端与后端独立合并、独立触发 Actions，并不构成一次原子发布。每次生产发布都应在发布 PR 或后续采用的版本记录文件里填写实际值，至少包含：

| 字段 | 记录要求 |
| --- | --- |
| 发布编号与时间 | 可关联到本次发布的唯一标识和实际时间 |
| 各组件目标版本 | 四仓库完整提交 SHA；没有变更的组件注明继续使用的已部署 SHA |
| 构建与验证 | 相关 Actions 链接、构建产物标识及实际通过的检查 |
| 当前运行版本 | 从服务器或发布记录核实的部署前版本；未知时明确写“待核实” |
| 发布顺序 | 依据接口兼容要求决定，不能默认四仓库可任意顺序部署 |
| 数据变更 | 是否涉及数据库迁移或画作导入，单独列出步骤、验证和恢复依据 |
| 验收与恢复 | 组件健康检查、关键用户路径及上一可用版本的恢复入口 |

不要使用 `latest` 标签代替可追溯版本；若采用镜像，还应记录镜像 digest。不要把目标 SHA 写成已部署 SHA。合并成功、CI 成功和生产验收成功分别记录。

接口变更优先保持旧前端和旧后端的短期兼容；无法兼容时，在发布 PR 中明确协调步骤及验证窗口。数据导入属于独立的数据操作，不能因为代码合并到 `release` 就默认执行或认定完成。

## 选择适用的 R25 发布契约

先核实目标主机已安装的控制器、策略版本、运行身份和未完成事务。依据实际前置版本选择[Core 与 Web 后继发布](assistant-illustration-core-successor.md)、[AI 源码清单](../r25/AI_RELEASE_CONTRACT.md)或[社区代码发布](community-code-publication.md)。检查共享发布锁、制品身份、依赖兼容、回退目标与实际验收结果。安装控制器、服务切换和数据迁移分别留存证据。

匿名只读检查、认证后的详情、真实模型调用分别记录验证范围。
服务器环境变量、密钥、数据库、画作图片和模型权重保存在各自的运行或数据管理位置。协作仓库保存代码、示例配置和流程证据；实际凭据通过受控的部署环境提供。

### 历史基线

[2026-10-10 运行映射](r25-runtime.md)记录当时的四组件版本与扩容限制。当时控制器安装和生产切换待后续窗口，Core 和 AI 发布开关保持关闭。[Core 首版](../r25/CORE_RELEASE_CONTRACT.md)只接受运行内容等价的重新构建，AI 首版只允许原清单内源码更新。保留该记录用于追溯，当前开关、磁盘空间和已部署版本以现场核验为准。
