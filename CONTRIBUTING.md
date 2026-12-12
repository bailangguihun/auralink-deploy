# 协作与验证

从[任务与工作流入口](README.md)确认涉及的组件和生产影响。跨仓库的分支、合并权限、发布顺序与版本记录见[四仓协作说明](docs/collaboration.md)。请勿把真实凭据或运行数据提交到 Git。

## 提交步骤

1. 先检查当前分支、工作树和未提交内容。从核实过的远端最新 `main` 新建 `feat/`、`fix/`、`docs/` 或 `codex/` 分支。
2. 一次 PR 处理一个明确问题。跨仓库改动应在描述中关联其他 PR，并注明依赖顺序。
3. 使用示例环境文件执行下列配置验证。只运行验证命令，不执行启动或停止脚本。
4. 按 PR 模板填写实际验证结果，再向 `main` 提交。
5. 核实 PR 当前提交、必需检查与审查讨论，由有合并权限的账号合入。需要发布时单独提交同仓库 `main` 到 `release` 的 PR。

## 本地验证

配置检查需要 Bash、Docker CLI 和支持 GPU `gpus` 字段的 Docker Compose 插件。R25 测试参考 CI 的 Linux、Python 3.11 和 Node.js 22 环境。社区用例依赖 Linux pidfd 接口，见[解释器检查](README.md#本地验证)。独立数据库演练还需 PostgreSQL 16 工具。`config --quiet` 只验证配置，不需要启动 Docker 服务或容器。必须验证基础文件和 GPU 合并后的文件；缺少 Compose 时应先安装，不能把跳过当成通过。

```bash
set -Eeuo pipefail
while IFS= read -r -d '' script; do
  bash -n "$script"
done < <(find scripts -type f -name '*.sh' -print0)

temporary_dir="$(mktemp -d)"
trap 'rm -f "$temporary_dir/.env"; rmdir "$temporary_dir"' EXIT
cp .env.example "$temporary_dir/.env"
docker compose --env-file "$temporary_dir/.env" \
  --profile legacy -f docker-compose.yml config --quiet
docker compose --env-file "$temporary_dir/.env" \
  --profile legacy -f docker-compose.yml -f docker-compose.gpu.yml config --quiet
"${PYTHON:-python3}" -B -m unittest discover -s r25 -p 'test_*.py' -v
```

本地命令使用临时示例配置并串行运行 R25 测试。[快速脚本](scripts/validate.sh)只做基础 Compose 或 YAML 检查，工具缺失时可能跳过。不要用它代替上面的验证。

## 如何读 CI 结果

- [配置 CI](.github/workflows/ci.yml) 另查默认服务为空、所有服务要求 `legacy`、未传 `--legacy` 的启动脚本退出 64。CI 不启用旧容器。
- R25 在四个分片上运行。[汇总器](scripts/r25_test_shards.py)核对测试发现清单和执行记录，接受 `success`、`skipped` 和 `expected_failure`。报告结果时区分这三类，跳过原因见各分片的 `report.json`。
- `Validate deployment configuration` 汇总分片、Studio 迁移和社区 Reference 迁移。社区 Host 与进程生命周期另有独立 job。演练使用固定的 Core 提交，检查新候选包时要另核对来源和文件清单。
- 修改[社区包接收器](r25/community_bundle.py)时，按 [Core 候选包联测](https://github.com/bailangguihun/auralink-core-api/blob/main/CONTRIBUTING.md#社区候选包与-deploy-联测)在目标 Core 工作树传入待验证的 Deploy 完整提交。联测读取 Git 中的接收器，工作树中尚未提交的编辑不会生效。接收清单继续由 Deploy 独立维护。
