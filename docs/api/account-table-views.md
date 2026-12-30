# 个人列模板与每日销售接入

销售 → 每日销售 → 列配置。勾选和调整顺序后，点「保存为新模板」并输入名称。选择模板只改变抽屉草稿。点击「保存并应用」后，同一账号下次进入页面会恢复所选列及其顺序。已打开的其他电脑需刷新页面。删除模板不改变已应用的列，恢复默认后也需要保存并应用。

## 接口

路径为 `/api/sales/daily-sales/table-views`。三个方法均要求登录并拥有 `page:sales:daily-sales:view`。只读写本人偏好，管理员也不能指定其他用户。数据来源为 PostgreSQL 的 user_table_views。无销售数据或字段授权变更。

| 方法 | JSON 请求 | 结果 |
| --- | --- | --- |
| GET | 无 | 读取该账号在本页的配置 |
| PUT | `{"keys":["image","mskuProductId","skuProductName","date"]}` | 更新当前列，后提交的配置生效 |
| PUT | `{"name":"销售","keys":["image","mskuProductId","skuProductName","date"]}` | 新建命名模板，保留当前列 |
| DELETE | `{"name":"销售"}` | 删除此模板，保留当前列 |

名称去首尾空白后为 1 至 40 字符，不含控制字符。keys 前三项固定如上，后续仅限已注册字段且不得重复。成功返回统一信封，data.applied 为有序列键数组（未设置为 null），data.templates 为包含 name 和 keys 的数组。meta.page 为 sales_daily_sales。错误包括 401 UNAUTHORIZED、403 FORBIDDEN、404 NOT_FOUND、409 TABLE_VIEW_NAME_EXISTS、422 VALIDATION_ERROR。读取失败禁止覆盖，写失败保留草稿。成功写入记录账号、动作、页面，不记录模板内容。

## 其他报表复用

1. 在对应模块定义 TableViewPolicy，指定唯一 page、固定 path、已有页面权限、固定列及字段白名单。用 table_view_router 注册到 FastAPI。核对路径权限映射，保持与页面权限一致。禁止从请求读取表名、账号、权限或页面标识。
2. 页面按账号和页面区分 React 实例，调用 useAccountTableViews(固定路径, 默认列, 错误提示)。表格使用 views.applied，成功加载后按需挂载 RuntimeColumnConfigDrawer，传入 views、appliedKeys、groups、fixedKeys、defaultKeys、open 和 onClose。关闭时卸载草稿，读取失败显示重试入口。
3. 共享表以 principal_ref、page_key、view_key 隔离。default 是应用列，tpl: 加名称是单条模板。只修改目标记录。旧产品管理视图与本页不共用 page_key。新增页面时同步检查前后端字段、权限、账号切换、重名和删除。第一期仅每日销售注册。
4. 不新增表或迁移。回滚撤销接入改动即可，现有偏好记录可保留。
