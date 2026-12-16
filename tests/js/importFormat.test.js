// 批量导入「导入格式(列声明)」的纯函数测试: node --test tests/js/
// 用例表是 spec 的契约: .scratch/batch-import-format/spec.md
// 这里只测公开接口 (parseFormatDecl / tokenizeLine / parseImportText), 不碰内部实现.
import test from "node:test";
import assert from "node:assert/strict";

import {
  FIELD_DEFS,
  DEFAULT_FORMAT,
  declaredFieldKeys,
  materializeFormatDecl,
  parseFormatDecl,
  removeFormatField,
  tokenizeLine,
  parseImportText,
} from "../../web/js/utils/importFormat.js";

// 声明里出现的字段名 → 期望解析出的 key 序列
const DECLARATION_CASES = [
  // 空声明 ≡ 默认 path url
  ["", ["path", "url"]],
  ["   ", ["path", "url"]],
  [",,", ["path", "url"]],
  // 分隔符: 空格 / 英文逗号 / 中文逗号 / Tab / 混用
  ["path url", ["path", "url"]],
  ["path,url", ["path", "url"]],
  ["path，url", ["path", "url"]],
  ["path\turl", ["path", "url"]],
  [" path ,  url ", ["path", "url"]],
  // 顺序自由
  ["url,path", ["url", "path"]],
  ["url path segments", ["url", "path", "segments"]],
  // 大小写 / -/_ 归一
  ["PATH  URL", ["path", "url"]],
  ["path,access-token,url", ["path", "access_token", "url"]],
  ["path,ACCESS_TOKEN,url", ["path", "access_token", "url"]],
  ["m3u8Input,path", ["url", "path"]],
  // 内部名别名
  ["m3u8_input,upload", ["url", "path"]],
  ["url,path,token,ondup,max_retries,delete_after_upload", [
    "url", "path", "access_token", "upload_ondup", "upload_retries", "upload_delete",
  ]],
];

// 声明级硬错误: [声明, 错误里应出现的片段]
const DECLARATION_ERROR_CASES = [
  ["path,url,foo", "未知字段: foo"],
  ["path,url,acess_token", "未知字段: acess_token"],
  ["path,url,url", "字段重复: url"],
  ["path,url,m3u8_input", "字段重复: url"],   // 别名撞同一字段也是重复
  ["path,segments", "缺少必填字段: url"],
  ["url,segments", "缺少必填字段: path"],
  ["headers,path,url", "未知字段: headers"], // headers 不逐行, 见 spec §1
];

test("默认声明是 path url", () => {
  assert.equal(DEFAULT_FORMAT, "path url");
});

test("字段表: 18 项, url/path 必填, 不含 headers", () => {
  assert.equal(FIELD_DEFS.length, 18);
  const byKey = new Map(FIELD_DEFS.map(f => [f.key, f]));
  assert.equal(byKey.get("url").required, true);
  assert.equal(byKey.get("path").required, true);
  assert.equal(byKey.has("headers"), false);
  assert.equal(new Set(FIELD_DEFS.map(f => f.api)).size, FIELD_DEFS.length);
});

for (const [decl, expected] of DECLARATION_CASES) {
  test(`声明解析: ${JSON.stringify(decl)} → ${expected.join(",")}`, () => {
    const { fields, error } = parseFormatDecl(decl);
    assert.equal(error, null);
    assert.deepEqual(fields.map(f => f.key), expected);
  });
}

for (const [decl, message] of DECLARATION_ERROR_CASES) {
  test(`声明错误: ${JSON.stringify(decl)} → ${message}`, () => {
    const { fields, error } = parseFormatDecl(decl);
    assert.equal(fields, null);
    assert.ok(error && error.includes(message), `实际错误: ${error}`);
  });
}

// ---------------------------------------------------------------------------
// 行分词 / 行级解析 (parseImportText)
// ---------------------------------------------------------------------------

// 表单快照: 每行任务的基线, 行内列覆盖它, 空列回退它
const BASE = {
  m3u8_input: "https://form.example/x.m3u8",
  output: "output.ts",
  base_url: null,
  workers: 10,
  retries: 3,
  timeout: 5,
  proxy: null,
  headers: null,
  key_param: null,
  segments: "10-20",
  resolution: null,
  no_merge: false,
  keep_temp: false,
  no_disk: false,
  upload: {
    type: "yunpan",
    token: "form-token",
    ondup: "overwrite",
    max_retries: 5,
    delete_after_upload: true,
  },
};

