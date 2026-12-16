# 批量导入的自定义列格式 (batch import format)

日期: 2026-09-28
范围: `web/`(导入弹窗 + 纯函数解析模块) + `tests/js/` + `tests/test_import_format_contract.py` +
根 `package.json` + `CLAUDE.md`。`m3u8_downloader.py` 与 `api_server.py` **零改动**。

## 背景与问题

批量导入当前把每行按 `\s+` 切成**恰好两段**: `文件名 URL`(`tasksPage.js:parseImportText`),
其余参数一律取表单快照(`collectRequest()`)。批量场景下用户经常需要「同一批 URL、不同 token /
不同 segments / 不同清晰度上限」,现在只能一行一行在表单里改着提交,或者干脆导两次。

目标: 在导入弹窗里增加一行「导入格式(列声明)」,像 `movie_admin` 的列声明那样用一串字段名
声明每行的列顺序,例如 `path, url, access_token, segments`。行内给了的值覆盖表单值,
没给(空)的沿用表单值;`path` 与 `url` 与现在一样是必填。

## 契约

### 1. 字段表 (单一权威)

字段表写在 `web/js/utils/importFormat.js` 的 `FIELD_DEFS`(**纯数据字面量**,无函数调用/拼接),
同时被三处消费: 解析器读它、chips 从它渲染、`tests/test_import_format_contract.py` 用正则抽它
校验与后端模型不脱钩。

规范化规则: `canonical = raw.trim().toLowerCase().replace(/[-_\s]/g, "")`
→ 大小写、`-`/`_`/空格差异一律视为同一字段(`Access-Token` ≡ `access_token` ≡ `accesstoken`)。

| 列名(短名) | 别名(canonical) | 目标字段 | 类型 | 说明 |
|---|---|---|---|---|
| `url` | `url`, `m3u8input`, `m3u8` | `m3u8_input` | url | **必填**;逐行 `validateM3u8Source()` |
| `path` | `path`, `upload` | `upload.path` | str | **必填**;远程**目录**前缀(`remote_prefix`),整体替换表单的「远程目录」 |
| `output` | `output`, `out` | `output` | str | 本地产物名,**不是**远程路径 |
| `base_url` | `baseurl` | `base_url` | str | |
| `workers` | `workers`, `worker` | `workers` | int | |
| `retries` | `retries`, `retry` | `retries` | int | |
| `timeout` | `timeout` | `timeout` | int | |
| `proxy` | `proxy` | `proxy` | str | |
| `key_param` | `keyparam` | `key_param` | str | |
| `segments` | `segments`, `segment` | `segments` | str | 透传后端(宽松解析),前端不校验语法 |
| `resolution` | `resolution` | `resolution` | resolution | 逐行 `validateResolutionLimit()` |
| `no_merge` | `nomerge` | `no_merge` | bool | |
| `keep_temp` | `keeptemp` | `keep_temp` | bool | |
| `no_disk` | `nodisk` | `no_disk` | bool | |
| `access_token` | `accesstoken`, `token`, `uploadtoken` | `upload.token` | str | 空 → 表单 token → `.env` 兜底 |
| `upload_ondup` | `uploadondup`, `ondup` | `upload.ondup` | str | 枚举由后端校验 |
| `upload_retries` | `uploadretries`, `maxretries`, `uploadretry` | `upload.max_retries` | int | |
| `upload_delete` | `uploaddelete`, `deleteafterupload` | `upload.delete_after_upload` | bool | |

**不收**: `key_format`(表单没有该输入框,否则会出现只能靠 txt 设置的隐藏参数)、`upload.type`
(固定 `yunpan`,与现状一致)、**`headers`**。

`headers` 是唯一「值本身同时含空格与分隔符」的字段: `Cookie: a=1; b=2`、
`User-Agent: Mozilla/5.0 (X11; Linux)`、`Content-Type: text/plain; charset=utf-8` 里 `;` 都是值的一部分。
无论用 `;` 还是启发式切分,都存在**静默**误切(表现为 403/防盗链失效,极难排查),而它恰恰是最不需要
逐行变化的(同批次基本同站,Referer/UA 是站点级参数)。故现阶段 headers **只取表单值**;
跨站点请分批导入。将来若确有需要,补一条 `FIELD_DEFS` + 一个 `lines` 类型(引号包裹 + `\n` 转义)即可加回。

