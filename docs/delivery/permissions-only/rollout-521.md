# PR 521 发布补充 · D1–D5

本文件是获批发布时的操作说明。提交和合并都不会触发线上写入。该命令随后端 app 目录进入镜像，不增加接口、应用启动钩子或定时任务。

## 权限边界

- D1 仅后端已确认的超管身份可豁免普通店铺授权。预览身份、非数字身份、仅有通配但没有超管标记的主体仍不能借此跳过检查。SCF 及复用该校验的远程采集店铺选项仍需符合来源、真实店铺、启用状态和映射。原有线路及调度不变。
- D2 目标固定为已批准的中台角色。只补 action:pmc:wfs-pending-packing 下的 batch、retry、reconcile、labels、download、print。保留原创建权及其已包含的预览能力。复核两名在岗成员、原九店、来源通配和个人限制。未匹配就停止，不能改用更宽角色或按姓名搜索后写入。
- D3–D5 不改用户、角色成员、店铺、来源、资金范围、渠道或历史单据。不补其他角色，不启用 WFS 建单，不执行 #511 历史工具。0148 目录迁移本身依旧零授权。

## 执行次序

发布另行授权后，按部署手册完成备份和环境预检。用目标镜像迁移到 0148 后，在同一发布作业调用以下命令。每一步检查退出状态，出现 BLOCKED 或非零立即停止。无需停服获取个人会话，也不读取管理员令牌。

```sh
set -eu
python -m app.modules.iam.rollout_521 preview --target production
python -m app.modules.iam.rollout_521 apply --target production
python -m app.modules.iam.rollout_521 preview --target production
```

首个预览只读，正常显示六项或其缺失子集。执行时重新检查范围并锁定授权记录，复验角色权限完整集合。角色版本递增，审计事件 rbac.521.apply 留下前后快照、实际新增项和请求编号。最后的预览应为 add 与 remove 均空。重复 apply 不重复写入。用正常会话复验两名成员的权限及其他角色未获权，禁止通过创建实际货件验权。

## 回退

必须在 0148 上先撤本次授权，之后才考虑目录降级和旧镜像回切。

```sh
python -m app.modules.iam.rollout_521 rollback --target production
python -m app.modules.iam.rollout_521 preview --target production
```

仅撤最近一批 rbac.521.apply 的实际新增项。重复回退不会删除事先已有项。已发生手工授权变化、成员或范围变化、版本不符、锁超时等情况停止人工复核。审计和递增的角色版本保留。回退后预览重新列出之前缺失的权限，不能再运行 apply，除非确定要重新授权。若其他角色或原有绑定仍引用新键，禁止强制降级。
