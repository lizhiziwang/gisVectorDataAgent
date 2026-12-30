# SQLite Vec（可选，Windows x64）

本目录是 `sqlite-vec==0.1.9` 的 `win_amd64` wheel 解包结果，供没有 pip 安装权限的
环境直接启用知识库向量检索。来源：
<https://pypi.org/project/sqlite-vec/0.1.9/#files>，
`sqlite_vec-0.1.9-py3-none-win_amd64.whl`。许可证：MIT / Apache-2.0。

`knowledge.py` 的加载顺序：

1. `GIS_AGENT_SQLITE_VEC` 指向的扩展 `.dll`；
2. 已安装的 `sqlite_vec` Python 包；
3. 本目录的 `sqlite_vec` 包（仅 Windows x64 有效）。

非 Windows / 非 x64 环境没有可用扩展时，会自动退回 SQLite 分块 + Python/NumPy
余弦，不阻塞聊天。安装 `pip install sqlite-vec` 后可以删除本目录。
