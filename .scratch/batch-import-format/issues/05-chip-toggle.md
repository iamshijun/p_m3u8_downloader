# 05: 字段 chips 支持反选(已选中的列再点一次即移除)

**What to build:** 「导入格式（列声明）」下方的字段 chips 从"只能插入"变成开关：未选中的点一下插入到
光标处，已选中的（高亮）再点一次即从声明里移除。空声明 ≡ 默认 `path url`，插入前先写实默认两列，
避免点列时把高亮的 `path`/`url` 静默挤掉。必填列也可移除，交给解析器报 `缺少必填字段`。

**Blocked by:** 01, 02

**Status:** resolved

- [x] `importFormat.js` 新增 `declaredFieldKeys()` / `removeFormatField()` / `materializeFormatDecl()`（纯函数，无 DOM）
- [x] `tasksPage.js`：`toggleImportField()` 分流移除 / 插入，`syncImportChips()` 同步高亮（import 输入、重置、chip 点击、插入）
- [x] chip 高亮样式（`.chip.on`，hover 变红提示删除）+ `aria-pressed` + title 提示当前动作
- [x] 弹窗「详细说明」补一条 chips 开关说明
- [x] `tests/js/importFormat.test.js` 覆盖已选状态、移除、写实、必填移除报错、自反性（119 条全绿）
- [x] `.venv/bin/python -m unittest` 87 条全绿
- [x] 真浏览器（headless Chrome + 真实服务）逐条走通：空声明高亮、插入、反选移除、必填移除报错、插回、光标中间插入、手打同步、刷新后沿用记忆
- [x] `CLAUDE.md` Web UI 段与 spec §8.1 同步

## Comments

- 反选只在**声明层**生效，不动 textarea 里的数据行；移除列后那些列的值按 §3 回退表单快照。