const TOKENIZE_CASES = [
  ["movie1 https://e.com/1.m3u8", ["movie1", "https://e.com/1.m3u8"]],
  ["  movie1   https://e.com/1.m3u8  ", ["movie1", "https://e.com/1.m3u8"]],
  ["movie1\thttps://e.com/1.m3u8", ["movie1", "https://e.com/1.m3u8"]],
  ["a b c", ["a", "b", "c"]],
];

for (const [line, expected] of TOKENIZE_CASES) {
  test(`分词: ${JSON.stringify(line)}`, () => {
    const { tokens, error } = tokenizeLine(line);
    assert.equal(error, null);
    assert.deepEqual(tokens, expected);
  });
}

test("默认声明: 两列 txt 映射为 path + url", () => {
  const { declError, tasks, errors } = parseImportText(
    "movie1 https://e.com/1.m3u8\nmovie2 https://e.com/2.m3u8", "", BASE);
  assert.equal(declError, null);
  assert.deepEqual(errors, []);
  assert.equal(tasks.length, 2);
  assert.equal(tasks[0].m3u8_input, "https://e.com/1.m3u8");
  assert.equal(tasks[0].upload.path, "movie1");
  assert.equal(tasks[0].line, 1);
  // 未覆盖的字段全部沿用表单
  assert.equal(tasks[0].output, "output.ts");
  assert.equal(tasks[0].workers, 10);
  assert.equal(tasks[1].upload.path, "movie2");
  assert.equal(tasks[1].line, 2);
});

test("列顺序自由: url,path 颠倒也正确", () => {
  const { tasks } = parseImportText("https://e.com/1.m3u8 movie1", "url,path", BASE);
  assert.equal(tasks.length, 1);
  assert.equal(tasks[0].m3u8_input, "https://e.com/1.m3u8");
  assert.equal(tasks[0].upload.path, "movie1");
});

test("行号: 空行跳过但行号仍按原文计", () => {
  const { tasks, errors } = parseImportText(
    "a https://e.com/1.m3u8\n\n\nb https://e.com/2.m3u8", "", BASE);
  assert.deepEqual(errors, []);
  assert.deepEqual(tasks.map(t => t.line), [1, 4]);
});

test("列数多于声明 → 该行错误", () => {
  const { tasks, errors } = parseImportText("a https://e.com/1.m3u8 extra", "", BASE);
  assert.deepEqual(tasks, []);
  assert.equal(errors.length, 1);
  assert.equal(errors[0].line, 1);
  assert.match(errors[0].reason, /列数超出/);
});

test("列数少于声明 → 尾部空列回退表单", () => {
  const { tasks, errors } = parseImportText("a https://e.com/1.m3u8", "path,url,segments", BASE);
  assert.deepEqual(errors, []);
  assert.equal(tasks[0].segments, "10-20");  // BASE 的值
});

test("缺必填列 → 行级错误, 字段名可回显", () => {
  const onlyPath = parseImportText("a", "", BASE);
  assert.equal(onlyPath.tasks.length, 0);
  assert.equal(onlyPath.errors[0].field, "url");
  assert.match(onlyPath.errors[0].reason, /缺少 URL/);

  const onlyUrl = parseImportText("https://e.com/1.m3u8", "url,path", BASE);
  assert.equal(onlyUrl.errors[0].field, "path");
  assert.match(onlyUrl.errors[0].reason, /缺少远程路径/);
});

test("URL 语法非法 → 行级错误 (复用 validateM3u8Source 文案)", () => {
  const { errors } = parseImportText("a hhttps://e.com/1.m3u8", "", BASE);
  assert.equal(errors.length, 1);
  assert.equal(errors[0].field, "url");
  assert.match(errors[0].reason, /协议不支持/);
});

test("声明错误 → declError, 不产生任务", () => {
  const { declError, tasks } = parseImportText("a https://e.com/1.m3u8", "path,url,foo", BASE);
  assert.match(declError, /未知字段: foo/);
  assert.deepEqual(tasks, []);
});

// ---------------------------------------------------------------------------
// 引号与转义 (ticket 03)
// ---------------------------------------------------------------------------

const QUOTE_CASES = [
  // 引号包住含空格的值
  [`movie "my movie.ts"`, ["movie", "my movie.ts"]],
  // 引号可从 token 中间开始, 相邻片段拼接
  [`abc"d e"`, ["abcd e"]],
  [`x-"a b"-y`, ["x-a b-y"]],
  [`"a""b"`, ["ab"]],
  // 空值: 用于跳过中间列
  [`a b "" c`, ["a", "b", "", "c"]],
  // 引号内四种转义
  [`"a\\"b"`, ['a"b']],
  [`"a\\\\b"`, ["a\\b"]],
  [`"a\\nb"`, ["a\nb"]],
  [`"a\\tb"`, ["a\tb"]],
  // 引号内保留首尾空格 (不做 trim)
  [`" a b "`, [" a b "]],
  // 引号外反斜杠原样保留 (Windows 路径 / 正则不被吃)
  [`C:\\tmp\\x`, ["C:\\tmp\\x"]],
  // 引号内 \\ 才是字面反斜杠 (\t 是转义): 输入 "C:\\\\tmp\\\\x" → C:\\tmp\\x
  [`"C:\\\\tmp\\\\x"`, ["C:\\tmp\\x"]],
];

