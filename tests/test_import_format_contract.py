"""批量导入「导入格式(列声明)」的跨语言契约.

JS 侧的 `web/js/utils/importFormat.js` 里 `FIELD_DEFS` 是列名 → 接口字段映射的
单一权威 (弹窗 chips 从它渲染, 解析器读它)。它一旦与后端模型脱钩 (后端改名/删字段,
JS 没跟上), 前端会静默丢字段: 用户填了 `segments` 也不生效。

本用例用正则从 JS 的纯数据字面量里抽出字段表, 断言:

  1. 18 项, key / api 各自唯一;
  2. 每个 api 顶层字段 ∈ DownloadRequest.model_fields, upload.* ∈ UploadConfig.model_fields;
  3. url → m3u8_input 与 path → upload.path 必填 (与"path/url 必须指定"的契约一致);
  4. headers 不进逐行字段 (它的值里含 `;`/空格, 切分会静默误切);
  5. 别名按 lower + 去 -/_/空格 归一后互不冲突, 且每个字段自己的 key 也在别名里。

在仓库根目录运行:

    .venv/bin/python -m unittest tests.test_import_format_contract -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from api_server import DownloadRequest, UploadConfig

JS_SOURCE = Path(__file__).resolve().parent.parent / "web" / "js" / "utils" / "importFormat.js"
BLOCK_RE = re.compile(r"export const FIELD_DEFS = \[(.*?)\n\];", re.S)
ENTRY_RE = re.compile(r"\{([^{}]*)\}")
KEY_RE = re.compile(r'\bkey:\s*"([^"]+)"')
API_RE = re.compile(r'\bapi:\s*"([^"]+)"')
TYPE_RE = re.compile(r'\btype:\s*"([^"]+)"')
REQUIRED_RE = re.compile(r"\brequired:\s*(true|false)")
ALIASES_RE = re.compile(r"\baliases:\s*\[([^\]]*)\]")
LABEL_RE = re.compile(r'\blabel:\s*"([^"]+)"')
QUOTED_RE = re.compile(r'"([^"]*)"')


def canonical(name: str) -> str:
    """与 JS 的 canonicalFieldName() 同一规则: 小写 + 去掉 -/_/空白."""
    return re.sub(r"[-_\s]", "", name.strip().lower())


def load_field_defs() -> list[dict]:
    source = JS_SOURCE.read_text(encoding="utf-8")
    block = BLOCK_RE.search(source)
    if not block:
        raise AssertionError(f"{JS_SOURCE} 里找不到 `export const FIELD_DEFS = [ ... ];`")
    defs = []
    for body in ENTRY_RE.findall(block.group(1)):
        key = KEY_RE.search(body)
        api = API_RE.search(body)
        ftype = TYPE_RE.search(body)
        required = REQUIRED_RE.search(body)
        aliases = ALIASES_RE.search(body)
        label = LABEL_RE.search(body)
        if not (key and api and ftype and required and aliases and label):
            raise AssertionError(f"字段表条目字段不全: {{{body.strip()}}}")
        defs.append({
            "key": key.group(1),
            "api": api.group(1),
            "type": ftype.group(1),
            "required": required.group(1) == "true",
            "aliases": QUOTED_RE.findall(aliases.group(1)),
            "label": label.group(1),
        })
    return defs


class ImportFormatFieldTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.defs = load_field_defs()
        cls.by_key = {d["key"]: d for d in cls.defs}

    def test_field_count(self) -> None:
        self.assertEqual(len(self.defs), 18)

    def test_keys_and_apis_are_unique(self) -> None:
        self.assertEqual(len(self.by_key), len(self.defs), "key 重复")
        apis = [d["api"] for d in self.defs]
        self.assertEqual(len(set(apis)), len(apis), f"api 重复: {apis}")

    def test_api_targets_exist_on_backend_models(self) -> None:
        top_level = set(DownloadRequest.model_fields)
        upload_fields = set(UploadConfig.model_fields)
        for d in self.defs:
            api = d["api"]
            if api.startswith("upload."):
                name = api.split(".", 1)[1]
                self.assertIn(name, upload_fields, f"{d['key']} → {api} 不在 UploadConfig")
            else:
                self.assertIn(api, top_level, f"{d['key']} → {api} 不在 DownloadRequest")

    def test_required_columns(self) -> None:
        self.assertEqual({d["key"] for d in self.defs if d["required"]}, {"url", "path"})
        self.assertEqual(self.by_key["url"]["api"], "m3u8_input")
        self.assertEqual(self.by_key["path"]["api"], "upload.path")

    def test_headers_is_not_per_line(self) -> None:
        # headers 的值里含 `;` 与空格, 逐行切分会静默误切 (spec §1)
        self.assertNotIn("headers", self.by_key)
        self.assertNotIn("headers", {d["api"] for d in self.defs})
        self.assertNotIn("key_format", {d["api"] for d in self.defs})

    def test_every_field_has_a_label(self) -> None:
        for d in self.defs:
            self.assertTrue(d["label"].strip(), f"{d['key']} 缺少 label (chips 的提示语)")

    def test_types_are_known(self) -> None:
        known = {"str", "int", "bool", "url", "resolution"}
        for d in self.defs:
            self.assertIn(d["type"], known, f"{d['key']} 的类型未知: {d['type']}")

    def test_aliases_normalize_uniquely_and_cover_key(self) -> None:
        owner: dict[str, str] = {}
        for d in self.defs:
            canon_aliases = [canonical(a) for a in d["aliases"]]
            self.assertIn(
                canonical(d["key"]), canon_aliases,
                f"{d['key']} 自己的 key (归一后) 不在别名里: {d['aliases']}",
            )
            for canon in canon_aliases:
                self.assertNotIn(
                    canon, owner,
                    f"别名撞车: {canon!r} 同时属于 {owner.get(canon)} 与 {d['key']}",
                )
                owner[canon] = d["key"]


if __name__ == "__main__":
    unittest.main()
