# Walmart 线路配置操作与交接

## 配置与核对

`SZZSBJ_WALMART_ROUTES_FILE` 指定完整 JSON 文件。未设置时使用 `backend/app/integrations/walmart/store_routes.json`。每个店铺编码对应两个值，依次为线路代号和预期 IPv4 出口，二者均须唯一。CN2502 保留原有无出口状态，不得在文件中添加。店铺 ID 映射沿用 `SZZSBJ_WALMART_SCF_STORE_ID_MAP`，线路不会授予访问权限。启动时读取，配置无效会阻止加载，变更前先离线校验。后端和云函数应使用一致版本。此配置用于校验和请求规划，实际云网络出口不会随文件修改。
