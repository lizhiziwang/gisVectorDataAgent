"""本地知识库：SQLite 文档/分块 + sqlite-vec 向量召回。

设计取舍
--------
- **文档与分块落 SQLite**：``data/knowledge.db``。平台配置里的 ``knowledge_bases``
  仍是用户编辑的权威副本，启动/保存时同步到 SQLite，DB 丢了可以重建。
- **优先 sqlite-vec**：检测到 ``sqlite_vec`` 扩展时创建 ``vec0`` 虚表，按向量
  kNN 召回；没装扩展时退回「SQLite 分块 + NumPy/Python 余弦」，功能不缺失，
  只是把向量距离计算放在 Python 里。状态经 ``status()`` 暴露给管理页。
- **离线 embedding**：默认用稳定哈希构造 384 维词法向量（中文 2~4 字 n-gram、
  英文词），不联网、不依赖模型；同一接口以后可换成真实 embedding。
- **混合排序**：向量相似度 + 词法重合。短规范/字段口径类文档，纯向量容易把
  「GeoServer」和「发布」拆散，词法加权能兜住精确术语。
- **有界上下文**：``context()`` 仍截断到调用方预算，不把整库塞进提示词。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import KnowledgeBase, KnowledgeDoc, new_id

#: 向量维度。sqlite-vec 虚表维度在建库时固定，改这个值会触发重建。
DIM = max(64, min(1024, int(os.environ.get("GIS_AGENT_KB_DIM", "384") or 384)))
CHUNK_SIZE = 560
CHUNK_OVERLAP = 80
VECTOR_K = 40
VECTOR_WEIGHT = 0.72
LEXICAL_WEIGHT = 0.28
#: 可选：把 sqlite-vec 的 Python 包 + vec0.dll 放在仓库 vendor/ 下，免安装也能启用。
VENDOR = Path(__file__).resolve().parents[2] / "vendor"


@dataclass
class KnowledgeHit:
    kb_id: str
    kb_name: str
    doc_id: str
    title: str
    snippet: str
    score: float

    def to_dict(self) -> dict:
        return {"kb_id": self.kb_id, "kb_name": self.kb_name,
                "doc_id": self.doc_id, "title": self.title,
                "snippet": self.snippet, "score": round(self.score, 3)}


def _tokens(text: str) -> list[str]:
    text = (text or "").lower()
    out: list[str] = []
    for word in re.findall(r"[a-z][a-z0-9_\-]{1,}", text):
        out.append(word)
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        for n in (2, 3, 4):
            out.extend(run[i:i + n] for i in range(max(0, len(run) - n + 1)))
    return out


def _fingerprint(kb: KnowledgeBase, doc: KnowledgeDoc) -> str:
    blob = json.dumps([kb.id, doc.title, doc.tags, doc.text],
                      ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]


def _chunks(text: str) -> list[str]:
    """按段落/句号切块，块间留一点重叠，避免答案被切断。"""
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    out: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(n, start + CHUNK_SIZE)
        if end < n:
            cut = max(text.rfind("\n", start, end),
                      text.rfind("。", start, end),
                      text.rfind("；", start, end),
                      text.rfind(". ", start, end))
            if cut > start + CHUNK_SIZE // 2:
                end = cut + 1
        piece = text[start:end].strip()
        if piece:
            out.append(piece)
        if end >= n:
            break
        start = max(start + 1, end - CHUNK_OVERLAP)
    return out


def _hash_vector(text: str) -> list[float]:
    """稳定哈希向量：不依赖进程 hash 随机化，跨重启可复现。"""
    vec = [0.0] * DIM
    counts: dict[str, int] = {}
    for token in _tokens(text):
        counts[token] = counts.get(token, 0) + 1
    for token, count in counts.items():
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % DIM
        sign = 1.0 if digest[4] & 1 else -1.0
        # 对数抑制长文档里的高频词，保留稀有术语的区分度
        vec[idx] += sign * (1.0 + math.log1p(count))
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 1e-12:
        return vec
    return [x / norm for x in vec]


def _pack(vec: list[float]) -> bytes:
    return struct.pack("<%df" % len(vec), *vec)


def _unpack(blob: bytes, dim: int) -> list[float]:
    if not blob:
        return [0.0] * dim
    try:
        return list(struct.unpack("<%df" % dim, blob[:dim * 4]))
    except Exception:                       # noqa: BLE001
        return [0.0] * dim


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    # 写入时已归一化，这里仍按一般情况算，方便以后换 embedding
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 1e-12 and nb > 1e-12 else 0.0


def _snippet(text: str, q_set: set[str], size: int = 220) -> str:
    text = (text or "").strip().replace("\r", "")
    if len(text) <= size:
        return text
    best, best_hit = 0, 0
    for start in range(0, max(1, len(text) - size), 40):
        window = text[start:start + size]
        hit = sum(1 for token in q_set if token in window)
        if hit > best_hit:
            best, best_hit = start, hit
    return ("…" if best else "") + text[best:best + size].strip() + "…"


class KnowledgeIndex:
    def __init__(self, bases: list[KnowledgeBase] | None = None,
                 root: Path | str | None = None):
        self.bases: list[KnowledgeBase] = list(bases or [])
        self.root = Path(root) if root else None
        self.db_path = (self.root / "knowledge.db") if self.root else None
        self.backend = "lexical"
        self.vec_error = ""
        self.db_error = ""
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._vec = False
        self._db_failed = False
        self._open()
        self.replace(self.bases)

    # ------------------------------------------------------------ 生命周期
    def _open(self) -> None:
        try:
            if self.root is not None:
                self.root.mkdir(parents=True, exist_ok=True)
            target = str(self.db_path) if self.db_path is not None else ":memory:"
            conn = sqlite3.connect(target, timeout=5.0,
                                   check_same_thread=False)
            self._conn = conn
            self._init_schema()
            self.backend = "sqlite-vec" if self._vec else "sqlite-numpy"
        except Exception as e:                  # noqa: BLE001
            self.db_error = f"知识库数据库不可用：{e}"
            self._close_conn()
            self.backend = "lexical"

    def _close_conn(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:                   # noqa: BLE001
                pass

    def _init_schema(self) -> None:
        conn = self._conn
        if conn is None:
            return
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS kb_docs (
                id TEXT PRIMARY KEY,
                kb_id TEXT NOT NULL,
                kb_name TEXT NOT NULL,
                title TEXT NOT NULL,
                tags TEXT NOT NULL,
                text TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS kb_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                kb_id TEXT NOT NULL,
                kb_name TEXT NOT NULL,
                title TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                text TEXT NOT NULL,
                embedding BLOB NOT NULL,
                dim INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc
                ON kb_chunks(doc_id);
            CREATE TABLE IF NOT EXISTS kb_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
        """)
        meta = {str(k): str(v) for k, v in
                conn.execute("SELECT key, value FROM kb_meta").fetchall()}
        old_dim = int(meta.get("dim") or 0)
        engine = str(meta.get("engine") or "")
        self._vec = self._load_vec(conn)
        if self._vec:
            if (old_dim and old_dim != DIM) or engine != "vec":
                self._clear_index()
            try:
                conn.execute(
                    f"CREATE VIRTUAL TABLE IF NOT EXISTS kb_vec "
                    f"USING vec0(embedding float[{DIM}])")
                conn.execute("INSERT OR REPLACE INTO kb_meta(key, value) "
                             "VALUES ('engine', 'vec')")
                conn.execute("INSERT OR REPLACE INTO kb_meta(key, value) "
                             "VALUES ('dim', ?)", (str(DIM),))
                conn.commit()
            except Exception as e:              # noqa: BLE001
                self.vec_error = f"sqlite-vec 虚表创建失败：{e}"
                self._vec = False
                self._clear_index()
                try:
                    conn.execute("INSERT OR REPLACE INTO kb_meta(key, value) "
                                 "VALUES ('engine', 'numpy')")
                    conn.commit()
                except Exception:               # noqa: BLE001
                    pass
        if not self._vec:
            # 没有向量扩展也保留分块/向量 BLOB，由 Python 余弦兜底；标记 engine，
            # 以后装上 sqlite-vec 时触发一次全量重建。
            try:
                conn.execute("INSERT OR REPLACE INTO kb_meta(key, value) "
                             "VALUES ('engine', 'numpy')")
                conn.commit()
            except Exception:                   # noqa: BLE001
                pass

    def _load_vec(self, conn: sqlite3.Connection) -> bool:
        if os.environ.get("GIS_AGENT_DISABLE_SQLITE_VEC") == "1":
            return False
        try:
            conn.enable_load_extension(True)
            ext = os.environ.get("GIS_AGENT_SQLITE_VEC")
            if ext:
                conn.load_extension(ext)
            else:
                if os.name == "nt" and VENDOR.is_dir() and str(VENDOR) not in sys.path:
                    sys.path.insert(0, str(VENDOR))
                import sqlite_vec  # type: ignore
                sqlite_vec.load(conn)
            return True
        except Exception as e:                  # noqa: BLE001
            self.vec_error = f"sqlite-vec 未启用：{e}"
            return False
        finally:
            try:
                conn.enable_load_extension(False)
            except Exception:                   # noqa: BLE001
                pass

    def _clear_index(self) -> None:
        conn = self._conn
        if conn is None:
            return
        try:
            conn.execute("DROP TABLE IF EXISTS kb_vec")
        except Exception:                       # noqa: BLE001
            pass
        try:
            conn.execute("DELETE FROM kb_chunks")
            conn.execute("DELETE FROM kb_docs")
            conn.commit()
        except Exception:                       # noqa: BLE001
            pass

    def _disable_vec(self, error: str) -> None:
        self._vec = False
        self.vec_error = error
        self.backend = "sqlite-numpy"
        self._clear_index()
        try:
            self._conn.execute("INSERT OR REPLACE INTO kb_meta(key, value) "
                               "VALUES ('engine', 'numpy')")
            self._conn.commit()
        except Exception:                       # noqa: BLE001
            pass

    def close(self) -> None:
        with self._lock:
            self._close_conn()

    # ------------------------------------------------------------ 同步
    def replace(self, bases: list[KnowledgeBase]) -> None:
        self.bases = list(bases or [])
        with self._lock:
            if self._conn is None or self._db_failed:
                return
            try:
                self._sync()
                self.db_error = ""
            except Exception as e:              # noqa: BLE001
                self.db_error = f"知识库索引失败：{e}"
                self._db_failed = True

    def enabled_bases(self) -> list[KnowledgeBase]:
        return [kb for kb in self.bases if kb.enabled]

    def docs(self) -> list[tuple[KnowledgeBase, KnowledgeDoc]]:
        return [(kb, doc) for kb in self.enabled_bases() for doc in kb.docs]

    def add_doc(self, kb_id: str, title: str, text: str,
                tags: list[str] | None = None) -> KnowledgeDoc:
        for kb in self.bases:
            if kb.id == kb_id:
                doc = KnowledgeDoc(id=new_id("doc"), title=title or "未命名文档",
                                   text=text or "", tags=list(tags or []))
                kb.docs.append(doc)
                self.replace(self.bases)
                return doc
        raise KeyError(f"知识库不存在：{kb_id}")

    def _sync(self) -> None:
        conn = self._conn
        if conn is None:
            return
        wanted: dict[str, tuple[KnowledgeBase, KnowledgeDoc]] = {}
        for kb in self.enabled_bases():
            for doc in kb.docs:
                if not doc.id:
                    doc.id = new_id("doc")
                wanted[doc.id] = (kb, doc)
        existing = {str(row[0]): str(row[1]) for row in
                    conn.execute("SELECT id, fingerprint FROM kb_docs")}
        for doc_id in list(existing):
            if doc_id not in wanted:
                self._delete_doc(doc_id)
        for doc_id, (kb, doc) in wanted.items():
            fp = _fingerprint(kb, doc)
            if existing.get(doc_id) == fp:
                continue
            self._delete_doc(doc_id)
            self._insert_doc(kb, doc, fp)
        conn.commit()

    def _delete_doc(self, doc_id: str) -> None:
        conn = self._conn
        if conn is None:
            return
        if self._vec:
            ids = [int(row[0]) for row in conn.execute(
                "SELECT id FROM kb_chunks WHERE doc_id = ?", (doc_id,))]
            for rowid in ids:
                try:
                    conn.execute("DELETE FROM kb_vec WHERE rowid = ?", (rowid,))
                except Exception as e:          # noqa: BLE001
                    self._disable_vec(f"删除向量失败：{e}")
                    break
        conn.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))
        conn.execute("DELETE FROM kb_docs WHERE id = ?", (doc_id,))

    def _insert_doc(self, kb: KnowledgeBase, doc: KnowledgeDoc,
                    fingerprint: str) -> None:
        conn = self._conn
        if conn is None:
            return
        conn.execute(
            "INSERT OR REPLACE INTO kb_docs"
            "(id, kb_id, kb_name, title, tags, text, fingerprint, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (doc.id, kb.id, kb.name, doc.title,
             json.dumps(list(doc.tags or []), ensure_ascii=False),
             doc.text or "", fingerprint, time.time()))
        for index, chunk in enumerate(_chunks(doc.text)):
            embed_text = f"{doc.title}\n{' '.join(doc.tags or [])}\n{chunk}"
            vector = _hash_vector(embed_text)
            cur = conn.execute(
                "INSERT INTO kb_chunks"
                "(doc_id, kb_id, kb_name, title, chunk_index, text, embedding, dim) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc.id, kb.id, kb.name, doc.title, index, chunk,
                 _pack(vector), DIM))
            if self._vec:
                try:
                    conn.execute("INSERT INTO kb_vec(rowid, embedding) "
                                 "VALUES (?, ?)", (cur.lastrowid, _pack(vector)))
                except Exception as e:          # noqa: BLE001
                    self._disable_vec(f"写入 sqlite-vec 失败：{e}")
                    return

    # ------------------------------------------------------------ 检索
    def search(self, query: str, limit: int = 3) -> list[KnowledgeHit]:
        limit = max(1, int(limit or 3))
        q = str(query or "").strip()
        if not _tokens(q):
            return []
        with self._lock:
            if self._conn is not None and not self._db_failed:
                try:
                    hits = self._search_sqlite(q, limit)
                    if hits:
                        return hits
                except Exception as e:          # noqa: BLE001
                    self.db_error = f"向量检索失败：{e}"
                    self._db_failed = True
            return self._search_lexical(q, limit)

    def _search_sqlite(self, query: str, limit: int) -> list[KnowledgeHit]:
        conn = self._conn
        if conn is None:
            return []
        qvec = _hash_vector(query)
        rows: list[tuple[int, float, str, str, str, str, str]] = []
        if self._vec:
            k = max(VECTOR_K, limit * 8)
            raw = conn.execute(
                "SELECT rowid, distance FROM kb_vec "
                "WHERE embedding MATCH ? AND k = ?",
                (_pack(qvec), k)).fetchall()
            if raw:
                ids = [int(r[0]) for r in raw]
                dist = {int(r[0]): float(r[1]) for r in raw}
                marks = ",".join("?" for _ in ids)
                for row in conn.execute(
                        f"SELECT id, doc_id, kb_id, kb_name, title, text "
                        f"FROM kb_chunks WHERE id IN ({marks})", ids):
                    rows.append((int(row[0]), dist.get(int(row[0]), 2.0),
                                 str(row[1]), str(row[2]), str(row[3]),
                                 str(row[4]), str(row[5])))
        else:
            raw = conn.execute(
                "SELECT id, doc_id, kb_id, kb_name, title, text, embedding, dim "
                "FROM kb_chunks").fetchall()
            scored: list[tuple[float, tuple]] = []
            for row in raw:
                vec = _unpack(row[6], int(row[7] or DIM))
                scored.append((_cosine(qvec, vec), row))
            scored.sort(key=lambda x: -x[0])
            for cosine, row in scored[:max(VECTOR_K, limit * 8)]:
                rows.append((int(row[0]), max(0.0, 1.0 - cosine),
                             str(row[1]), str(row[2]), str(row[3]),
                             str(row[4]), str(row[5])))
        if not rows:
            return []
        q_tokens = set(_tokens(query))
        best: dict[str, KnowledgeHit] = {}
        for _rowid, distance, doc_id, kb_id, kb_name, title, text in rows:
            vector_score = max(0.0, 1.0 - min(float(distance), 2.0) / 2.0)
            local = set(_tokens(title + " " + text))
            lexical = (len(q_tokens & local) / max(1, len(q_tokens))
                       if q_tokens else 0.0)
            # 哈希向量会有少量伪相似；完全没有词法重合时要求更高的向量分数，
            # 避免把「应急选址」召回成毫不相关的发布文档。
            if lexical <= 0 and vector_score < 0.55:
                continue
            score = VECTOR_WEIGHT * vector_score + LEXICAL_WEIGHT * lexical
            if score <= 0:
                continue
            old = best.get(doc_id)
            if old is None or score > old.score:
                best[doc_id] = KnowledgeHit(
                    kb_id, kb_name, doc_id, title,
                    _snippet(text, q_tokens), score)
        return sorted(best.values(), key=lambda h: (-h.score, h.title))[:limit]

    def _search_lexical(self, query: str, limit: int) -> list[KnowledgeHit]:
        q_tokens = _tokens(query)
        if not q_tokens:
            return []
        q_set = set(q_tokens)
        hits: list[KnowledgeHit] = []
        for kb, doc in self.docs():
            title_tokens = set(_tokens(doc.title + " " + " ".join(doc.tags)))
            body_tokens = set(_tokens(doc.text[:6000]))
            overlap = q_set & body_tokens
            score = float(len(overlap)) + 2.0 * len(q_set & title_tokens)
            if score <= 0:
                continue
            hits.append(KnowledgeHit(kb.id, kb.name, doc.id, doc.title,
                                     _snippet(doc.text, q_set), score))
        hits.sort(key=lambda h: (-h.score, h.title))
        return hits[:limit]

    def context(self, query: str, limit: int = 3, max_chars: int = 3600) -> str:
        hits = self.search(query, limit=limit)
        if not hits:
            return ""
        parts: list[str] = []
        used = 0
        for hit in hits:
            block = f"### 知识：{hit.title}（{hit.kb_name}）\n{hit.snippet}"
            if used + len(block) > max_chars:
                block = block[: max(0, max_chars - used)]
            if block:
                parts.append(block)
                used += len(block)
            if used >= max_chars:
                break
        return "\n\n".join(parts)

    # ------------------------------------------------------------ 状态
    def status(self) -> dict[str, Any]:
        with self._lock:
            chunks = 0
            docs = 0
            if self._conn is not None:
                try:
                    docs = int(self._conn.execute(
                        "SELECT COUNT(*) FROM kb_docs").fetchone()[0])
                    chunks = int(self._conn.execute(
                        "SELECT COUNT(*) FROM kb_chunks").fetchone()[0])
                except Exception:               # noqa: BLE001
                    pass
            return {
                "backend": self.backend,
                "sqlite_vec": bool(self._vec),
                "dim": DIM,
                "db": str(self.db_path) if self.db_path else ":memory:",
                "docs": docs or len(self.docs()),
                "chunks": chunks,
                "error": self.db_error or self.vec_error,
            }