for (const [line, expected] of QUOTE_CASES) {
  test(`引号分词: ${JSON.stringify(line)}`, () => {
    const { tokens, error } = tokenizeLine(line);
    assert.equal(error, null);
    assert.deepEqual(tokens, expected);
  });
}

const UNCLOSED_QUOTE_CASES = [
  [`"abc`, "引号未闭合"],
  [`a "b c`, "引号未闭合"],
  [`a "b\\" c`, "引号未闭合"],   // 转义过的引号不闭合
];

for (const [line, message] of UNCLOSED_QUOTE_CASES) {
  test(`未闭合引号: ${JSON.stringify(line)}`, () => {
    const { tokens, error } = tokenizeLine(line);
    assert.deepEqual(tokens, []);
    assert.match(error, new RegExp(message));
  });
}

test("空引号列 = 空值 → 回退表单 (可跳过中间列)", () => {
  const { tasks, errors } = parseImportText(
    'm1 https://e.com/1.m3u8 "" 100-200',
    "path,url,access_token,segments", BASE);
  assert.deepEqual(errors, []);
  assert.equal(tasks[0].upload.token, "form-token");  // 空 → 表单值
  assert.equal(tasks[0].segments, "100-200");
});

test("引号内含空格的值按原样进入任务", () => {
  const { tasks, errors } = parseImportText(
    'm1 https://e.com/1.m3u8 "my movie.ts"',
    "path,url,output", BASE);
  assert.deepEqual(errors, []);
  assert.equal(tasks[0].output, "my movie.ts");
});

test("未闭合引号 → 该行错误, 不产生任务", () => {
  const { tasks, errors } = parseImportText(
    'm1 https://e.com/1.m3u8 "oops\nm2 https://e.com/2.m3u8 out.ts',
    "path,url,output", BASE);
  assert.deepEqual(tasks.map(t => t.upload.path), ["m2"]);
  assert.equal(errors.length, 1);
  assert.equal(errors[0].line, 1);
  assert.match(errors[0].reason, /引号未闭合/);
});

// ---------------------------------------------------------------------------
// 全字段逐行覆盖 (ticket 02)
// ---------------------------------------------------------------------------

const ALL_FIELDS_DECL = "url,path,output,base_url,workers,retries,timeout,proxy,"
  + "key_param,segments,resolution,no_merge,keep_temp,no_disk,"
  + "access_token,upload_ondup,upload_retries,upload_delete";

test("18 个字段全部映射到接口字段 (含类型转换)", () => {
  const line = "https://e.com/1.m3u8 /remote/m1 out.ts https://cdn.example/ "
    + "8 2 9 http://127.0.0.1:7890 k=v 1-2,5 854x480 false true false TOK-1 newcopy 7 false";
  const { tasks, errors } = parseImportText(line, ALL_FIELDS_DECL, BASE);
  assert.deepEqual(errors, []);
  const t = tasks[0];
  assert.equal(t.m3u8_input, "https://e.com/1.m3u8");
  assert.equal(t.upload.path, "/remote/m1");
  assert.equal(t.output, "out.ts");
  assert.equal(t.base_url, "https://cdn.example/");
  assert.equal(t.workers, 8);
  assert.equal(t.retries, 2);
  assert.equal(t.timeout, 9);
  assert.equal(t.proxy, "http://127.0.0.1:7890");
  assert.equal(t.key_param, "k=v");
  assert.equal(t.segments, "1-2,5");
  assert.equal(t.resolution, "854x480");
  assert.equal(t.no_merge, false);
  assert.equal(t.keep_temp, true);
  assert.equal(t.no_disk, false);
  assert.equal(t.upload.type, "yunpan");
  assert.equal(t.upload.token, "TOK-1");
  assert.equal(t.upload.ondup, "newcopy");
  assert.equal(t.upload.max_retries, 7);
  assert.equal(t.upload.delete_after_upload, false);
});