### 2. 声明语法

- 声明串按 `[,，\s]+` 切分(英文逗号 / 中文逗号 / 空白都能用)。
- 顺序完全自由;`url` 与 `path` 必须同时出现。
- **空声明 ≡ `path url`**(向后兼容现有导出文件与手写行)。
- 声明级错误(禁用「导入」按钮、不发请求): 未知字段、重复字段(规范化后指向同一目标)、缺 `url`、缺 `path`。

### 3. 行语法

- 默认按 `\s+` 切分(Tab 与空格等价),与现在完全一致。
- shell 风格引号: 引号可从 token 中间开始、相邻片段拼接(`abc"d e"` → `abcd e`);
  引号内只解释 `\"` `\\` `\n` `\t`;引号外反斜杠**原样保留**(保护 Windows 路径 / 正则)。
- 引号未闭合 → 该行错误。
- 列数: 少于声明列数 → 尾部缺失列视为空(回退表单);多于声明列数 → 该行错误
  (多出来的列一定是格式写错,静默丢弃会丢数据)。

### 4. 覆盖与回退语义

- 每行任务的基线 = `collectRequest()`(表单快照);`m3u8_input` 与 `upload` 由行内决定。
- 行内值**整值替换**表单值,不追加(`segments` 全替换而非与表单值合并)。
- 值为空(trim 后为空)→ 回退表单值;例外: `url` / `path` 为空 = 该行错误。
- **布尔陷阱**: 因为「空 = 回退表单」,空字符串无法表达 `false`。表单勾了 `no_merge` 时,
  行内要关掉必须显式写 `no_merge=false`。此条写进弹窗提示语。
- `upload` 对象恒存在(因为 `path` 必填): `{type:"yunpan", path:<行内>, token/ondup/max_retries/delete_after_upload}`,
  其中四项默认取 `collectUploadOptions()`,行内给了就覆盖。
- token 来源优先级不变: 行内 `access_token` > 表单 token > `.env` `ACCESS_TOKEN`。

### 5. 类型转换

| 类型 | 规则 | 失败 |
|---|---|---|
| int | `/^-?\d+$/` → `Number` | 该行错误 `不是合法整数` |
| resolution | `validateResolutionLimit()` | 该行错误（与 API 同一文案） |
| bool | `true/1/yes/on/y/t` → true;`false/0/no/off/n/f` → false(大小写不敏感) | 该行错误 `不是合法布尔值` |
| url / str | 原样 | — |

数值范围(`workers` 1..64 等)不在前端重复校验,交给后端逐行 `errors`(避免两处规则漂移)。

### 6. 校验分层

- **声明级**(本地硬闸): 见 §2,错误显示在格式输入框下方 `#importFormatError`,并禁用「导入」。
- **行级**(本地硬闸): url 语法(`validateM3u8Source`)、resolution 格式(`validateResolutionLimit`)、
  类型转换、`url`/`path` 缺失、列数超出、引号未闭合(带上出错列的字段名)。错误进现有 `#importErrors`,
  格式统一为 `第 N 行 <字段名>: <原因> — <原文>`。
- **其余**(枚举、数值范围、segments 语法): 透传后端逐行 `errors`。前端**不**复制后端规则。

### 7. 预览与结果回显

- 预览保持「N 条有效」,token 一项改成三态:
  `token: 行内 X 行 + 表单` / `token: 表单` / `token: 仅 .env 兜底`(X = 非空 `access_token` 的行数)。
- 结果区的 `token_source` 文案从「表单/请求里的 token」改为「表单/行内 token」
  (后端 `_upload_token_source` 只能区分 `task`/`env`,不改协议;行内 vs 表单由前端统计)。

### 8. UI 与记忆

- 弹窗工具栏上方新增一行: 标签「导入格式(列声明)」+ `#importFormat` 输入框
  (placeholder `path url`)+ `重置` 小按钮 + 下方 `#importChips` 字段 chips。
