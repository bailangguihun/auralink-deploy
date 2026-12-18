# ArtLIVE 画智体 · Deployment

ArtLIVE 多仓库系统的部署配置与发布控制中心。该仓库维护 R25 协调发布契约、控制器、验收与回滚测试，同时保留旧版 Auralink Docker Compose 模板。

> 这里不存放业务源码、模型权重、生产数据库、画作资源、生成文件或真实密钥。

## 仓库职责

| 范围 | 当前用途 |
| --- | --- |
| R25 发布控制 | 绑定组件版本、生成发布制品、验证控制器事务与恢复路径 |
| Core API 发布契约 | 定义 Core 候选、验收、发布和回滚边界 |
| AI 发布契约 | 定义 Guide/Critic 候选、运行配置与发布边界 |
| Community 发布契约 | 校验独立服务制品、显式迁移、私有媒体与受管生命周期 |
| 配置验证 | 校验 Shell、Compose 与 R25 Python 控制器 |
| 旧 Compose 模板 | 保留 Web、Core API、VMM、Vision 与 Nginx 的 legacy 配置 |

应用源码分别位于：

- [auralink-web](https://github.com/bailangguihun/auralink-web)
- [auralink-core-api](https://github.com/bailangguihun/auralink-core-api)
- [auralink-ai-service](https://github.com/bailangguihun/auralink-ai-service)

## 本仓库的工作流

| 工作流 | 触发条件 | 生产影响 | 核验依据 |
| --- | --- | --- | --- |
| [配置 CI](.github/workflows/ci.yml) | 向 `main` 或 `release` 提 PR，或推送到 `main` | 仅在 runner 上检查配置、运行测试和隔离迁移演练 | 分片报告、各演练的 `RESULT.json` 和具体 job 结论。晋级 PR 另查来源检查 |
| [控制器打包](.github/workflows/release-bundle.yml) | 推送到 `release` 或手动选择 `release` | 生成 R25 控制器、Community 和 VMM 扩展制品，无生产连接或安装 | 按提交、运行 ID 和尝试号核对制品与清单，摘要标注 `NOT_DEPLOYED` |
| [助手备份](.github/workflows/assistant-backup.yml) | 每日 UTC 19:15 定时触发或手动运行，仅在 `main` 且 `R25_ASSISTANT_BACKUP_ENABLED=true` 时执行 | 连接服务器调用已安装的控制器。新备份会暂停监督器和 Java，备份数据库及私有附件后恢复服务，随后按保留策略清理旧备份 | 核查当天事务记录与清单、服务恢复和清理结果。跳过不证明已备份 |

工作流文件描述执行条件。实际开关、控制器安装和线上版本需另行核实。其他仓库的生产行为见[四仓协作与发布](docs/collaboration.md)。[系统架构](docs/ARCHITECTURE.md)说明 R25 与旧 Compose 的分界，[运行映射](docs/r25-runtime.md)保留 2026-10-10 的现场快照。

## 按任务查找

| 任务 | 入口与操作边界 | 隔离验证 |
| --- | --- | --- |
| 助手备份 | [备份与恢复约定](docs/assistant-release.md) · [控制器](r25/assistant_backup.py)。备份与保留清理分别核验，失败时先查事务记录 | [工作流模拟](r25/test_assistant_backup_workflow.py)使用本地 SSH 替身，[备份测试](r25/test_assistant_backup.py)模拟数据库和服务生命周期 |
| 智能评析 | [AI 发布契约](r25/AI_RELEASE_CONTRACT.md) · [后继预检](docs/assistant-illustration-core-successor.md)。评析准入与助手生成分别控制，预检通过不授权发布 | [暂停标记](r25/test_assistant_backup.py) · [候选身份](r25/test_assistant_rollout_prepare.py) · [源码切换与回退](r25/test_assistant_illustration_ai_runtime.py) |
| 社区 | [制品校验](r25/community_bundle.py) · [schema 3 迁移](docs/community-reference-v2-publication.md) · [作品档案增量](docs/community-archives.md) · [迁移后的代码发布](docs/community-code-publication.md)。后者只更新 Node 代码 | [迁移演练](scripts/rehearse-community-reference.py) · [代码包事务](r25/test_community_code_package.py) |

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `r25/` | 发布候选、验收、发布、回滚控制器及故障恢复测试 |
| `docs/` | 架构、协作、运行与组件发布说明 |
| `scripts/` | 配置验证及旧 Compose 辅助脚本 |
| `nginx/` | 旧模板的反向代理配置 |
| `docker-compose.yml` | CPU/基础 legacy Compose 模板 |
| `docker-compose.gpu.yml` | GPU 覆盖配置 |
| `.env.example` | 无密钥的示例环境配置 |

## 本地验证

在仓库根目录按任务选择离线测试。社区用例需要 Node.js 22 及支持 `os.pidfd_open` 和 `signal.pidfd_send_signal` 的 Linux Python。若当前解释器缺少接口，将 `PYTHON` 指向支持它们的解释器。

```bash
PYTHON="${PYTHON:-python3}"
"$PYTHON" -B -m unittest discover -s r25 -p 'test_assistant_backup*.py' -v
"$PYTHON" -B -m unittest discover -s r25 -p 'test_assistant_rollout_prepare.py' -v
"$PYTHON" -c 'import os, signal; assert hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")' &&
  "$PYTHON" -B -m unittest discover -s r25 -p 'test_community_code_package.py' -v
```

完整的配置验证、运行环境和分片结果判读见[贡献说明](CONTRIBUTING.md)。本地测试不会证明已安装、已完成真实备份或已调用模型。

## 旧 Compose 模板

`docker-compose.yml` 使用 SQLite，并保留旧 VMM 和 Vision 配置。所有服务归入 `legacy` profile。R25 生产使用 PostgreSQL，不能用这里的模板启动或恢复。运行旧 GPU 模板还需要 NVIDIA Container Toolkit、可用模型文件及对应容器镜像。

仅维护旧模板时，在确认没有需要保留的 `.env` 后复制示例配置。

```bash
cp .env.example .env
```

编辑 `.env` 并替换占位值。真实 `.env` 不得提交到 Git。

主要配置包括：

- Web、Core API 与 AI Service 镜像
- 对外 HTTP 端口与 JWT 密钥
- 数据库、上传、音频、画作及模型的持久化目录
- 官方画作 CSV 路径
- VMM 与 Vision 模型路径和 GPU 设置

`.env.example` 中的镜像、目录与端口只是 legacy 模板，不代表生产服务器的实际配置。

只有明确维护旧音乐模板时才执行：

```bash
./scripts/start.sh --legacy
./scripts/status.sh
./scripts/stop.sh
```

安全约束：

- `./scripts/start.sh` 不带 `--legacy` 会在调用 Docker 前拒绝执行。
- `docker compose up` 默认没有服务。
- 显式选择 legacy 服务、使用 `--profile legacy` 或设置 `COMPOSE_PROFILES=legacy` 才表示选择旧模板。
- 示例镜像名是占位配置，实际镜像必须由相应应用仓库发布。

## R25 发布制品

向 `release` 推送通过审核的变更后，Actions 会生成：

```text
r25-controller-<sha>-<run>-<attempt>
```

制品包含固定控制器 ZIP 和文件清单，用于后续受控安装。制品生成成功仅证明控制器经过测试与打包，不表示已部署到生产。

发布契约：

- [Core 首版发布契约](r25/CORE_RELEASE_CONTRACT.md)与[助手插图版后继发布](docs/assistant-illustration-core-successor.md)
- [AI Release Contract](r25/AI_RELEASE_CONTRACT.md)
- [Community 运行合同](docs/community-runtime-contract.md)与[schema 2／私有图片升级合同](docs/community-learning-upgrade.md)：记录基础合同、002 增量与早期一次性事务；当前 schema 3 的发布顺序使用下项 Reference 后继，不能重复执行旧安装事务
- [原版社区 2.0／schema 3 发布边界](docs/community-reference-v2-publication.md)：有限 Reference 后继绑定当前 Studio 与已提交 Community 包；兼容新包先服务旧 schema，再单事务迁移并前向恢复，Web 在后端、媒体和同源 WebSocket 接受后发布。正式制品、具体计划审核与生产回执分别记录
- [Community schema 3 代码发布](docs/community-code-publication.md)：用于已完成 Reference 迁移的安装，只更新 Node 代码；保留原证明链、Core 运行身份、监督预算和失败证据，说明控制器安装、独立计划批准及显式前向恢复

生产数据库、媒体、模型文件、环境包装器与凭据始终保留在服务器侧，并由单独授权的运维流程管理。

## 分支与协作

- 日常修改：功能分支 → `main` Pull Request
- 阶段发布：`main` → `release` Pull Request
- 跨仓库变更应在 PR 中关联依赖仓库与合并顺序
- CI 通过只代表配置与事务测试通过，不代表生产部署完成

详情见 [贡献说明](CONTRIBUTING.md)。
