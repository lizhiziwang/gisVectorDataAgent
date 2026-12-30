---
name: QGIS Processing 接入
description: 通过 QGIS MCP 调用 Processing 算法，处理栅格/矢量并回载结果
category: third_party
keywords: QGIS, MCP, Processing, 算法, 栅格, 矢量
---

# QGIS Processing 接入

## 适用
平台已启用「QGIS MCP」并且本机安装了 `qgis-mcp`（或配置了启动命令）时使用。工具名以 `mcp.mcp-qgis.` 开头。

## 调用约定
1. 先列出算法或确认算法 id；不要凭记忆写算法名。
2. 输入图层用平台里的图层路径/名称，输出写到临时 GeoPackage，再由 GIS Agent 载入。
3. 参数名以 MCP 返回的 schema 为准；尤其注意 `INPUT`、`OUTPUT`、`CRS`、`FIELD` 等大小写。
4. 失败时读取算法日志摘要，优先检查：CRS、字段类型、输出路径权限、算法是否可用。

## 约束
- QGIS 算法可能长时间运行；超过 60 秒要告知用户当前阶段。
- 不覆盖用户原始数据；输出文件名带 `_qgis` 后缀。
- 结果图层要保留来源说明（算法 id + 参数摘要），便于复现。
