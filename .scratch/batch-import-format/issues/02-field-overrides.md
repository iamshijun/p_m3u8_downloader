# 02: 全字段逐行覆盖 — 空值回退 + 类型转换 + token 来源回显

**What to build:** 用户可以在声明里写任意组合的 18 个字段（`path,url,access_token,segments`、
`url,path,resolution,no_merge`、`path,url,upload_ondup,upload_retries,upload_delete` …），行内给了
值就用行内值，留空就沿用表单设置。布尔要关掉表单里的勾选必须显式写 `false`（留空不算），整数
写法非法或布尔写法非法都在该行报错并拦下整批导入。上传四件套随行覆盖，token 优先级不变
（行内 > 表单 > `.env` 兜底）。预览显示 token 三态，结果区把 token 来源文案改成「表单/行内 token」。
`headers` 仍然只能来自表单：格式里写 `headers` 属于未知字段，提示语说明跨站点请分批导入。

**Blocked by:** 01, 03（`""` 空列是逐行覆盖的前提）

**Status:** ready-for-agent

- [x] 18 个字段全部可用，别名按 `lower + 去 -/_/空格` 归一（`m3u8_input`、`upload`、`token`、`ondup`、`max_retries`、`delete_after_upload` 等）
- [x] 行内值为空 → 回退表单值；`url` / `path` 为空 → 该行错误
- [x] 布尔显式 `false/0/no/off` 能覆盖表单勾选，留空不覆盖；`true/1/yes/on` 同理
- [x] 整数解析失败、布尔解析失败 → 该行错误，不发请求；数值范围（如 `workers` 1..64）仍交后端逐行报错
- [x] 上传四件套随行覆盖，最终 `upload` 对象恒带 `path`（`type` 固定 `yunpan`）
- [x] 预览 token 三态：`token: 行内 X 行 + 表单` / `token: 表单` / `token: 仅 .env 兜底`
- [ ] 手工验收：三行声明 `path,url,access_token,segments`，一行带 token、一行 token 留空、一行 segments 留空，任务按各自值创建
- [x] JS 测试覆盖全字段映射、别名归一、空值回退、类型转换成功/失败
