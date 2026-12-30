"""知识库 SQLite/sqlite-vec 回归。

不联网：默认使用离线哈希向量；装了 ``sqlite_vec`` 时走 vec0，没装时走
SQLite 分块 + Python 余弦。两种后端的接口/结果形状必须一致。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.agent_platform.knowledge import KnowledgeIndex  # noqa: E402
from app.agent_platform.models import KnowledgeBase, KnowledgeDoc  # noqa: E402

FAILS: list[str] = []
TMP = ROOT / ".kb_vec_test"


def check(name: str, got, want=True) -> None:
    ok = (got == want) if not callable(want) else bool(want(got))
    print(f"  {'OK ' if ok else '!! '} {name}: {got!r}")
    if not ok:
        FAILS.append(name)


def _bases() -> list[KnowledgeBase]:
    return [KnowledgeBase(
        id="kb-base", name="GIS 规范", docs=[
            KnowledgeDoc(id="d1", title="GeoServer 发布流程",
                         text="GeoServer 发布前先建工作区，再建数据存储，最后发布图层。"
                              "WFS 查询要带类型名和 bbox。",
                         tags=["GeoServer", "发布"]),
            KnowledgeDoc(id="d2", title="缓冲区距离口径",
                         text="缓冲区距离单位默认米；在投影坐标系下按米计算，"
                              "经纬度数据要先投影。",
                         tags=["缓冲区", "距离"]),
            KnowledgeDoc(id="d3", title="应急避难场所选址",
                         text="候选点要有容量字段，按服务半径筛选，再排除风险源。",
                         tags=["应急", "选址"]),
        ])]


def main() -> int:
    shutil.rmtree(TMP, ignore_errors=True)
    print("[1] SQLite 索引 + 混合召回")
    ki = KnowledgeIndex(_bases(), root=TMP)
    st = ki.status()
    check("后端不是纯词法", st["backend"] in ("sqlite-vec", "sqlite-numpy"), True)
    check("数据库已建立", (TMP / "knowledge.db").is_file(), True)
    check("文档已入库", st["docs"], 3)
    check("分块已入库", st["chunks"] >= 3, True)
    hit = ki.search("GeoServer 发布 WFS")[0]
    check("命中发布文档", hit.doc_id, "d1")
    check("命中标题", "GeoServer" in hit.title, True)
    check("有片段", bool(hit.snippet), True)
    check("分数有界", 0.0 <= hit.score <= 1.01, True)

    print("[2] 词法精确术语兜底")
    hit2 = ki.search("缓冲区距离单位")[0]
    check("命中缓冲区口径", hit2.doc_id, "d2")

    print("[3] 关闭重开仍可检索")
    ki.close()
    ki2 = KnowledgeIndex(_bases(), root=TMP)
    check("重开命中", ki2.search("应急 选址")[0].doc_id, "d3")
    check("重开状态有分块", ki2.status()["chunks"] >= 3, True)

    print("[4] 文档更新/删除同步")
    changed = _bases()
    changed[0].docs = [
        KnowledgeDoc(id="d1", title="GeoServer 发布流程（新版）",
                     text="新版流程：先申请工作区，再发布；旧流程已作废。",
                     tags=["GeoServer"]),
    ]
    ki2.replace(changed)
    check("新内容命中", ki2.search("新版流程 工作区")[0].doc_id, "d1")
    check("被删文档不再命中", ki2.search("应急 避难 选址"), [])
    check("被删分块已清理", ki2.status()["chunks"] < 3, True)

    print("[5] 运行时新增文档")
    doc = ki2.add_doc("kb-base", "坐标系统", "统一投影到 CGCS2000 3 度带。",
                      tags=["CRS"])
    check("新增有 id", bool(doc.id), True)
    check("新增可检索", ki2.search("CGCS2000 投影")[0].doc_id, doc.id)
    ki2.close()
    shutil.rmtree(TMP, ignore_errors=True)

    print()
    if FAILS:
        print("失败：" + "；".join(FAILS))
        return 1
    print("结论: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