- chips 点击 → **(已改为开关, 见 §8.1)** 插入到光标处(无光标则追加),自动补 `,` 分隔;`重置` 清空输入框(空 = 默认)。
- 值存独立 localStorage key `m3u8_import_format`(不并入 `m3u8_last_form`),
  输入即存、导入成功后**保留**。
- `.txt` 文件选择与粘贴走同一条解析路径(`loadImportFile()` 已如此,保持)。
- **校验时机**: 失焦 / 点「导入」/ 离散动作(chips、重置、选择 .txt、打开弹窗)时触发;
  输入过程中不校验(打字有大量中间态: 半个列名、半行 URL、引号未闭合), 输入只解除上一次
  校验留下的「导入」按钮门槛, 让下一次点击能重新校验。
- 弹窗默认只留一行摘要；长规则收在「详细说明」`<details>` 面板（点击展开、点击面板外/关闭弹窗收起）。
- 弹窗提示语重写: 写明默认格式、`path` 是远程目录、`url` 是 m3u8 地址、两者必填、
  其余列为空沿用表单、布尔需显式 `false`、引号用法（含 `\" \\ \n \t` 与 `""` 跳过该列）、导出文件是默认两列;
  **并明确写「headers 不支持逐行指定, 只取表单值; 不同站点请分批导入」**。

### 8.1 chips 反选(后续追加)

- 原行为(点 chip 只插入)无法删列: 误点一下就得手删文本, 而且看不出哪些列已经在声明里。
- 现在是开关:
  - **已选中的列**再点一次 → 从声明里移除(`removeFormatField(text, key)`)。
  - **未选中的列**点一下 → 仍插入到光标处, 自动补分隔符。
  - 已选中的 chip 高亮(`.chip.on` + `aria-pressed="true"`), hover 变红提示"这一下是删除";
    `declaredFieldKeys(text)` 决定高亮, 与解析器同源(空声明 ≡ 默认 `path url`)。
- 空声明是"隐式默认两列", 而 chips 会把它显示成已选中; 所以在插入前先 `materializeFormatDecl()`
  把默认两列写实进输入框, 否则点一个新列会把高亮着的 `path`/`url` 静默挤掉。
- **必填列(url / path)也可以移除**: 移除后就是普通的声明错误 `缺少必填字段: url`,
  再点一次即可插回。比"点了没反应"的 chip 好懂, 也不用在 UI 上维护第二套规则。
- 手打列名时 `input` 事件同步高亮, 避免"高亮说已选、点击却走插入"的反直觉。
- 新增纯函数都在 `web/js/utils/importFormat.js`, 用例在 `tests/js/importFormat.test.js`:
  `declaredFieldKeys` / `removeFormatField` / `materializeFormatDecl`。

### 9. 与「导出任务」的互操作

- 导出按钮后来改为「导出任务」+ 状态多选(`web/js/utils/exportTasks.js`),但输出格式不变:
  固定 `path url` 两列,不把 token 写进 txt。
- 若当前格式声明不是默认: 导出的文件按 §3 会变成「列数少于声明 → 尾部为空 → 回退表单」,
  仍然可导入。提示语里说明: 导出文件是默认两列,格式框清空即可原样导回。

## 实现落点

| 文件 | 改动 |
|---|---|
| `web/js/utils/importFormat.js` | **新增**。`FIELD_DEFS` / `DEFAULT_FORMAT` / `FORMAT_STORE_KEY` / `parseFormatDecl(text)` / `tokenizeLine(line)` / `parseImportText(text, declText)`。纯函数,无 DOM、无 localStorage 访问。 |
| `web/js/utils/storage.js` | 导入格式的记忆 (`saveImportFormat` / `restoreImportFormat`, key `m3u8_import_format`), 与表单记忆放在同一处。 |
| `web/js/pages/tasksPage.js` | 用新模块替换内联 `parseImportText`;渲染 chips、chips 插入、`重置`、格式记忆读写、声明级错误渲染、预览 token 三态、结果文案。 |
| `web/index.html` | 弹窗新增格式行 / chips 容器 / inline 错误 div;提示语与 textarea placeholder 重写。 |
| `web/css/components.css` | 格式行与 chips 的最小样式(复用现有 chip/次要按钮观感)。 |
| `package.json`(根) | **新增** `{"private": true, "type": "module"}`,让 Node 按 ESM 加载 `web/js/**`。无依赖。 |
| `tests/js/importFormat.test.js` | **新增**,`node --test 'tests/js/*.test.js'` 运行 (目录参数在 Node 22 上会当模块解析)。表驱动纯函数用例。 |
| `tests/test_import_format_contract.py` | **新增**,正则抽 `FIELD_DEFS`,断言与 `DownloadRequest`/`UploadConfig` 一致。 |
| `CLAUDE.md` | `## Commands` 补 `node --test 'tests/js/*.test.js'`;`## Web UI` 补「导入格式」小节(字段表指向 `importFormat.js`)。 |

