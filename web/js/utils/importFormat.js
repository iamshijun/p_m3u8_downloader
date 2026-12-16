import { validateM3u8Source, validateResolutionLimit } from "./validate.js";

// 批量导入的「导入格式(列声明)」解析 — 纯函数, 无 DOM / 无 localStorage.
//
// 字段表 FIELD_DEFS 是这份设计的单一权威:
//   - 弹窗里的字段 chips 从它渲染
//   - parseFormatDecl() 用它把列名归一成字段
//   - tests/test_import_format_contract.py 用正则抽它, 校验与后端模型不脱钩
// 契约见 .scratch/batch-import-format/spec.md
//
// 字段表必须是纯数据字面量 (只有 key/api/type/required/aliases/label 几个键,
// 不含函数调用或字符串拼接), 否则 Python 侧的正则抽取会失效.

export const FIELD_DEFS = [
  // key              api                            type    required  aliases(canonical)                                            label
  { key: "url", api: "m3u8_input", type: "url", required: true, missing: "缺少 URL", aliases: ["url", "m3u8input", "m3u8"], label: "URL" },
  { key: "path", api: "upload.path", type: "str", required: true, missing: "缺少远程路径", aliases: ["path", "upload"], label: "远程目录" },
  { key: "output", api: "output", type: "str", required: false, aliases: ["output", "out"], label: "本地文件名" },
  { key: "base_url", api: "base_url", type: "str", required: false, aliases: ["baseurl"], label: "Base URL" },
  { key: "workers", api: "workers", type: "int", required: false, aliases: ["workers", "worker"], label: "并发数" },
  { key: "retries", api: "retries", type: "int", required: false, aliases: ["retries", "retry"], label: "重试次数" },
  { key: "timeout", api: "timeout", type: "int", required: false, aliases: ["timeout"], label: "超时秒数" },
  { key: "proxy", api: "proxy", type: "str", required: false, aliases: ["proxy"], label: "代理" },
  { key: "key_param", api: "key_param", type: "str", required: false, aliases: ["keyparam"], label: "Key 附加参数" },
  { key: "segments", api: "segments", type: "str", required: false, aliases: ["segments", "segment"], label: "指定片段" },
  { key: "resolution", api: "resolution", type: "resolution", required: false, aliases: ["resolution"], label: "清晰度上限" },
  { key: "no_merge", api: "no_merge", type: "bool", required: false, aliases: ["nomerge"], label: "不合并" },
  { key: "keep_temp", api: "keep_temp", type: "bool", required: false, aliases: ["keeptemp"], label: "保留临时" },
  { key: "no_disk", api: "no_disk", type: "bool", required: false, aliases: ["nodisk"], label: "不落磁盘" },
  { key: "access_token", api: "upload.token", type: "str", required: false, aliases: ["accesstoken", "token", "uploadtoken"], label: "ACCESS_TOKEN" },
  { key: "upload_ondup", api: "upload.ondup", type: "str", required: false, aliases: ["uploadondup", "ondup"], label: "冲突策略" },
  { key: "upload_retries", api: "upload.max_retries", type: "int", required: false, aliases: ["uploadretries", "maxretries", "uploadretry"], label: "上传重试" },
  { key: "upload_delete", api: "upload.delete_after_upload", type: "bool", required: false, aliases: ["uploaddelete", "deleteafterupload"], label: "上传后删除本地分片" },
];

// 空声明等价于这两列 (向后兼容: 现有导出 txt 就是 "路径 URL")
export const DEFAULT_FORMAT = "path url";

// 弹窗里那个输入框的持久化 key (独立于表单记忆 m3u8_last_form)
export const FORMAT_STORE_KEY = "m3u8_import_format";

// 列名归一: 大小写 / -/_/空格 都视为等价
//   Access-Token ≡ access_token ≡ accessToken ≡ ACCESS_TOKEN
export function canonicalFieldName(raw) {
  return String(raw == null ? "" : raw).trim().toLowerCase().replace(/[-_\s]/g, "");
}

const BY_CANONICAL = new Map();
for (const def of FIELD_DEFS) {
  for (const alias of def.aliases) BY_CANONICAL.set(canonicalFieldName(alias), def);
}

const BY_KEY = new Map(FIELD_DEFS.map(def => [def.key, def]));

const BOOL_TRUE = new Set(["true", "1", "yes", "on", "y", "t"]);
const BOOL_FALSE = new Set(["false", "0", "no", "off", "n", "f"]);

