"""个人 Wiki：项目、知识、方法与适用条件，带来源与版本。

- 每条笔记有 `confidence`（fact / guess / stale）与 `visibility`（shared / private）。
- 默认检索只看 shared；私人笔记要显式 include_private，且永不进外发载荷。
- 过期结论不删除，标 stale 并指向替代条目；错误可以撤回（retract）。
- 检索是本地 BM25（标准库实现），不引入第三个模型。

文件格式：`wiki/<slug>.md`，开头是 `---` 包围的 key: value 头。
"""
from __future__ import annotations

import math
import os
import re
import time
from collections import Counter

HEADER = ("title", "source", "version", "confidence", "visibility", "tags", "updated", "retired")


def _tokens(text: str) -> list[str]:
    text = text.lower()
    words = re.findall(r"[a-z0-9_]+", text)
    cjk = re.findall(r"[\u4e00-\u9fff]", text)
    grams = ["".join(cjk[i:i + 2]) for i in range(max(0, len(cjk) - 1))]
    return words + grams


class Wiki:
    def __init__(self, root: str):
        self.root = root
        os.makedirs(root, exist_ok=True)

    # ------------------------------------------------------------ io
    def _path(self, slug: str) -> str:
        slug = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]", "-", slug)[:80]
        return os.path.join(self.root, f"{slug}.md")

    def write(self, slug: str, title: str, body: str, *, source: str = "",
              version: str = "1", confidence: str = "fact",
              visibility: str = "shared", tags: str = "") -> str:
        assert confidence in ("fact", "guess", "stale")
        assert visibility in ("shared", "private")
        p = self._path(slug)
        head = ["---", f"title: {title}", f"source: {source}", f"version: {version}",
                f"confidence: {confidence}", f"visibility: {visibility}",
                f"tags: {tags}", f"updated: {int(time.time())}", "---", ""]
        with open(p, "w", encoding="utf-8") as f:
            f.write("\n".join(head) + body.strip() + "\n")
        return p

    def read(self, slug: str) -> dict | None:
        p = self._path(slug)
        if not os.path.exists(p):
            return None
        raw = open(p, encoding="utf-8").read()
        meta, body = {}, raw
        if raw.startswith("---"):
            parts = raw.split("---", 2)
            if len(parts) >= 3:
                for line in parts[1].strip().splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        meta[k.strip()] = v.strip()
                body = parts[2].strip()
        return {"slug": slug, "meta": meta, "body": body, "path": p,
                "visibility": meta.get("visibility", "shared"),
                "confidence": meta.get("confidence", "fact")}

    def all(self, *, include_private: bool = False) -> list[dict]:
        out = []
        for f in sorted(os.listdir(self.root)):
            if not f.endswith(".md"):
                continue
            n = self.read(f[:-3])
            if not n:
                continue
            if n["visibility"] == "private" and not include_private:
                continue
            out.append(n)
        return out

    # ------------------------------------------------------------ lifecycle
    def supersede(self, old: str, new: str, reason: str = "") -> None:
        n = self.read(old)
        if not n:
            raise KeyError(old)
        self.write(old, n["meta"].get("title", old), n["body"],
                   source=n["meta"].get("source", ""), version=n["meta"].get("version", "1"),
                   confidence="stale", visibility=n["visibility"],
                   tags=n["meta"].get("tags", ""))
        with open(self._path(old), "a", encoding="utf-8") as f:
            f.write(f"\n\n> 已被 `{new}` 取代。{reason}\n")

    def retract(self, slug: str, reason: str = "") -> None:
        n = self.read(slug)
        if not n:
            raise KeyError(slug)
        self.write(slug, n["meta"].get("title", slug), n["body"] + f"\n\n> 已撤回：{reason}",
                   source=n["meta"].get("source", ""), version=n["meta"].get("version", "1"),
                   confidence="stale", visibility=n["visibility"],
                   tags=n["meta"].get("tags", ""))

    # ------------------------------------------------------------ search
    def search(self, query: str, k: int = 5, *, include_private: bool = False) -> list[dict]:
        docs = self.all(include_private=include_private)
        if not docs:
            return []
        qtok = _tokens(query)
        if not qtok:
            return []
        df = Counter()
        toks = []
        for d in docs:
            t = _tokens(d["meta"].get("title", "") + " " + d["body"])
            toks.append(t)
            for w in set(t):
                df[w] += 1
        N = len(docs)
        avg = sum(len(t) for t in toks) / max(1, N)
        scored = []
        for d, t in zip(docs, toks):
            tf = Counter(t)
            s = 0.0
            for w in qtok:
                if not tf.get(w):
                    continue
                idf = math.log(1 + (N - df[w] + 0.5) / (df[w] + 0.5))
                s += idf * (tf[w] * 2.2) / (tf[w] + 1.2 * (0.25 + 0.75 * len(t) / max(avg, 1e-9)))
            if s > 0:
                scored.append({**{kk: d[kk] for kk in ("slug", "confidence", "visibility")},
                               "title": d["meta"].get("title", d["slug"]),
                               "snippet": d["body"][:160].replace("\n", " "),
                               "score": round(s, 3)})
        scored.sort(key=lambda x: -x["score"])
        return scored[:k]

    def context(self, query: str, *, k: int = 3, max_chars: int = 600) -> str:
        """给提示词用的紧凑片段；标注来源与置信度，不塞全文。"""
        hits = self.search(query, k=k)
        if not hits:
            return ""
        lines, used = [], 0
        for h in hits:
            line = f"- [{h['confidence']}] {h['title']}：{h['snippet']}"
            if used + len(line) > max_chars:
                break
            lines.append(line)
            used += len(line)
        return "\n".join(lines)