## 验收

### JS 表驱动(`node --test 'tests/js/*.test.js'`)

- 声明解析: `path url` / `path,url` / `path，url` / `PATH  URL`(空声明 → 默认)全部等价;
  别名 `m3u8_input`、`upload`、`token`、`ondup`、`max_retries`、`delete_after_upload` 归一正确;
  未知字段 / 重复字段 / 缺 url / 缺 path 各自报错。
- 行分词: Tab、多空格、引号拼接、`\"` `\\` `\n` `\t`、引号外反斜杠原样、未闭合引号报错。
- 列数: 少于声明 → 尾部为空;多于声明 → 错误。
- 覆盖/回退: 空值回退表单;`url`/`path` 空 → 行错误;bool 显式 `false` 生效、空不生效。
- 类型: int 合法/非法、bool 六种真值与六种假值。
- 字段表自检: 18 项、`api` 无重复、`url`/`path` 标了 `required`、**不包含 `headers`**。

### Python 契约(`tests/test_import_format_contract.py`)

- `FIELD_DEFS` 有 18 项;每个 `api` 顶层字段 ∈ `DownloadRequest.model_fields`,
  `upload.*` ∈ `UploadConfig.model_fields`。
- `url → m3u8_input`、`path → upload.path`,且 `required` 为真。
- 无重复 `api`;`FIELD_DEFS` 的 canonical 别名互不冲突(同一别名不得映射到两个字段)。

### 手工验收

1. 格式框留空 + 粘 `movie1 https://e.com/1.m3u8` → 与改动前行为一致,任务创建成功。
2. 格式 `path,url,access_token,segments` + 三行(一行带 token、一行 token 留空、一行 segments 留空)
   → 预览显示「token: 行内 1 行 + 表单」,任务按各自 token/segments 创建,空列走表单值。
3. 格式 `url,path`(顺序颠倒)→ 正确解析,不报错。
4. 格式含拼错的字段(`acess_token`)→ 格式框下方红字提示,「导入」按钮禁用,不发请求。
5. 某行 3 列但声明 2 列 → 该行进错误列表,导入被拦下。
6. 行内 `no_merge=false` 覆盖表单勾选;留空则沿用表单勾选。
7. 刷新页面 → 格式串仍在;`重置` 清空后可原样导入「导出任务」生成的 txt。
8. 行内 token 与表单 token 都为空且 `.env` 无 `ACCESS_TOKEN` → 每行 `errors` 报缺 token(后端逐行拦截,不建任务)。
9. 格式里写 `headers` → 声明级报「未知字段: headers」;headers 始终取表单 textarea 的值。

## 不改的东西

- `api_server.py` / `m3u8_downloader.py`: 零改动。每行仍是「前端合并好的完整 task 对象」,
  逐行校验、逐行去重、上传前置校验全部沿用现有逻辑。
- 「导出任务」的输出格式(仍是 `path url`),不随格式声明变化。
- `web/js/api/client.js`、任务卡片、事件流、轮询:`createBatchTasks()` 的协议不变。
- 不加 JS 测试框架(jsdom/vitest): DOM 层靠上面 9 条手工验收;纯函数抽出来是为了 Node 内置 runner 能直接跑。
- `headers` 仍然只能从表单 textarea 设置(不并入逐行字段, 见 §1 「不收」)。
- 不引入 `key_format` / `upload.type` 的逐行覆盖。