test("别名列名归一后照样生效", () => {
  const { tasks, errors } = parseImportText(
    "https://e.com/1.m3u8 /remote/m1 out.ts k=v",
    "m3u8,upload,out,keyparam", BASE);
  assert.deepEqual(errors, []);
  assert.equal(tasks[0].m3u8_input, "https://e.com/1.m3u8");
  assert.equal(tasks[0].upload.path, "/remote/m1");
  assert.equal(tasks[0].output, "out.ts");
  assert.equal(tasks[0].key_param, "k=v");
});

test("布尔: 显式 false 覆盖表单勾选, 留空不覆盖", () => {
  const base = { ...BASE, no_merge: true, keep_temp: true };
  const explicitFalse = parseImportText("m1 https://e.com/1.m3u8 false", "path,url,no_merge", base);
  assert.equal(explicitFalse.tasks[0].no_merge, false);
  assert.equal(explicitFalse.tasks[0].keep_temp, true);

  const empty = parseImportText('m1 https://e.com/1.m3u8 ""', "path,url,no_merge", base);
  assert.equal(empty.tasks[0].no_merge, true);  // 回退表单
});

test("布尔转换失败 → 行级错误", () => {
  const { tasks, errors } = parseImportText("m1 https://e.com/1.m3u8 maybe", "path,url,no_merge", BASE);
  assert.deepEqual(tasks, []);
  assert.equal(errors[0].field, "no_merge");
  assert.match(errors[0].reason, /不是合法布尔值/);
});

test("整数转换失败 → 行级错误", () => {
  const { tasks, errors } = parseImportText("m1 https://e.com/1.m3u8 8x", "path,url,workers", BASE);
  assert.deepEqual(tasks, []);
  assert.equal(errors[0].field, "workers");
  assert.match(errors[0].reason, /不是合法整数/);
});

test("清晰度上限逐行校验", () => {
  const { tasks, errors } = parseImportText("m1 https://e.com/1.m3u8 480P", "path,url,resolution", BASE);
  assert.deepEqual(errors, []);
  assert.equal(tasks[0].resolution, "480P");

  const bad = parseImportText("m1 https://e.com/1.m3u8 480", "path,url,resolution", BASE);
  assert.equal(bad.errors[0].field, "resolution");
  assert.match(bad.errors[0].reason, /清晰度上限格式无效/);
});

test("path 整体替换表单远程目录 (不复用表单 path)", () => {
  const base = { ...BASE, upload: { ...BASE.upload, path: "/form/dir/" } };
  const { tasks } = parseImportText("m1 https://e.com/1.m3u8", "path,url", base);
  assert.equal(tasks[0].upload.path, "m1");
  assert.equal(tasks[0].upload.token, "form-token");  // 其它上传项仍取表单
});

test("lineTokenCount: 只数行内给了非空 access_token 的行", () => {
  const { tasks, lineTokenCount, errors } = parseImportText(
    'm1 https://e.com/1.m3u8 T1\nm2 https://e.com/2.m3u8 ""\nm3 https://e.com/3.m3u8 T3',
    "path,url,access_token", BASE);
  assert.deepEqual(errors, []);
  assert.equal(tasks.length, 3);
  assert.equal(lineTokenCount, 2);
  assert.equal(tasks[1].upload.token, "form-token");
});

test("同批多行互不干扰 (深拷贝 upload)", () => {
  const { tasks } = parseImportText(
    "m1 https://e.com/1.m3u8 T1\nm2 https://e.com/2.m3u8 T2",
    "path,url,access_token", BASE);
  assert.equal(tasks[0].upload.token, "T1");
  assert.equal(tasks[1].upload.token, "T2");
  assert.notEqual(tasks[0].upload, tasks[1].upload);
  assert.notEqual(tasks[0].upload, BASE.upload);
});

// ---------------------------------------------------------------------------
// 布尔值全集 (spec §5: 六真六假) + 引号错误的字段回显
// ---------------------------------------------------------------------------

const BOOL_TRUE_VALUES = ["true", "1", "yes", "on", "y", "t", "TRUE", "Yes"];
const BOOL_FALSE_VALUES = ["false", "0", "no", "off", "n", "f", "FALSE", "No"];

for (const v of BOOL_TRUE_VALUES) {
  test(`布尔真值: ${v}`, () => {
    const { tasks, errors } = parseImportText(
      `m1 https://e.com/1.m3u8 ${v}`, "path,url,no_merge", { ...BASE, no_merge: false });
    assert.deepEqual(errors, []);
    assert.equal(tasks[0].no_merge, true);
  });
}

