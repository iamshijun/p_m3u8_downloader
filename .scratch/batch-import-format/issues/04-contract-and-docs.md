# 04: 字段表契约测试 + 文档与提示语收口

**What to build:** 新增一个 Python 契约测试，把 JS 字段表（`FIELD_DEFS`，单一权威）与后端模型绑在
一起：字段改名、删字段、别名撞车会立刻红，前端不会静默丢字段。同时把弹窗提示语、textarea
placeholder 与 `CLAUDE.md` 的 Commands / Web UI 段落统一到最终规则：默认两列、`path` 是远程目录、
`url` 是 m3u8 地址且两者必填、空列回退表单、布尔需显式 `false`、引号用法、`headers` 只取表单
（跨站点分批导入）、导出的 txt 是默认两列（格式框清空即可原样导回）。最后照着 spec 的手工验收
清单走一遍。

**Blocked by:** 02, 03

**Status:** ready-for-agent

- [x] 契约测试：字段表 18 项；每个 `api` 顶层字段存在于 `DownloadRequest`，`upload.*` 存在于 `UploadConfig`；`url → m3u8_input`、`path → upload.path` 且标记必填；无重复 `api`；别名互不冲突
- [x] `.venv/bin/python -m unittest` 全绿（含新契约测试与既有 9 个测试文件）
- [x] `node --test 'tests/js/*.test.js'` 全绿
- [ ] 弹窗提示语覆盖上述全部规则，并明确 `headers` 不支持逐行、不同站点请分批
- [x] 字段 chips 与解析器、契约测试读同一份字段表（不存在第二份手写清单）
- [x] `CLAUDE.md`：Commands 补前端测试命令；Web UI 段新增「导入格式」小节并指向字段表位置
- [ ] spec 的 9 条手工验收逐条走通（含格式里写 `headers` 报未知字段、旧 txt 导回、刷新后格式仍在）
