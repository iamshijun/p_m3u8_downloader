// 「导出任务」的纯函数部分: 状态表 + 单行文本 + 文件名. 无 DOM / 无网络.
//
// 数据形状明确为两项: 一组状态 (statuses: string[], 取值同后端 TaskStatus)
// 和一份任务快照数组 (tasks: [{id, status, input, output, upload}])。
// 计数、筛选项、导出文本、文件名都从这两项派生, 不额外存状态.

// 状态表是唯一权威: 弹窗的多选项和导出文件名都读它.
// value 必须与 api_server.py 的 TaskStatus 枚举一致 (pending/running/done/error/cancelled)
export const EXPORT_STATUSES = [
  { value: "pending", label: "等待中" },
  { value: "running", label: "运行中" },
  { value: "done", label: "已完成" },
  { value: "error", label: "失败" },
  { value: "cancelled", label: "已取消" },
];

// 单行文本: 与批量导入的默认格式 (path url) 一致.
// 文件名优先用上传路径; 没配上传时退回输出文件名, 且只取 basename
// (已完成任务的 output 是本地绝对路径, 直接当远程目录写进 txt 会错得离谱);
// 空白折叠为 _ 以免把两段式格式劈成三列.
export function exportLine(task) {
  const fallback = String(task.output || "").split(/[\\/]/).pop();
  const name = String(task.upload || fallback || "").trim().replace(/\s+/g, "_") || "output.ts";
  return `${name} ${task.input}`;
}

// 按状态筛选. 返回 {
//   picked: 命中的任务 (保持列表原顺序),
//   lines:  每行 txt 文本,
//   text:   拼好的整段文本 (无命中时为空串, 末尾带换行),
// }
export function exportSelection(tasks, statuses) {
  const wanted = new Set(statuses || []);
  const picked = (tasks || []).filter(t => wanted.has(t.status));
  const lines = picked.map(exportLine);
  return { picked, lines, text: lines.length ? lines.join("\n") + "\n" : "" };
}

// 文件名: 只选一种状态时用状态名, 多选用 tasks (避免 5 段状态名拼成一长串)
export function exportFileName(statuses, stamp) {
  const head = (statuses || []).length === 1 ? statuses[0] : "tasks";
  return `${head}-${stamp}.txt`;
}