// 声明里写了哪些列名 (原样保留, 未知列名也带着). 空声明 ≡ 默认两列.
// 英文逗号 / 中文逗号 / 任意空白 都是分隔符, 只在这一处声明.
const DECL_SEPARATORS = /[,，\s]+/;

function declNames(text) {
  const names = String(text == null ? "" : text).split(DECL_SEPARATORS).filter(Boolean);
  // 空串 / 只有分隔符 (如 ",,") ⇒ 没写东西, 按默认两列
  return names.length ? names : DEFAULT_FORMAT.split(DECL_SEPARATORS);
}

function lookupFieldName(name) {
  return BY_CANONICAL.get(canonicalFieldName(name)) || null;
}

// 当前声明里已有的字段 key (按声明顺序). chips 用它决定「已选」高亮,
// 与解析器读同一套规则 (空声明 ≡ 默认 path url).
export function declaredFieldKeys(text) {
  const keys = [];
  for (const name of declNames(text)) {
    const def = lookupFieldName(name);
    if (def && !keys.includes(def.key)) keys.push(def.key);
  }
  return keys;
}

// 空声明 ≡ 默认两列, 但 chips 把它显示成「已选」. 插入前先写成实打实的文本,
// 否则点一个未选中的列会静静地弄丢高亮着的 path / url.
export function materializeFormatDecl(text) {
  const original = String(text == null ? "" : text);
  return original.split(DECL_SEPARATORS).some(Boolean) ? original : DEFAULT_FORMAT;
}

// 从声明里移除一个字段 (chips 再次点击已选中的列时走这里).
// 不在声明里的字段原样返回, 不做无谓改写; 未知列名原样保留, 让声明错误继续可见.
// 必填列 (url / path) 也允许移除 —— 交给 parseFormatDecl 报「缺少必填字段」,
// 比一个点了没反应的 chip 更容易懂.
export function removeFormatField(text, key) {
  const original = String(text == null ? "" : text);
  const def = BY_KEY.get(key);
  if (!def) return original;
  const names = declNames(original);
  const kept = names.filter(name => lookupFieldName(name) !== def);
  if (kept.length === names.length) return original;
  return kept.join(" ");
}

// 解析「导入格式(列声明)」.
// 返回 { fields, error }: 成功时 fields 为 FIELD_DEFS 条目数组 (已去重且必填齐全),
// 失败时 fields 为 null, error 为可直接展示的中文原因.
export function parseFormatDecl(text) {
  const fields = [];
  const seen = new Set();
  for (const name of declNames(text)) {
    const def = lookupFieldName(name);
    if (!def) return { fields: null, error: `未知字段: ${name}` };
    if (seen.has(def.key)) return { fields: null, error: `字段重复: ${def.key}` };
    seen.add(def.key);
    fields.push(def);
  }
  for (const def of FIELD_DEFS) {
    if (def.required && !seen.has(def.key)) {
      return { fields: null, error: `缺少必填字段: ${def.key}` };
    }
  }
  return { fields, error: null };
}

// 把一行切成列. Tab 与空格等价; 双引号可包裹含空格的值.
//
// 引号规则 (shell 风格):
//   - 引号可从 token 中间开始, 相邻片段拼接: abc"d e" → abcd e
//   - 引号内只解释 \" \\ \n \t; 其它 \x 反斜杠原样
//   - 引号外反斜杠原样保留 (保护 Windows 路径 / 正则)
//   - "" 是合法的空值 (用于跳过中间列)
//   - 引号未闭合 → error 非空, 该行不可用
// 返回 { tokens, error }.
export function tokenizeLine(line) {
  const text = String(line == null ? "" : line);
  const tokens = [];
  let cur = "";
  let inToken = false;

  for (let i = 0; i < text.length; i++) {
    const ch = text[i];

    if (/\s/.test(ch)) {
      if (inToken) {
        tokens.push(cur);
        cur = "";
        inToken = false;
      }
      continue;
    }

    if (ch === '"') {
      inToken = true;
      let closed = false;
      for (i++; i < text.length; i++) {
        const c = text[i];
        if (c === "\\") {
          const next = text[i + 1];
          if (next === '"') { cur += '"'; i++; }
          else if (next === "\\") { cur += "\\"; i++; }
          else if (next === "n") { cur += "\n"; i++; }
          else if (next === "t") { cur += "\t"; i++; }
          else { cur += c; }
        } else if (c === '"') {
          closed = true;
          break;
        } else {
          cur += c;
        }
      }
      if (!closed) return { tokens: [], error: "引号未闭合", fieldIndex: tokens.length };
      continue;  // 引号结束后仍是同一个 token (允许拼接)
    }

    inToken = true;
    cur += ch;
  }

  if (inToken) tokens.push(cur);
  return { tokens, error: null };
}

