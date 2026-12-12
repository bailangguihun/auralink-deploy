## 目的与变更

说明这次修改解决的问题、影响的组件及对应 Issue。

## 验证

- [ ] `Validate deployment configuration` 通过
- [ ] 已区分通过、跳过与未执行的检查，注明相关契约文档和实际验收范围
- [ ] 未提交真实 `.env`、密钥、数据库、画作图片或模型权重

## 独立审查

<!-- 写明独立审查者核对的版本、反例及结果、修复后复测和未覆盖风险。未审查请标明。核对[本地验证](../CONTRIBUTING.md#本地验证)能否拒绝错误版本或残缺制品，并检查失败后的恢复路径。 -->

## 发布影响

- 本次是否影响生产：
- 关联的 Web / Core API / AI Service PR 或提交 SHA：
- 如需发布，发布顺序、兼容要求、健康检查与回滚依据：

向 `release` 提交时，来源必须是本仓库的 `main`。区分 CI 验证、制品打包、生产执行和验收结果。涉及助手备份时说明启用条件、服务暂停和保留清理影响。详见[工作流说明](https://github.com/bailangguihun/auralink-deploy/blob/main/README.md)。