for (const v of BOOL_FALSE_VALUES) {
  test(`布尔假值: ${v}`, () => {
    const { tasks, errors } = parseImportText(
      `m1 https://e.com/1.m3u8 ${v}`, "path,url,no_merge", { ...BASE, no_merge: true });
    assert.deepEqual(errors, []);
    assert.equal(tasks[0].no_merge, false);  // 显式 false 覆盖表单勾选
  });
}

test("未闭合引号的错误回显出错列的字段名", () => {
  const { tasks, errors } = parseImportText(
    'm1 https://e.com/1.m3u8 "oops', "path,url,output", BASE);
  assert.deepEqual(tasks, []);
  assert.equal(errors[0].field, "output");
  assert.match(errors[0].reason, /引号未闭合/);
});

// ---------------------------------------------------------------------------
// 字段 chips 的反选: declaredFieldKeys (已选状态) + removeFormatField (移除)
// spec: .scratch/batch-import-format/spec.md §「chips 反选」
// ---------------------------------------------------------------------------

// [声明, 期望的已选 key 序列] —— 空声明 ≡ 默认 path url, 未知列名不算已选
const DECLARED_KEYS_CASES = [
  ["", ["path", "url"]],
  ["   ", ["path", "url"]],
  [",,", ["path", "url"]],
  ["path,url,segments", ["path", "url", "segments"]],
  ["PATH  access-token , url", ["path", "access_token", "url"]],
  ["m3u8_input,upload", ["url", "path"]],
  ["path,url,foo", ["path", "url"]],          // 未知列名不点亮任何 chip
  ["path,url,url", ["path", "url"]],          // 重复列只算一次
];

for (const [decl, expected] of DECLARED_KEYS_CASES) {
  test(`已选列: ${JSON.stringify(decl)} → ${expected.join(",")}`, () => {
    assert.deepEqual(declaredFieldKeys(decl), expected);
  });
}

// [声明, 被点的 key, 期望结果] —— 结果仍能被解析器接受 (必填缺失除外)
const REMOVE_CASES = [
  ["path url", "url", "path"],
  ["path,url,segments", "url", "path segments"],
  ["url,path", "path", "url"],
  ["path url", "segments", "path url"],        // 不在声明里 → 原文不动
  ["path,m3u8_input", "url", "path"],          // 别名也算同一字段
  ["path url foo", "url", "path foo"],         // 未知列名原样保留 (错误继续可见)
  ["PATH  URL", "url", "PATH"],                // 只删目标列, 其它列保留原写法
  ["path url url", "url", "path"],             // 重复列一起清掉
  ["", "url", "path"],                          // 空声明按默认两列展开后再删
  [",,", "path", "url"],
  ["path url", "nope", "path url"],            // 未知 key → 原文不动
  [null, "url", "path"],
];

for (const [decl, key, expected] of REMOVE_CASES) {
  test(`移除列: ${JSON.stringify(decl)} - ${key} → ${JSON.stringify(expected)}`, () => {
    assert.equal(removeFormatField(decl, key), expected);
  });
}

test("移除后仍是合法声明 (必填保留时)", () => {
  const decl = removeFormatField("path,url,segments,workers", "segments");
  const { fields, error } = parseFormatDecl(decl);
  assert.equal(error, null);
  assert.deepEqual(fields.map(f => f.key), ["path", "url", "workers"]);
});

test("移除必填列 → 解析器报缺少必填 (与手打同样文案)", () => {
  const { fields, error } = parseFormatDecl(removeFormatField("path url", "url"));
  assert.equal(fields, null);
  assert.match(error, /缺少必填字段: url/);
});

test("反选是自反的: 移除再插回得到同一组列", () => {
  const decl = "path,url,segments";
  const off = removeFormatField(decl, "segments");
  const on = off + " segments";
  assert.deepEqual(declaredFieldKeys(on), declaredFieldKeys(decl));
});

// 「已选」的列必须在文本里真的存在: 空声明插入新列前要先写实默认两列
const MATERIALIZE_CASES = [
  ["", "path url"],
  ["   ", "path url"],
  [",,", "path url"],
  [null, "path url"],
  ["path,url", "path,url"],            // 已有内容一字不改 (保留用户的写法)
  [" path ", " path "],
];

for (const [decl, expected] of MATERIALIZE_CASES) {
  test(`写实声明: ${JSON.stringify(decl)} → ${JSON.stringify(expected)}`, () => {
    assert.equal(materializeFormatDecl(decl), expected);
  });
}

test("空声明插入新列不会挤掉默认两列", () => {
  const seeded = materializeFormatDecl("");
  const { fields, error } = parseFormatDecl(seeded + " segments");
  assert.equal(error, null);
  assert.deepEqual(fields.map(f => f.key), ["path", "url", "segments"]);
});