// 按字段类型把列文本转成接口要的类型. 返回 { value } 或 { error }.
function convertValue(def, raw) {
  const text = raw;
  switch (def.type) {
    case "url": {
      const err = validateM3u8Source(text);
      return err ? { error: err } : { value: text.trim() };
    }
    case "resolution": {
      const err = validateResolutionLimit(text);
      return err ? { error: err } : { value: text };
    }
    case "int":
      return /^-?\d+$/.test(text)
        ? { value: Number(text) }
        : { error: `不是合法整数: ${text}` };
    case "bool": {
      const v = text.toLowerCase();
      if (BOOL_TRUE.has(v)) return { value: true };
      if (BOOL_FALSE.has(v)) return { value: false };
      return { error: `不是合法布尔值: ${text} (应为 true/false)` };
    }
    default:
      return { value: text };
  }
}

// "upload.token" / "output" 两种形态的目标字段写入
function assignField(task, api, value) {
  const dot = api.indexOf(".");
  if (dot === -1) {
    task[api] = value;
    return;
  }
  const head = api.slice(0, dot);
  const tail = api.slice(dot + 1);
  task[head] = Object.assign({}, task[head] || {});
  task[head][tail] = value;
}

// 解析整段导入文本. base 是表单快照 (每行任务的基线), 行内值覆盖它.
//
// 返回 {
//   declError: 声明级错误 (有值时整批不可导入),
//   tasks:     可直接 POST /api/download/batch 的完整任务对象 (含 line),
//   errors:    行级错误 [{line, field?, reason, text}],
//   lineTokenCount: 行内给了 access_token 的行数 (预览里回显 token 来源),
// }
export function parseImportText(text, declText, base = {}) {
  const { fields, error: declError } = parseFormatDecl(declText);
  if (declError) return { declError, tasks: [], errors: [], lineTokenCount: 0 };

  const tasks = [];
  const errors = [];
  let lineTokenCount = 0;
  const lines = String(text == null ? "" : text).split(/\r?\n/);

  lines.forEach((rawLine, idx) => {
    const line = idx + 1;
    if (!rawLine.trim()) return;  // 空行跳过
    const { tokens, error: tokError, fieldIndex } = tokenizeLine(rawLine);
    if (tokError) {
      // 引号错误发生在某一列内部: 回显该列的字段名, 方便定位
      const def = fieldIndex == null ? null : fields[fieldIndex];
      errors.push({ line, field: def ? def.key : undefined, reason: tokError, text: rawLine.trim() });
      return;
    }
    if (tokens.length > fields.length) {
      errors.push({
        line,
        reason: `列数超出格式声明 (声明 ${fields.length} 列, 本行 ${tokens.length} 列)`,
        text: rawLine.trim(),
      });
      return;
    }

    // 先逐列转换: 空列不写入, 稍后由 base 兜底
    const values = new Map();
    let failure = null;
    for (let i = 0; i < fields.length && !failure; i++) {
      const def = fields[i];
      const raw = i < tokens.length ? tokens[i] : "";
      if (!raw.trim()) continue;
      const conv = convertValue(def, raw);
      if (conv.error) failure = { field: def.key, reason: conv.error };
      else values.set(def.key, conv.value);
    }

    // 必填列必须由本行给出 (不接受表单里的 m3u8_input / 远程目录兜底)
    if (!failure) {
      for (const def of fields) {
        if (def.required && !values.has(def.key)) {
          failure = { field: def.key, reason: def.missing || `缺少必填列: ${def.key}` };
          break;
        }
      }
    }
    if (failure) {
      errors.push({ line, field: failure.field, reason: failure.reason, text: rawLine.trim() });
      return;
    }

    const task = Object.assign({}, base);
    // upload 恒存在 (path 必填); 表单的远程目录不参与批量 (path 整体替换)
    task.upload = Object.assign({ type: "yunpan" }, base.upload || {});
    delete task.upload.path;
    for (const [key, value] of values) assignField(task, BY_KEY.get(key).api, value);
    task.line = line;

    if (values.has("access_token")) lineTokenCount++;
    tasks.push(task);
  });

  return { declError: null, tasks, errors, lineTokenCount };
}
