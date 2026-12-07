// 「导出任务」弹窗的纯函数测试: node --test 'tests/js/*.test.js'
// 只测公开接口 (EXPORT_STATUSES / exportLine / exportSelection / exportFileName),
// 外加与批量导入解析器 (parseImportText) 的往返契约: 导出的 .txt 必须能原样导回.
import test from "node:test";
import assert from "node:assert/strict";

import {
  EXPORT_STATUSES,
  exportLine,
  exportSelection,
  exportFileName,
} from "../../web/js/utils/exportTasks.js";
import { parseImportText } from "../../web/js/utils/importFormat.js";

const TASKS = [
  { id: "a", status: "done", input: "https://e.com/a.m3u8", output: "a.ts", upload: "dir/a" },
  { id: "b", status: "pending", input: "https://e.com/b.m3u8", output: "b.ts", upload: null },
  { id: "c", status: "error", input: "https://e.com/c.m3u8", output: "c.ts", upload: "dir/c" },
  { id: "d", status: "pending", input: "https://e.com/d.m3u8", output: "d.ts", upload: null },
];

test("状态表覆盖后端 TaskStatus 的全部取值", () => {
  assert.deepEqual(EXPORT_STATUSES.map(s => s.value),
    ["pending", "running", "done", "error", "cancelled"]);
  // 每项都要有可展示的中文标签 (弹窗多选项上显示的就是它)
  for (const st of EXPORT_STATUSES) assert.ok(st.label && st.label !== st.value);
});

test("多选筛选: 只留选中的状态, 顺序与列表一致", () => {
  const { picked, lines } = exportSelection(TASKS, ["pending", "error"]);
  assert.deepEqual(picked.map(t => t.id), ["b", "c", "d"]);
  assert.equal(lines.length, 3);
});

test("空选择 / 无命中 → 没有任务也没有文本", () => {
  assert.deepEqual(exportSelection(TASKS, []).picked, []);
  assert.equal(exportSelection(TASKS, []).text, "");
  assert.equal(exportSelection(TASKS, ["cancelled"]).text, "");
  assert.equal(exportSelection(null, ["pending"]).text, "");
});

test("单行文本: 上传路径优先, 缺上传退回 output, 空白折叠为 _", () => {
  assert.equal(exportLine(TASKS[0]), "dir/a https://e.com/a.m3u8");
  assert.equal(exportLine(TASKS[1]), "b.ts https://e.com/b.m3u8");
  assert.equal(exportLine({ input: "u", output: "a b.ts" }), "a_b.ts u");
  assert.equal(exportLine({ input: "u" }), "output.ts u");
});

// 已完成任务的 output 是本地绝对路径: 只取 basename, 否则 txt 第一列会变成
// /Users/.../downloads/<id>/output.ts 这种本地路径, 导回后当成远程目录用
test("已完成任务: 本地绝对路径的 output 只取 basename", () => {
  assert.equal(exportLine({ input: "u", output: "/tmp/downloads/abc/output.ts" }), "output.ts u");
  assert.equal(exportLine({ input: "u", output: "C:\\downloads\\abc\\movie.ts" }), "movie.ts u");
});

test("整段文本: 每行一个任务, 末尾带换行", () => {
  const { text } = exportSelection(TASKS, ["pending"]);
  assert.equal(text, "b.ts https://e.com/b.m3u8\nd.ts https://e.com/d.m3u8\n");
});

test("往返: 导出文本用默认 path url 声明可原样解析回来", () => {
  const { text } = exportSelection(TASKS, ["pending", "done"]);
  const { declError, tasks, errors } = parseImportText(text, "", {});
  assert.equal(declError, null);
  assert.deepEqual(errors, []);
  assert.deepEqual(tasks.map(t => [t.upload.path, t.m3u8_input]), [
    ["dir/a", "https://e.com/a.m3u8"],
    ["b.ts", "https://e.com/b.m3u8"],
    ["d.ts", "https://e.com/d.m3u8"],
  ]);
});

test("文件名: 单状态用状态名, 多状态用 tasks", () => {
  assert.equal(exportFileName(["pending"], 1700000000000), "pending-1700000000000.txt");
  assert.equal(exportFileName(["pending", "done"], 1700000000000), "tasks-1700000000000.txt");
});