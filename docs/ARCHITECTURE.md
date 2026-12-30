# 架构与原理

这份文档讲三件事：**代码放在哪**、**一帧地图是怎么画出来的**、**一句话需求是怎么变成图层的**。
细节都在代码注释里，这里只写「为什么这么设计」和「改动时必须守住什么」。

- 主程序入口：`native_app.py`（QApplication → 启动画面 → `native/app.py::MainWindow`）
- 启动画面：`native/splash.py`；图标几何在 `native/branding.py`（窗口图标 / 任务栏 / 启动画面共用）
- 渲染核心：`native/mapview.py`（2000+ 行，全项目最重的文件）
- 规划与执行：`app/agent.py` → `app/engine.py`
- 空间智能体平台：`app/agent_platform/` → `native/platform_page.py`（设计说明见 [SPATIAL-AGENT-PLATFORM.md](SPATIAL-AGENT-PLATFORM.md)）

---

## 1. 目录结构

```
gis-agent/
├── native_app.py            桌面版入口（创建 QApplication + 启动画面 + MainWindow）
├── 启动.bat / 调试启动.bat    Windows 双击启动（后者带控制台，便于看报错）
├── requirements.txt         依赖清单（核心 / 桌面界面 / 栅格 / 可选补充）
├── preview.png              README 首图
│
├── app/                     与界面无关的「引擎层」：数据、算子、规划、IO
│   ├── engine.py            Store（图层仓库）+ Layer + 26 个矢量算子 + Result
│   ├── raster.py            RasterLayer（鸭子类型图层）+ rasterio 读窗口 / 拉伸
│   ├── raster_ops.py        8 个通用栅格算子（体检/裁剪/重投影/重采样/计算/分区统计/镶嵌/转矢量）
│   ├── raster_clip_worker.py 栅格裁剪子进程（隔离 GDAL/GIL，主界面不冻结）
│   ├── skills.py            Agent 技能卡解析 / 启停 / 规划提示词上下文
│   ├── agent.py             两级规划器（规则 / 大模型）+ Agent 闭环 + 计划预检 + 算子签名表
│   ├── agent_platform/      空间智能体平台：三种模式 / 分层技能 / 知识库 / 统一工具 / MCP / 安全（无 Qt）
│   ├── tool_registry.py     算子契约单一事实源：参数 schema / 模板 / 分组 / 校验
│   ├── tool_catalog.py      工具库分类清单（矢量/栅格 → 功能分组），左栏与设置页共用
│   ├── tool_prefs.py        工具启用/停用运行时状态 + 用户自建分组（左栏、模型候选、执行前检查共用）
│   ├── online_map.py        在线地图：校验 + Token/参数/请求头 + XYZ/WMTS/WMS URL（不依赖 Qt/GDAL）
│   ├── db_conn.py           数据库连接（PostgreSQL/PostGIS）：连接描述 + 测试 + 表清单 + 取数（不依赖 Qt/GDAL）
│   ├── custom_ops.py        自定义算子：AST 白名单校验、受限执行、落盘与装载
│   ├── io_utils.py          读写矢量数据：编码择优、zip 解压、导出 4 种格式
│   ├── vector_provider.py   矢量 provider：文件头元信息 + 按 bbox 从源文件取要素（属性按 Arrow 批）
│   ├── layer_style.py       图层样式的默认值 / 规范化 / 签名（地图与样式弹窗共用）
│   ├── gdb.py               Esri FileGDB（.gdb）读取：pyopenfilegdb → GeoDataFrame
│   ├── samples.py           生成 4 个示例图层（成都某片区）
│   ├── config.py            模型设置（Base URL / Key / Model）的规范化与解释
│   └── util.py              JSON 安全化（NaN/Inf/时间/numpy 标量 → JSON 友好）
│
├── native/                  纯 Qt 桌面界面（QWidget + QPainter，无 WebView）
│   ├── app.py               主窗口：三栏布局、图层面板、算子面板、状态栏、撤销栈、载入队列
│   ├── splash.py            启动画面：自绘卡片 + 真实阶段进度 + 淡出（在 app.exec() 之前自旋推帧）
│   ├── branding.py          应用图标几何与绘制（窗口图标 / 任务栏 / 启动画面共用一份顶点）
│   ├── mapview.py           自绘地图 + 矢量渲染管线（渲染集、渲染线程、缓存、拾取、选区）
│   ├── vectorstream.py      大图层屏幕范围流式渲染（分块建路径，不缓存整层路径）
│   ├── compare.py           地图对比容器（左右/上下分屏、卷帘、透明度、闪烁、视图同步）
│   ├── agent_settings.py    Agent 设置窗口（模型 / 记忆 / 技能 / 工具库 / 逐步确认 / 平台六个页签）
│   ├── platform_page.py     平台管理页：概览 / 智能体 / 模型 / 知识库 / 工具与 MCP / 技能 / 远控 / 监控 / 安全
│   ├── rasterview.py        独立栅格渲染管线（RasterViewPort / 线程 / 缓存 / 拉伸）
│   ├── terrain3d.py         三维数据层：DEM 挑选、地形网格、正射贴图（在线底图重投影，不依赖 GL，可无头测试）
│   ├── mapview3d.py         三维场景：QOpenGLWidget + GL 3.3 Core，地形网格 / 贴图 / 光照 / 轨道相机
│   ├── proj.py              两条管线共用的 Web Mercator 投影函数
│   ├── chat.py              对话面板：对话/轨迹、任务胶囊、工具状态、模型选择器、统计、计划卡、步骤卡片
│   ├── workspace.py         左栏工作区：gis-agent → 未分组 → 会话 / 会话图层引用
│   ├── dbpanel.py           左栏「数据库」页签：连接列表 + 新建/编辑/测试 + 选表（读表写 GeoParquet）
│   ├── pyramid.py           栅格 overview 检测 + GDAL C API 生成 .ovr（QThread 进度）
│   ├── taskcenter.py        地图顶部任务通知（TaskNotice）+ 旧面板测试用 TaskCenter
│   ├── dialogs.py           属性表（分页/排序/筛选）、模型设置页、多图层导入、算子确认、在线地图配置
│   ├── memory_panel.py      记忆管理页：分组树、置顶 / 编辑 / 删除 / 清空、JSON 导入导出
│   ├── style_dialog.py      图层样式弹窗：矢量符号 + 要素标注 + 栅格显示参数，带实时预览
│   ├── labels.py            要素标注取数：视口锚点 + 文本；无索引源文件走整层锚点表
│   ├── theme.py             全局 QSS（暖白底 + 陶土橙，参照 Claude Code 桌面端）
│   ├── format.py            数值/单位/字段中文名格式化
│   └── assets/              应用图标（png / ico，由 tools/make_icon_assets.py 生成）
│
├── tools/                   验证与性能工具（不属于程序运行时）
│   ├── verify_render.py     渲染完备性 + 同视口重建像素比对
│   ├── perf_profile.py      一帧耗时分解（构建/简化/绘制/合成）
│   ├── perf_roads.py        道路绘制微基准（笔宽、端帽、抗锯齿对比）
│   ├── perf_backend.py      CPU 光栅 vs OpenGL 逐图层对比
│   ├── smoke_app.py         整机冒烟：真启动、真载入、截图、关闭
│   ├── test_raster.py       栅格载入/混合渲染/显隐/缩放端到端
│   ├── test_raster_ops.py   8 个通用栅格算子与规则规划/$prev 回归
│   ├── test_gdb.py          FileGDB 多要素类导入 / ZIP / 桌面端接线
│   ├── shot_window.py       整窗截图（真字体路径，用于 README 配图）
│   ├── shot_tools.py        左栏截图 + 分组几何打印
│   ├── shot_splash.py       启动画面各阶段截图（开场 / 会话 / 工作台 / 就绪）
│   ├── make_icon_assets.py  由绘制代码生成 icon.png / icon.ico
│   └── test_*.py            回归：渲染/显隐/对话/步骤卡/自定义算子/交互/滚动/不阻塞
│
├── samples/                 内置示例（GeoJSON，直接拖进窗口就能演示）
└── docs/
    ├── perf/                验证截图与性能对照图（README 里引用）
    └── qgis-ref/            对照用的 QGIS 头文件（QgsSimplifyMethod 等）
```

**分层与依赖方向**（箭头 = 允许依赖）：

```
   native/  ──────►  app/  ──►  geo 生态
   (Qt 界面)         (引擎)     (geopandas / shapely / pyproj / rasterio / pyopenfilegdb)
                       │
                       └──►  data/  （运行时产生：上传数据、设置、自定义算子、栅格派生结果）
```

`app/` 里**不出现任何 Qt 的 import**——这是刻意的：引擎层保持无界面依赖，可以独立测试，
界面只负责展示与交互。反过来 `native/` 也不直接调 geopandas 做运算，只调 `app.engine`。

**启动链路**（`native_app.py`）：`QApplication` → 启动画面开场 → 导入 `native.app`
（约 1 秒的 geopandas / shapely）→ `MainWindow(on_stage=…)` → 窗口显示 → 启动画面淡出。
两个要守住的点：

- **QApplication 必须排在 `native.app` 导入前面**：启动画面只有拿到 QApplication 才立得起来，
  否则那 1 秒的导入期间屏幕上什么都没有；顺带让 rasterio/GDAL 排在 Qt 之后
  （Windows 上反过来会 access violation，见 `tools/test_raster.py` 顶注）。
- **启动画面只在入口接，不进 `MainWindow.__init__`**：`tools/` 下几十个回归脚本都直接
  `MainWindow()`，动画属于「进程入口」的事。`native/splash.py` 的开场与收尾是自旋帧循环
  （`repaint()` + `processEvents()`），因为这段代码跑在 `app.exec()` 之前，没有事件循环
  可依赖；而 `on_stage` 回调在构建期间**只 `repaint()`、不跑事件队列** —— 构建中的窗口
  不能处理后台线程发来的信号。

---

## 2. 数据模型

```python
Layer(id, name, gdf, color, op, source, parent)   # 一个矢量图层 = GeoDataFrame + 元信息
                                                   # 源文件图层可带 source_path，gdf 保持懒加载
RasterLayer(id, name, info, color, op, source, online=None)  # 本地栅格只存文件头；在线地图存 URL/方式/Token/参数
Store.layers: dict[str, Layer | RasterLayer]      # 有序字典，自下而上，顺序即渲染顺序
Result(ok, message, layer=None, warnings=[], data={})   # 每个算子的返回
```

图层面板从上到下显示的是 `reversed(Store.layers)`：**面板第一行 = 压在最上面**，
拖拽行 / 右键「顺序」改的都是这一份顺序（`Store.reorder`）。栅格和矢量混在
同一份顺序里，所以把影像拖到矢量上面就真的盖住矢量；新建时 `BACK_OPS`
（缓冲区/融合/网格…）插到最底下，导入的栅格插在所有栅格之上、矢量之下，
保持以前的默认观感。旧会话（没有 `layer_order: 2` 标记）恢复时按旧渲染
顺序迁移一次（栅格 → 背景算子 → 其它矢量），画面不变。

`RasterLayer` 是**鸭子类型**：字段形状对齐 `Layer`，但访问 `.gdf` 会抛中文
`RasterError`——这样图层面板/缩放/显隐/导出不用分叉，而误用矢量算子时
在校验期就得到「这是栅格，不能用矢量算子」的明确提示。栅格算子的结果会写回
`data/cache/R*.tif`，登记成新的 `RasterLayer`，`Store.remove/clear` 负责清理。

`Layer.gdf` 是懒加载属性：大图层可被 `Store` 按内存预算换出到 `data/cache/`，
内存里只保留 `meta`（count/bounds/fields）；下次访问时从 GeoParquet/GPKG 读回。

源文件图层再多一层 `provider`（`app/vector_provider.py`）：`Store.add_source()` 只读
`pyogrio.read_info()` 的文件头，`count/bounds/crs/fields` 直接来自文件头，`gdf` 仍是
None；渲染时 `VectorProvider.iter_bbox()` 用 `pyogrio.open_arrow()` 让 OGR 只返回屏幕
bbox 内的要素，并且**按 RecordBatch 惰性产出**，由 `pyarrow` 消费；一批解成 shapely、
画完即丢，不把整个 bbox 物化成 GeoDataFrame。只有算子、导出、拾取、选区等确实需要
全量数据的路径才会触发 `read_all()`。对应 QGIS 的
`QgsVectorDataProvider::getFeatures(QgsFeatureRequest::setFilterRect(...))` +
`QgsFeatureIterator`。

**磁盘缓存也走 provider**：会话恢复时 `Layer(cache_path=...)` 不再为了图层面板显示
count 去 `gpd.read_parquet()`；`Layer.provider` 对 `.gpkg` 用 pyogrio、对 `.parquet`
用 `pyarrow.ParquetFile.iter_batches()` 逐批解 WKB。打开 GeoParquet 只读 `geo` 元数据
（几何列 / CRS / 字段），bbox 在真正需要时才按 batch 扫描。实测一个 21k 块、
4480 万顶点的缓存图层，旧 `gpd.read_parquet()` 峰值 3 GB+；隐藏恢复从 3.7 GB
降到约 220 MB（WorkingSet）。渲染时按 512 个要素一批，避免单个 batch 的 shapely
对象再次把内存推高。

GeoParquet 的 `geo` 元数据不带包围盒，`VectorProvider` 打开时只读文件头，不会为了
判断“图层在不在当前视口”去扫 614 MB 几何。缓存写盘时在旁边写一个
`<cache>.bounds.json`（WGS84 范围，`Store._write_bounds_sidecar`），`VectorProvider`
构造时直接读取（`wgs_bounds_hint`）。`MapView._use_provider` 拿它填
`_LayerCache.extent`，于是 `_view_need()` 在图层完全位于视口外时直接返回 `None`，
这一层连 `iter_bbox()` 都不会调用。实测一个 21k 块、4480 万顶点、完全在当前视口
外的行政区划缓存：没有旁车时首帧 13.1s（反复扫全层判定“无要素”），有旁车后
首帧 0.006s。

旧缓存没有旁车时走 `_BoundsWorker`：先给该层打 `bounds_pending`，**当前帧跳过**
它（不扫全层），后台算完写旁车后只补一次矢量重绘。`_layer_bounds()`、`fit_all()`、
`fit_layer()` 也不再在 UI 线程调 `wgs_bounds`；`fit_all` 等所有范围到齐后再 fit，
`fit_layer` 等范围回来再缩放。这样即使打开旧缓存，也不会在启动或缩放时卡 13 秒。

**流式渲染为什么还会看到 0.9 GB**：batch 级流式只保证 Python 侧不同时持有整层
geom，但 PyArrow 的 `ParquetFile` 在销毁前会保留读过的 column chunk。现在
`_parquet_row_group_batches()` 按 row group 重开/销毁 reader，bounds 扫描和
`iter_bbox()` 结束都会 `del pf` 后调用
`pyarrow.default_memory_pool().release_unused()`，把 mimalloc 已释放的页还给 OS。
21k 块 / 4480 万顶点图层稳定后 WorkingSet 约 180–190 MB（其中 Qt + 依赖基线
约 146 MB），不是 0.9 GB。旧式单 row-group 缓存第一次全文件扫描的瞬时峰值
会到约 0.9 GB，扫完即降；新建缓存用 `row_group_size=512`，同样扫描的峰值
约 280 MB。当前这个 586 MB 的村行政区划缓存已重建为 42 个 512 行 row group，
实测会话启动峰值从约 1.0 GB 降到约 460 MB，空闲稳定在约 253 MB。

**栅格图层本身的内存**：栅格不建矢量渲染集，也不把整幅影像读进内存。一个
48128×30342、带内部 overview 的影像，在 1816×986 窗口下渲染后：源 block cache
只有几 MB、视口 QImage 约 1.8 MB；整份 8 图层会话里只显示这一张栅格时
WorkingSet 约 230 MB。从全隐藏状态再勾选这张栅格，实测只增加约 8 MB。
`TILE_CACHE` / `SOURCE_CACHE` 各封顶 64 MB，GDAL 块缓存 `GDAL_CACHEMAX=128`，
不会因为“加入栅格”长期多出 1 GB。

如果截图看到 1 GB 而图层列表里矢量都是隐藏的，通常是启动时“村行政区划”那次
流式渲染还没结束（旧缓存只有一个 586 MB 的 row group，PyArrow 仍持有约
645 MB column chunk；CPU 也还在 10% 以上）。重建为 42 个 512 行 row group
后，同会话启动峰值实测约 460 MB，5 秒内降到约 253 MB；栅格加入本身不是这条
峰值。

**投影大图层的渲染 LOD**：`VectorProvider.iter_bbox(..., simplify_tol=...)` 在源 CRS
是投影坐标时，先按等效 WGS84 容差在源 CRS 里 `shapely.simplify()`，再投影；否则
按原来的「投影后简化」保持画面一致。GeoParquet 路径把整层简化结果按 2 的幂次
容差档位缓存（键为档位，值为 WGS84 几何数组 + 包围盒），平移只做 bbox 过滤，
缩放可复用 2.5 倍容差内的相邻档位；缓存上限 96 MB，只存简化后的几何。
`read_bbox()` 不传 `simplify_tol`，始终返回完整几何供算子/导出使用。21k 块 /
4480 万顶点图层实测：首帧约 4s，同档位平移 0.2s，一级缩放 0.4s，跨 4 倍档位
重建约 4~5s。缓存里存的是简化后的包围盒，过滤时按容差外扩，避免视口边缘
要素被误裁。

**属性表只读属性列**：`TableDialog` 不再调用 `layer.gdf`。provider 图层走
`Layer.attrs_frame()` → `VectorProvider.attrs_frame()`：GeoParquet 用
`pq.read_table(columns=非几何列)`，Shapefile/GPKG/GeoJSON 用
`pyogrio.read_dataframe(read_geometry=False)`；内存里已有 gdf 的图层才从 gdf 切
属性列。`Layer.gdf` 保持 None，不会因为打开属性表把 4480 万顶点的 WKB 解码进
shapely。21k 块 / 4480 万顶点图层实测：打开属性表 0.45s、WorkingSet 从 146 MB
到 179 MB（属性表本身约 4.65 MB），而不是数 GB；表格只驻留 200 行/页。
点表格一行时 `MapView.zoom_to_feature()`/`_draw_highlight()` 用
`VectorProvider.feature_geom(row)` 只解码这一行的 row group/一个要素，不建整层
索引。

**悬停已移除，点击拾取也不能全量加载**：鼠标移动不做命中测试。provider 图层的
`_LayerCache.geoms` 始终为 None；当 `_gdf` 尚未进内存时，`_ensure_index()` 直接
返回 False。点击时 `_hit_test()`
走 `VectorProvider.hit_test()`：GeoParquet 在渲染 LOD 缓存里找最近简化几何，
再用缓存里的源文件行号调用 `attrs_at()`，只 `pq.read_table()` 属性列、不读几何；
非 GeoParquet 只读点击点附近的小 bbox。这样 21k 块 / 4480 万顶点图层点击是
0.02s、约 6MB 属性表，而不是 15.5s / 4.3GB。`zoom_to_feature`、`_select_rect`
在 `_gdf` 未加载时同样不会触发 provider 的全量索引；按行定位改成单要素读取。

Shapefile 没有内建空间索引：`app/spatial_index.py` 在后台用 GDAL `ogrinfo` 补一次
`.qix` 旁车文件（`GIS_AGENT_AUTO_INDEX=0` 可关）。470k 道路的城市窗口查询从
2.8s 降到 0.27s；500 万 Shapefile 首次打开先顺序流式显示，索引建好后才能跟手平移。
ZIP 内解压出的临时文件、CSV、FileGDB 不走 provider（临时目录导入后会被清理），
仍回退整份读取。

三条硬约束（改动时别破坏）：

1. **原始图层只读**。算子一律不改入参 `gdf`，结果要么是新图层，要么什么都不建。
2. **零变化不建层**。「几何修复 / 去重」发现没有改动时返回 `layer=None`，
   否则图层面板会凭空多出一个和原层几乎同名的副本。
3. **父子关系可追溯**。`Layer.source` 指向上游图层 id，`op` 记录是哪个算子产出的；
   撤销、导出命名、大模型引用都靠它。

---

## 3. 渲染管线（`native/mapview.py`）

### 3.1 一帧的生命周期

```
 视图变化（缩放/平移/显隐/图层增删）
        │
        ▼
 _invalidate_frame()  ──160ms 去抖──►  _start_render()
                                          │
                     ┌────────────────────┴────────────────────┐
                     │ 1. _kick_build()：按需重建「渲染集」      │
                     │ 2. _make_snapshot()：给每层拍一份数据快照 │
                     │ 3. 命中图层图像缓存 → 直接复用旧图        │
                     └────────────────────┬────────────────────┘
                                          ▼
                         _RenderJob(epoch, [LayerJob...])  ──►  常驻渲染线程
                                                                  │ 每层画到自己的 QImage
                                                                  │ layerReady(lid, img, epoch)
                                          ┌───────────────────────┘
                                          ▼
             主线程 _on_layer_ready → _compose() 在**干净画布**上从零叠加 → _promote_pending()
                                          │
                            整帧完成 ─────► _frame = 新帧；paintEvent 画它
```

### 3.2 渲染集（RenderSet）：性能与正确性的交汇点

渲染集 = **某个经纬度矩形 + 某个简化容差** 下构建好的一整套 QPainterPath。

- 构建范围 = 视口 × `LOD_VIEW_PAD(1.6)`，再裁到图层范围（省域视图下等于全图层 → 以后平移不用重建）；
- 容差变化超过 `LOD_REBUILD_RATIO(1.35)` 才重建，误差控制在 1 像素内；
- 每层最多留 `LOD_KEEP_SETS(3)` 套，来回缩放直接命中。

> **不变量：完备性。** 一套渲染集对它声明的矩形必须包含**全部**相交要素。
> 只有满足这条，「矩形」才能当缓存判据。历史上有过抽样 + 用并集 bbox 记账的写法，
> 屏幕上就出现一块块没渲染的空洞——这是本文件里最贵的一次教训。

#### 大图层：屏幕范围流式渲染

内存图层超过 `STREAM_MIN_FEATURES`（25 万）时不建 `_RenderSet`，走
`native/vectorstream.py`（源文件图层则不看阈值，见下）：

```text
源文件：当前视口（经纬度）∩ 图层范围 → pyogrio.open_arrow(bbox=...)
  → pyarrow.RecordBatchReader 一批 4096（点图 65536）
       → shapely.from_wkb（可选 CRS 批量变换到 4326）
       → 亚像素面降点 / shapely.simplify（像素级容差）
       → 批量建 QPainterPath，立即画进该图层的整视口 QImage
       → 按 0.06~0.12s 节流把当前 QImage 复制一份 → layerProgress
  → 本批几何/路径丢弃，不保留
内存图层：_select_indices()（包围盒相交，不抽样）→ 同样的 4096 分块
```

`layerProgress` 到主线程后合成 **provisional 帧**（小窗口更密，避免中等图层
只闪 1~2 次）：它只负责显示，不写图层缓存、不登记 `_frame_sig`，所以拖拽/缩放
不会把它当成完整帧复用；整帧完成后的 `frameReady` 才发 final 帧。这样的效果是
“要素一块块出现”，而不是整层画完才换图。

粒度是**块**不是单要素：Qt 的 `drawPath` 固定开销 >> 顶点开销，逐要素画
47 万条道路会慢一个数量级（README 有实测），块级渐进才是可用的流式粒度。

高密度点图层（当前视口估算 >8 万点）走另一条更激进的路径：把世界坐标量化到
1 个设备像素，用 numpy 布尔占用表去重，再按批 `drawPoints`。这不是抽样——某个
像素只要有点就一定会画；5M 点 / 1000×700 实测从 96s 降到 ~6s，首帧 ~0.2s。
放大到城市窗口后估算点数低于阈值，自动恢复 3.4px 圆点。

这对应 `QgsVectorLayerRenderer::render()`：按 `setFilterRect(extent)` 取要素、
逐要素渲染。源文件图层**不看要素数阈值，全部走 provider**；阈值只用于内存图层。
这里分成两种数据来源：

- **源文件图层（provider）**：快照里只放 `provider + bbox`，渲染线程调用
  `VectorProvider.iter_bbox()`，内存里没有整层 `geoms` / `bounds`，也没有整个 bbox
  窗口的 GeoDataFrame；
- **内存大图层**：快照里放 `geoms + indices`，只取屏幕范围内已加载的几何；
  `_LayerCache` 仍保留全量 `geoms` + `bounds` 供拾取/选区用，但**不再保留整层路径**。

小图层仍走渲染集缓存：预建路径换来平移/缩放时的复用，整体更快。
`GIS_AGENT_STREAM_VECTOR=1/0` 可强制开/关，便于对比测试
（`tools/test_stream_render.py`、`tools/test_provider_render.py`）。

> 性能注记：Shapefile 没有空间索引时，GDAL 的 bbox 过滤仍要顺序扫描整个 `.shp`，
> 只是**不会把范围外要素读进内存**。`app/spatial_index.py` 会在后台补 `.qix`；
> 索引建好前先顺序流式显示，建好后城市窗口查询走索引（470k 道路 2.8s → 0.27s）。
> GPKG 内建 R-tree，窗口读取通常更快。

#### 宽视野：整层粗路径缓存（源文件图层）

`.qix` 只解决「小窗口查得快」，解决不了「视口盖住整个图层」：省域视图下所有要素都命中，
`iter_bbox()` 还是得把文件顺序读一遍（47 万条道路实测 3.2~3.6s，占整帧 6s 的六成）。
拖动/缩放时每帧重来一次，就是用户感知的「卡住 5~8 秒」——这也是本文件里
「按 bbox 流式读」这条设计的边界：它省内存、省首次加载，但不省重复整层读。

`MapView` 因此给**要素数 ≥ `LOD_MIN_FEATURES`(4 万)** 的源文件图层排一个后台任务
（`_LodWorker`；只在图层可见、范围与视口相交且 `mpp ≥ LOD_MIN_MPP` 时排，城市视图、
隐藏图层和视口外图层不预建）：用固定粗容差 `LOD_TOL = LOD_MIN_MPP(45) × 0.8px` 把整层读**一次**
（`native/vectorstream.build_lod_paths()`，和流式路径同一套 shapely 向量化接口），
建成一整套世界坐标 `QPainterPath` 存进该图层的 `_LayerCache.sets`，矩形覆盖整个
图层范围（外扩 2×容差）。47 万条道路约 1.4M 顶点 / 30 MB。之后：

- `mpp ≥ 45`（约 1:17 万及更远）：`_lod_set()` 命中缓存，`_make_snapshot()` 直接把
  路径放进快照，渲染线程只按每批包围盒裁掉视野外部分，**不再碰磁盘** —— 整省帧
  从 ~6s 降到 ~0.3s；
- `mpp < 45`（城市级）：缓存容差比当前需要的粗，`_lod_set()` 返回 `None`，继续走
  按 bbox 读窗口的流式路径，保证放大后细节正确（城市窗口本来就只有几万要素）；
- 顶点总数超 `LOD_MAX_VERTS`(4M) 就放弃缓存，保持原流式行为；
- 点图层不建（高密度点走 1px 像素桶，本来就不建路径）。

缓存构建在后台线程；它建路径时持 GIL，和首帧渲染并行会让首帧慢 1~2s（首帧仍是
流式渐进显示，之后所有宽视野交互用缓存）。标注在渲染进行中（`_vec_busy`）不再
重新取数：整层读和渲染读的是同一个文件，同时读只会更慢，等这一帧画完再防抖重建。

对应 QGIS 的「多比例尺预生成 + 渲染缓存」思路，这里只做最粗的一级；
`GIS_AGENT_STREAM_VECTOR=0`（强制走整层渲染集）时不建这套缓存，便于对照。


### 3.3 简化与「点降级」

- **容差按像素**：`SIMPLIFY_PX(0.8)` 换算成图面单位（`mpp × 0.8`），跟着缩放自动变细；
- **亚像素面要素降为点**：屏幕尺寸 < `DOT_PX(1.5)` 的面不再画轮廓，改用 `drawPoints` 画 1 个设备像素，
  既不丢要素，也省掉海量顶点（省域视图下 24 万栋建筑只剩 24 万个点，而不是 24 万条路径）；
- 简化后若某要素「消失」或面积缩水 > 60%，回退用原几何。

### 3.4 线程模型

```
GUI 线程                    Worker(QThread)              渲染线程 / 合成线程
─────────                   ─────────────────            ────────────────────
事件循环 / 绘制             解析数据、跑算子             画各图层到 QImage
  │                            │                            │
  ├─ 10ms 一片地构建路径        ├─ open_arrow / 算子        ├─ 渲染线程：队列只留最新一帧
  ├─ paintEvent 画整帧          ├─ run_agent                 ├─ 合成线程：QImage 叠层
  └─ 只接合成好的 QImage        └─ 结果回主线程              └─ epoch 不符直接丢弃
```

为什么这么分：

- 解析 shapefile 与空间运算都**长时间持有 GIL**，必须离开 GUI 线程，否则界面直接冻住；
- 渲染单独一条**常驻**线程（不是每次新建），队列只保留最新一帧，连续缩放时旧帧自动作废；
  多图层时该线程内部再用最多 4 个线程并行画层（`_render_job_parallel`），
  但按原始图层顺序回传 `layerReady`；
- 图层合成也放到**独立合成线程**：多张大 QImage 的 `drawImage` 不再占用 UI 事件循环，
  主线程只做一次整帧贴图；
- 小图层的渲染集路径留在 GUI 线程、按 10ms 分片——因为 QPainterPath 的创建很轻、但要访问共享数据，
  分片后界面在「准备渲染数据」阶段依然能响应；
- 大图层的流式路径在**渲染线程**里按块构建并立刻画掉，不占 GUI 线程，也不留路径缓存；
- 要素标注的取数在**独立常驻线程**（`_LabelWorker`）：源文件图层在大范围下 `open_arrow` 要一秒多，
  放 GUI 线程就是「缩放到全省卡住」；结果按世代号回主线程，和渲染帧互不阻塞。
  旧任务可以按世代号在批次之间提前退出，拖动时新视野不用排队等整层扫描；
  配了标注字段的源文件图层还会在后台预建**整层锚点表**（只读一次，之后视口切换纯内存）。
- 源文件图层的**宽视野整层粗路径缓存**在另一条常驻线程（`_LodWorker`）：整层读一次
  3~5s，建成路径后宽视野渲染只在内存里筛批；结果按 provider 身份校验，图层删了/换源就丢。

### 3.5 缓存层级

| 层 | 键 | 命中效果 |
|---|---|---|
| 帧缓存 `_frame` | 场景签名 + 视图 | 平移/缩放时直接贴旧帧（缩放的位图变换在 `paintEvent` 里做） |
| 图层图像 `_img_cache` | `(scale, tx, ty, w, h, dpr, 图层几何版本, 颜色, op, 线宽档位)` | 切显隐、调顺序几乎零成本 |
| 渲染集 `_RenderSet` | 矩形 + 容差 | 来回缩放不重建几何 |
| 宽视野粗路径 `_LayerCache.sets`（源文件层） | 固定 `LOD_TOL` + 整个图层矩形 | `mpp ≥ 45` 时宽视野平移/缩放不再读盘（整省帧 ~6s → ~0.3s），内存约 30 MB/47 万条 |
| 流式渲染 `vectorstream` | 无（按当前视口每次现算） | 大图层不保留整层路径，省内存 |
| provider bbox 读取 | 无（按当前屏幕 bbox 每次现读） | 源文件图层不保留整层要素，窗口内要素画完即释放 |
| 矢量渲染 LOD `_render_cache` | 简化容差档位（2 的幂次，GeoParquet） | 同一档位平移/一级缩放复用整层简化几何；跨 4 倍档位才重建；附带源文件行号 |
| 属性列 `_attrs_df` / `_attrs_table` | 图层 | 点击拾取和属性表只读属性列，不加载几何 |
| 标注 `_labels` | 图层 + 标注字段 + 要素版本 + 覆盖范围 | 平移/缩放不重新取数；改样式或删层立刻作废 |
| 整层锚点表 `_labels_anchors`（源文件层） | 图层 + 标注字段 | 无空间索引的源文件整层读一次（~2MB/2 万条），之后任何视野的标注都只做内存筛选，拖动即时跟随 |
| 磁盘图层缓存 | 图层 id（`data/cache/<id>.parquet` 或 `.gpkg`） | 大图层换出内存后仍可懒加载；`meta` 不读盘 |

注意图层缓存的键用**图层自己的** `rev`：别的图层重建不该把这张图废掉。

### 3.5.1 渲染后端（CPU 光栅 / GPU）

`native/glraster.py` 提供离屏 GL 画布（`GLTarget`：上下文 + `QOffscreenSurface` +
FBO + `QOpenGLPaintDevice`），`native/mapview.py` 里的后端状态是模块级的
（`render_backend()` / `activate_backend()`，`settings.json` 的 `map_backend`）。

| | CPU（默认） | GPU |
|---|---|---|
| 画布 | `QImage` + `QPainter` | 离屏 FBO + `QOpenGLPaintDevice` |
| 变换 | painter 上 `translate(tx,ty)·scale(s)` | painter 单位矩阵，几何由 `QTransform` 映射成设备坐标（`_paint_layer(..., xf=)`） |
| 图层的并行 | 线程池并行画层 | 强制串行（GL 上下文只能一个线程 current） |
| 读回 | 无 | 每层 `fbo.toImage()`（ARGB32_Premultiplied，带 dpr） |

三个必须记住的坑：

1. **必须把几何映射成设备坐标**。GL 顶点是 float32；地图的 painter 变换是
   「比例尺 ~1e6 + 平移 ~1e6」，设备坐标算出来是 1e8 量级 → float32 只剩十几像素
   分辨率，实测面画成一整块实色、线糊成一大片。`xf.map(path)` 在 double 里做完，
   painter 保持单位矩阵，输出才和 CPU 一致。
2. **FBO 是复用的，每层必须清成透明**（`CompositionMode_Source` + `fillRect`）。
   不清就会把上一层的内容叠进这一层，合成后凭空多出一块实色。
3. **GL 建的上下文必须和使用它的线程一致**。`_RenderWorker` 是常驻线程，所以
   目标对象由它懒建、随线程销毁；`probe()` 只在主线程做一次可用性探测（32×32 FBO）。

可用性：建不出上下文（远程桌面 / 无驱动 / offscreen 平台）时 `activate_backend()`
直接返回 `cpu`，设置面板里 GPU 选项禁用并写出原因；运行期单帧失败会退回 CPU 补画这一帧。

性能（`tools/perf_backend.py`，2026-11 本机）：设备坐标绘制之后 GPU 与 CPU 基本持平
（线偶尔略快，面/点慢 0~45%）。**不要**把 GPU 当成加速手段——真正的杠杆是 1px 笔宽、
包围盒裁剪、流式分块和宽视野 LOD 路径缓存。

### 3.5.2 内存：延迟导入与低内存模式

量法：`tools/profile_memory.py <idle|samples|water|roads|two|all> [--no-lod]`，
读 Windows 工作集，等后台线程安静后取两次较小值。基线（2026-11 本机，1400×880）：
空载 ~103 MB、示例数据 ~210 MB、47 万道路 ~262 MB、四个 OSM shp ~372 MB。

三处结构性的省内存做法：

1. **重包延迟导入**（`app/_lazy.py`）。`import native.app` 原来会顺带 import
   pandas(62MB) / geopandas / pyproj，因为 `app/engine.py`、`app/util.py`、
   `app/io_utils.py` 等在模块级 `import pandas as pd`。现在这些模块用
   `pd = lazy_module("pandas")` 代理，`__getattr__` 里才真 import；pyproj 的名字
   改成 `pyproj.Transformer.from_crs(...)` 全限定（不能 `Transformer = pyproj.Transformer`
   在模块级赋值——那时代理还没绑定）。`tools/test_memory_budget.py` 用子进程锁住
   「`import native.app` 后 sys.modules 里没有这三个包」。
2. **pyogrio 不许连坐 pandas/geopandas**。`pyogrio/_compat.py` 在模块级 try/except
   探测 pandas / geopandas / pyarrow / pyproj，装了就会真 import。我们只用它的
   Arrow 入口（`open_arrow` / `read_info` / `list_layers`），所以
   `_lazy.pyogrio_module()` 在 import 期间把 `sys.modules["pandas"|"geopandas"]`
   设成 `None`（`import` 抛 ImportError 被它当成「没装」），导完还原；真要
   `read_dataframe()` 时走 `_lazy.pyogrio_dataframe()`，把 `_compat` 和
   `pyogrio.geopandas` 里的 `HAS_GEOPANDAS` / `PANDAS_GE_*` 开关补回去
   （两处都要补：后者是 `from ... import` 的副本）。
3. **低内存模式**（`MapView.set_low_memory()`，设置 →「通用」→ 内存，配置项
   `low_memory`）。关掉宽视野整层粗路径缓存（`_maybe_start_lod` 直接 return），
   并把已有的 `sets` 丢掉：四个 OSM 图层的 2.9M 顶点约占 130MB，关掉后
   ~372MB → ~200MB。代价是宽视野每帧按 bbox 重读源文件（四层省域 ~6s），
   所以默认关。数据库图层（`provider.live`）和小于 4 万要素的图层本来就不建，不受影响。

流式分块也跟内存有关：`vectorstream.STREAM_CHUNK_FEATURES = 1024`
（原来是 4096）。一帧的峰值 ≈ 一个分块的几何 + 路径，1024 比 4096 省下的峰值
在四个 shp 的实测里是 40MB 上下，代价只是多一点分块开销。

### 3.6 画笔与坐标

所有在**世界坐标变换**下使用的画笔必须 `setCosmetic(True)`，
否则 `QPen(width=2.4)` 会被解释成 2.4 个世界单位——在高缩放下等于上千万像素宽，
屏幕上就是「点一下出现一个大圆」那种事故。同理，`drawPoints` 只有 `width=0` 才是 1 像素
（笔宽 > 1 会按端帽把退化的点画成横条）。

### 3.7 线宽分档（性能关键）

Qt 光栅引擎对**整数宽度 1** 的画笔有一条快速路径；`> 1` 会走完整的抗锯齿描边器
（每个顶点生成四边形 + 端帽 + 拐角连接）。实测 47 万条道路 / 94 万顶点，省域视图：
`1.6px` 1914ms，`1.0px` 79ms，落笔像素几乎一样。所以「每像素地面米数 ≥ 45（约 1:17 万）」一律画 1px——
这个比例尺上 6 米宽的路本来就不足 0.01 像素，1px 才是正确画法。

但 `layer.style` 里**显式**配了 `stroke_width` 时用户说了算，不再套分档。

### 3.8 图层样式与要素标注

样式分两处存：

- `app/layer_style.py` 是唯一的**默认值 + 规范化**来源。空 `layer.style` 时
  `resolve_vector_style()` 算出的填充/描边/点大小与旧硬编码逐位一致
  （软算子 buffer/grid/merge/voronoi 4%/26%，dissolve 8%，普通面 14%/70%，
  线 1px/1.6px 分档，点 3.4px + 1.3px 白边）——**没配过样式的图层外观不会变**。
  `normalize_vector_style()` 夹范围（不透明度 0–100、线宽 0.5–10、点 2–40、字号 8–24）、
  颜色必须 `#rrggbb`，坏值回退图层主色。
- `native/style_dialog.py`（`LayerStyleDialog`）只负责收集交互值，预览直接调
  `mapview._paint_layer()` 画样例——和地图同一套渲染代码，不会出现「预览一个样、地图另一个样」。
  栅格页只暴露不透明度 / 拉伸方式 / gamma（其余波段配置原样保留）。

标注不进渲染线程：`native/labels.py::build_label_data()` 按**当前视野外扩 40%** 取要素中心，
内存图层走 `shapely.bounds` + 矩形掩码，provider 图层走 `VectorProvider.iter_label_anchors()`
（Arrow 批 + 源 CRS 里算锚点，只把「一条要素一个点」投影到 WGS84）。
它跑在常驻的 `_LabelWorker` 线程里（对应 QGIS 把标注放在 render job 里），
UI 线程只负责派发和上屏；每层只保留最新任务，世代号对不上就丢弃，避免旧视野的标注盖上来。
正在跑的旧任务也在**每批之间检查世代号提前退出**（`build_label_data(..., cancelled=...)`）——
不能中断的话，拖动时新视野只能排在旧视野的整层扫描后面，实测能积到 10s 以上。
取数结果是一组**世界坐标锚点 + 文本**，存进 `MapView._labels`；`paintEvent` 里
`_paint_labels()` 把锚点换算成屏幕坐标再画，所以平移/缩放时旧标注不会「飘」。

**整层锚点表**（`build_label_table` + `MapView._labels_anchors`）：按视口取数在
没有空间索引的源文件上（GeoParquet / 无 `.qix` 的 Shapefile）每次都要顺扫整个文件——
614MB 的村界面 parquet 一次 3.5~4.5s，拖动一次换一个视野就重来一次。要素数
≤ `LABEL_TABLE_MAX`(20 万) 的这类图层改成**整层读一次**，把 `(锚点, 文本, 角度)`
留在内存（2 万条约 2MB）；之后 `_derive_labels()` 每帧只做 numpy 掩码 + 网格取样
（2 万锚点约 0.1ms），拖动/缩放时标注跟地图同步，不再碰磁盘。表在图层加入时
（`_maybe_prefetch_labels`）就后台预建，用户看完初始视图前通常已经好了；
预建和按视口取数都会先看 `_view_need()`：视口外或范围还没回填的图层不排任务，
避免为了看不见的标注扫 614MB；建表期间不重复提交（`_label_tables` 记录在建世代），否则每次重绘都会把上一个表任务作废。
GPKG / FileGDB / FlatGeobuf / 有 `.qix` 的 Shapefile 按视口读本来就是毫秒级，不建表。
锚点表在改样式、删层、换数据源时作废；`c.rev`（渲染版本）变化不再影响它——LOD 缓存
就绪只加路径、不加数据。
过期重建用 140ms 防抖定时器（`_label_timer`）；**放大到缓存范围的 1/1.6 以下会失效重建**，
否则按大范围抽的点在新视野里寥寥无几，看起来像「标注丢了」。重建前继续画旧缓存。
渲染进行中（`_vec_busy`）**不登记新的取数**：源文件图层的整层读和渲染读的是同一个文件，
两边同时读只会互相拖慢（省域下各 3s 级别），等这一帧画完再防抖重建。
候选上限 `LABEL_CAP=1000`、文本截断 40 字；超过上限时按 **16×16 网格分层取样**（先保证每个格子都有
代表），不是「取前 N 个」——文件顺序取样只会标到地图一角。避让按 120×26 像素格子只比较相邻 9 格，
并对同名文本做近邻去重（180px 内不重复画），近似 QGIS 的 `mergeLines`。
线要素额外带一个**旋转角**：取数时用 `line.interpolate(0.5/0.45/0.55)` 求线中点和局部切线，
归一化到 (-90°, 90°] 避免倒字，绘制时 `p.rotate()` 让字与道路平行（对应 QGIS 线图层的
「沿线上放置」）；锚点是线中点而不是包围盒中心，弯路的字不会飘到路外。碰撞检测用旋转后
文字的外接矩形（轴对齐）近似 QGIS 的旋转几何求交。

改样式后的失效路径：`MapView.refresh_layer_style(lid)` 丢掉该层的
`_img_cache`/`_layer_imgs`/`_layer_views`/`_labels`、`c.rev += 1`，栅格再走
`RasterPipeline.bump_rev()`；`_layer_cache_key` 也把样式签名算进键里，双保险。

### 3.9 在线地图（复用栅格管线的“无文件”分支）

在线底图仍登记成 `RasterLayer`，但多一个 `online` 字典
（`method/url/name/min_zoom/max_zoom/token/token_key/params/headers`）。
`render_layer_image()` 在**任何 rasterio 调用之前**判断这个字段，先由
`prepare_config()` 做 Token 和自定义参数展开：

- **Token**：地址、参数、请求头中的 `{token}` 会替换；如果没有任何 `{token}`
  引用，才按 `token_key` 追加为查询参数。`headers` 里可写
  `Authorization: Bearer {token}`，此时 Token 只走请求头，不会重复出现在 URL 日志里。
- **自定义参数**：`params` 是 `key=value` 映射；瓦片请求合并进 URL 查询串，
  WMS 请求合并进 GetMap 参数。同名时以弹窗填写值为准，但 BBOX/WIDTH/HEIGHT/
  SRS(CRS) 等逐视图参数始终由渲染器覆盖。
- **XYZ / WMTS**：`app.online_map.build_tile_url()` 替换 `{z}/{x}/{y}`、`{-y}`、
  `{s}`、`{TileMatrix}/{TileCol}/{TileRow}`；按 `round(log2(scale / 256))` 选层级，
  取视口覆盖的瓦片，逐张缩放进整视口透明 `QImage`。一张失败即停，避免断网时几十个
  6 秒超时把一帧拖到几分钟。天地图是 KVP WMTS
  （`TILEMATRIX={z}&TILEROW={y}&TILECOL={x}`），识别到 `tianditu.gov.cn` 时
  把层级夹到 **1..18**（没有 0 级），并把 `{s}` 的子域从 `a/b/c` 换成 `t0`…`t7`。
  `validate_config()` 还会拒绝 `/wmts/{z}/{x}/{y}` 这种 REST 路径式地址和
  `_c`/`TILEMATRIXSET=c`（当前渲染是 Web Mercator，只支持 `_w`/`w`）。
  瓦片是**渐进式**的：`_render_online_tiles(..., progress=...)` 每贴上一张就回传
  一张 `out.copy()`，`_RasterWorker.layerProgress` → `RasterPipeline._on_partial`
  → `MapView._on_raster_progress` 立即合成 provisional 帧；`RasterPipeline`
  不把中间图写进完整帧缓存，最后一张到齐后才走 `layerReady`/`frameDone`。
  在线瓦片还走**独立线程** `_online_worker`，本地栅格不会被下载中的底图堵住；
  一屏内的瓦片字节由 `_TileFetcher`（`TILE_FETCH_WORKERS`=8 条常驻 daemon 线程，
  进程退出不 join）**并发下载**：渲染线程按扫描顺序从 `Future` 里取结果、解码、
  QPainter 贴图，同时在飞的不超过 8 张；实测一屏 12 张、单张往返 40 ms 时
  480 ms → 120 ms。取字节失败即停止提交后续瓦片（保留已画部分），视图切走时
  未开始的 `Future` 直接 cancel，新视图不会被旧瓦片排队挡住。
  `_pending_jobs` 等本地/在线两边都结束才发 `on_frame`。单帧最多
  `MAX_ONLINE_TILES`(1024) 张，异常视口（例如整世界误算到 z15）直接放弃，不会
  进入几十分钟的下载循环。矢量构建中的 partial 帧用 `_start_render(request_raster=False)`，
  不重新请求栅格，避免把正在下载的在线瓦片取消后从头再下一遍。WMS 是单次 GetMap，
  仍等整图返回。
- **WMS**：`build_wms_url()` 保留用户地址里的 `LAYERS/STYLES/VERSION`，按当前视口
  补 `BBOX/WIDTH/HEIGHT/SRS`（1.3.0 用 `CRS`），请求一张图后铺满视口。
- **三维**：`terrain3d` 复用同一套 `_render_online_layer()`，构造一个按 Web Mercator
  算好的合成视口，先得到整幅在线图，再在 `_mercator_to_plate()` 里逐行重投影到三维
  网格的线性经纬度 y 轴。默认底图「天地图地形」由 `MainWindow._ensure_3d_terrain_base()`
  在进入三维时自动加到图层栈最底层，并跳过 `MapView.fit_all()` 的范围计算。
- **缓存**：`ONLINE_CACHE` 是解码后 `QImage` 的 LRU（默认 64 MB / 256 张），
  键是最终请求 URL + 自定义请求头；缩放/平移回来直接复用，不重复下载、不重复解码。
  网络请求在 `_TileFetcher` 的下载线程里同步做（不在主线程，也不在渲染线程），
  主线程不阻塞；`fetch_bytes()` 会合并同名的 UA/Referer 默认值。
- **持久化**：`_layer_descriptors()` 保存 `online` 配置（包括 Token/参数/请求头），
  恢复时用 `RasterInfo(**info)` 造元信息并跳过 `read_info()`（URL 不是本地文件）；
  图片本身不落盘，Token 不写入日志/聊天消息。
- **聊天卡片持久化**：`messages` 表的 `parts` 除 `text` 外还存
  `clarify`（问题/选项/是否已选）、`plan`（计划步骤及每步最终状态）、
  `steps`（结果步骤卡的 message/data/warnings）。`_remember()` 在写文本消息时
  一并写这些 part，`_restore_chat()` 按 part 顺序重建 `ClarifyCard` /
  `PlanCard` / `StepCard`；旧会话没有这些 part，仍按纯文本恢复。

### 3.10 数据库图层（PostgreSQL / PostGIS）

左栏下半块和上面一样是页签：`QTabWidget#dataTabs` 里「工具库 / 数据库」。
数据库页是 `native/dbpanel.py::DbConnectionsPanel`（一棵 `QTreeWidget`），
纯逻辑在 `app/db_conn.py`（不 import Qt，也不在导入时 import 驱动）。

树的形状：`连接 → schema → 表 → 字段`，全部懒加载 —— 展开连接才查表清单，
展开表才查字段，双击空间表**只登记图层**（不读数据）。

双击之后的取数是「活的」：图层只记 `连接 + schema.表`，渲染时按**当前视野**
向数据库要数据（对应 QGIS 的 `QgsPostgresProvider` + `filterRect`）。

```
新建/编辑连接（DbConnDialog） → settings.json: db_connections[]
    │  测试连接  _TestWorker(QThread) → db_conn.test_connection()
    │      SHOW server_version / postgis_lib_version()   —— 失败翻成中文原因
    ▼
展开连接（_TablesWorker）→ db_conn.list_tables()
    │   SELECT … FROM pg_class(r/p/v/m) LEFT JOIN geometry_columns
    │   借 pg_class.reltuples 当要素数估计；没装 PostGIS 时换一条退路 SQL
    │   → 按 schema 分组建节点：`面 4490` / `几何 无SRID` / `无几何列`
    ▼
展开表（_ColsWorker）→ db_conn.list_columns()
    │   information_schema.columns；几何列标「（几何）」
    ▼
双击空间表（_LoadWorker）→ db_conn.probe_table()      —— 只探测，不读整表
    │   ST_EstimatedExtent()（毫秒级）→ 没有统计信息才退到 ST_Extent()（3s 超时）
    │   顺带 LIMIT 1 取一行几何：验证几何列可读/WKB 可解
    │   order_key()：单列主键优先，否则 ctid；视图不排序（没有 ctid）
    ▼
MainWindow._add_db_layer(spec) → Store.add_db_source()
    │   图层 id 前缀 D，db_spec = {conn, schema, table, geom_column, srid, …}
    ▼
Layer.provider（懒建）→ app/db_provider.py::PostGISProvider
    ▼
渲染线程每帧：_make_snapshot 把「当前视野 bbox(4326) + tol」交给 provider
    ▼
provider.iter_bbox(bbox) → db_conn.iter_bbox()
    │   SELECT ST_AsBinary(geom) FROM "s"."t"
    │    WHERE geom && ST_MakeEnvelope(x0,y0,x1,y1,<srid>)   ← GiST 索引
    │    ORDER BY <主键|ctid> LIMIT 200000
    │   服务端游标 fetchmany(10000) —— 一次往返 1 万行
    │   （宽视野再加 ST_SimplifyPreserveTopology(geom, tol) 先简化再传）
    ▼
shapely.from_wkb → pyproj 转 WGS84 → vectorstream.paint_stream_layer 边拉边画
```

同一份 provider 还实现了属性表/导出/拾取要用的那几个方法：
`attrs_frame()`（只读属性列）、`read_all()`（整表，带上限、只读一次并缓存）、
`hit_test()`（点位附近的小框查一次）、`feature_geom(row)`（按行号 OFFSET 取一条）、
`iter_label_anchors()`（锚点表）。这些方法都**只在用户明确要**的时候才整表读。

为什么不用 GDAL：pyogrio / rasterio 的 wheel 没编 PostgreSQL 驱动
（`pyogrio.list_drivers()` 里没有 `PostgreSQL`），所以直连走可选的 `psycopg2`，
几何用 `ST_AsBinary()` 取 WKB 交给 shapely —— 服务端只要装了 PostGIS 扩展。

- 连接配置（含密码）存在 `data/settings.json` 的 `db_connections`，
  `config.normalize()` 里用 `db_conn.normalize_list()` 统一校验：没名字/没主机的丢掉、
  重名只留第一个、上限 30 条；界面上的两个页签选择存 `data_tab`。
- 节点数据放在 `Qt.UserRole` 的 dict 里（`kind` = conn/schema/table），
  占位子节点既显示「正在读取…」又让节点带展开箭头；`_fill_*` 重建子树后
  旧 `QTreeWidgetItem` 引用会失效 —— 测试里要重新取节点。
- 第二列是灰字「窄标签」（`面 4490`、`151 空间`、`690 表`、`integer`），
  完整信息在 tooltip：左栏两百多像素，长句子会把表名挤没；`_fit_columns()`
  给说明列封顶 72 px、名字列最少 120 px。树的表头（名称/说明）不显示
  （`setHeaderHidden(True)`）—— 两行纯标题白占高度，说明列自己会说话。
- 树背景走 `transparent`、底部一条 `dbFooter` 顶线：左栏窄，纯白底上一块空地
  会像「挖了个洞」，空着的时候尤其明显。
- `geometry_columns.srid = 0`（ArcSDE 那类没登记 typmod 的列）不猜坐标系：
  树里标 `无SRID`、tooltip 写明位置可能不准，图层 CRS 留空走「按经纬度看」的旧约定。
- 空间过滤在**服务端**：`geom && ST_MakeEnvelope(...)` 走 GiST 索引，只把视野里的
  要素传回来；`&&` 是包围盒相交，远处的要素不会被误读（画出来也会被裁掉）。
  拾取/标注要精确时再叠 `ST_Intersects`（`exact=True`）。
- 一批 1 万行：服务端游标 `fetchmany(BATCH_ROWS)`，不用 `OFFSET` 翻页 —— 大表上
  `OFFSET 100000` 要把前面十万行扫一遍，越翻越慢。画的时候再按调用方粒度（4096）
  切块，所以「网络一批 1 万」和「屏幕一批 4096」是两个尺寸。
- 宽视野先简化：`simplify_tol`（度）换算成源 CRS 单位后交给
  `ST_SimplifyPreserveTopology`，省域视图下几十万顶点的大面从 MB 级降到 KB 级；
  米当量小于 5 m 时不简化（那点细节不值得冒「要素被抹平」的风险）。
  `srid = 0` 的表不做服务端简化（单位不明），渲染仍按视野过滤。
- DB 图层**不建整层 LOD 缓存**（`PostGISProvider.live = True` 让 `_maybe_start_lod`
  直接跳过）：那条路等于按全世界 bbox 把整表读一遍，正是这次要消灭的动作。
- 会话里只存连接名（`db.conn_name` + `host:port/db` 兜底），密码仍只待在
  `settings.json`：会话库是明文 sqlite，不该再复制一份密码。恢复时按名字找回连接，
  连接被删了就跳过并提示；恢复过程**不连库**（`_meta` 用会话里存的
  count/bounds/fields），离线也能把图层面板填出来。
- 取数上限固定 20 万要素（`db_conn.DEFAULT_LIMIT` → `DbConnectionsPanel.max_features`），
  同时是**视野取数上限**和**属性表/导出整表读的上限**：LIMIT 写进 SQL，不是读回来再截断。
  底栏那个数字框和树的表头（名称/说明）用户说不要了，已删——左栏窄，两行纯标题白占高度。
- `psycopg2` 的 `ST_AsBinary()` 回来是 memoryview，`shapely.from_wkb` 只认 bytes；
  `_wkb_geoms()` 统一转 bytes 并按行剔掉 NULL/坏 WKB —— 否则渲染线程吞掉异常，
  用户看到的是「图层加进来了、屏幕上一片空白」。
- 密码不进日志/聊天：`describe()` 只回 `user@host:port/db`，界面上默认 `QLineEdit.Password`。

### 3.11 三维场景（`native/terrain3d.py` + `native/mapview3d.py`）

三维和二维是**两条独立的渲染路径**，共用图层对象，不共用画布：

- `Map3DView` 是 `QOpenGLWidget`，首次点 `3D` 才创建；没 OpenGL 或上下文创建失败时
  （`glFailed` + 延迟 `isValid()` 检查）退回二维并提示，二维的 `MapView` 和它的渲染
  线程完全不受影响。
- `terrain3d.py` 不 import OpenGL：`build_scene(layers, visible, fallback_extent)` 负责
  挑 DEM、建 256×256 网格、把可见栅格/矢量画成长边 1024 像素的 `QImage` 贴图。这样这层
  可以在 `QT_QPA_PLATFORM=offscreen` 下做回归（`tools/test_terrain3d.py`），GL 只负责上传和画。
- 网格顶点 = 位置(3) + 法线(3) + UV(2) + 归一化高程(1)，9 个 float；三角形在 CPU 侧
  展开后用 `glDrawArrays` 画（PySide6 6.12 的 `glDrawElements` / `setUniformValue`
  float 重载都有问题，代码里对 float/int uniform 统一走 `glUniform1f/1i`）。
- 着色器：地形走高程色带 + 影像贴图的 mix、半球环境光 + 太阳漫反射、指数雾；天空是
  一个全屏三角形，地平线上下分别做渐变。另铺一块 22 倍半径的地面接住视线；地形四周
  再用 `Terrain.skirt_mesh()` 生成落到地面的垂直裙边，高差处也不会像一块悬空的布。
- 相机是轨道式：`target / yaw / pitch / distance`，透视矩阵在 `paintGL` 里算。左键平移、
  右键旋转、滚轮缩放、双击复位，向上对齐 ArcGIS Pro 的 Scene 操作习惯。
- 默认底图：进入三维时 `MainWindow._ensure_3d_terrain_base()` 检查并补充一层
  「天地图地形」(`ter_w` 全球地形晕渲 WMTS)，压在最底层；已有同源层就不重复加。它和
  其他在线图层一样走 `app.online_map` 的配置/Token/URL 逻辑，`RasterLayer.online` 非空。
  在线图层在 `terrain3d.render_online_drape()` 里用与二维相同的合成器画一张 Web Mercator
  图（XYZ/WMTS 瓦片或 WMS 单图），再由 `_mercator_to_plate()` 逐行重采样到地形网格的线性
  经纬度 y 轴；默认底图不占矢量贴图的 2 s 预算。没有 DEM 时它只是贴图，不提供高程。
  `MapView.fit_all()` 会跳过在线图层，避免「全图」被全球底图拉到世界范围；`Store.add()`
  新建背景类算子时会把它插在底部在线底图之上，避免结果层被底图盖住。
- 贴图只覆盖 DEM 范围；DEM 自己不作为贴图源重复叠一遍。当前没有做异步构建、阴影贴图、
  点 billboard、按字段拉伸和三维标注；这些都在 README 的已知边界里写明。

---

## 4. 规划与执行（`app/agent.py`）

```
用户一句话
   │
   ├─► 闲聊判定 chit_chat()          —— 问候/道谢/问能力，直接回人话
   ├─► 生成算子 wants_new_operator()  —— 「写一个算子：…」走代码生成
   └─► 规划
        ├─ 有大模型：llm_plan()  — 图层清单+字段+算子 schema → JSON 计划
        │     · 提示词里写死 {tool, desc, args}，数据区声明为不可信输入
        │     · 返回后 normalize_plan() 归一（兼容 op/params、别名、参数摊平）
        │     · JSON 解析失败/被截断/429/5xx 会重试或提高 max_tokens
        │     · 仍失败 → 回退规则引擎，并静默 60 秒（避免每条都卡）
        └─ 无大模型：规则引擎 — 拆句（然后/再/；）→ 图层名模糊匹配 → 单位数字抽取
                                                    → 上一步输出自动串给下一步
   │
   ▼
validate_plan(): app/tool_registry.py 的 schema 校验（类型/枚举/必填/图层/几何类型）
   │  不通过 → 0 副作用拒绝，或让模型修复
   ▼
run_agent(): 逐步执行，产出步骤卡片数据
   · `$prev` 表示上一步产出；上一步没建层则沿用它的输入图层（链条不断）
   · 任一步失败 → 把失败步骤+错误+当前 schema 回灌给模型，最多修 2 次
   · 图层/字段不明确 → clarify，前端渲染可点选项
   · 每步记录 elapsed / message / warnings / data（小表）/ 新图层 meta
   · 全部结束后 note_result() 记住最近工具/参数/结果层，供下一轮指代
```

规划器**永远不直接改数据**，只产出「计划」这一数据结构；执行、建层、撤销登记都在 `run_agent` 之后由主窗口完成。
这样规则引擎和大模型走的是同一条执行路径，行为可对比、可测试。

---

## 5. 算子体系（`app/engine.py` + `app/raster_ops.py`）

- 签名统一：`op(store, layer, **args) -> Result`，第一个参数是 `Store`（便于跨图层操作）；
- **矢量算子**在 `engine.py`，**栅格算子**在 `raster_ops.py`；两边共用 `Result` 和
  `Store`，但 `raster_ops` 顶层不 import rasterio（启动不加载 GDAL，执行时才惰性导入）；
- **CRS 策略**：距离/面积运算前把几何投到 **CGCS2000 3 度带**（按数据中心经度选带，EPSG:4534–4554），
  境外退回 UTM；结果字段统一带 `_m` / `_m2` 后缀；
- **几何有效性**：入口处 `make_valid` 并计数（>2 万要素的图层跳过逐个校验）；
- **文本型 ID**：Shapefile 的 `osm_id` 是字符串，表达式里写数字会自动补引号，
  否则 `osm_id == 4814005` 会静默筛出 0 条；
- **栅格结果落盘**：裁剪/重投影/重采样/计算/镶嵌的结果写到 `data/cache/R*.tif`，
  用 `read_info()` 只读头信息登记成 `RasterLayer`；`cache_path` 指向派生文件，
  `Store.remove/clear` 会清理，原始影像不动；
- **栅格算子按窗口/块处理**：裁剪读窗口、重投影按输出块、计算按 1024² 块、
  分区统计按要素 `geometry_window`，不会把大影像整幅读进内存；
- **自定义算子**：`custom_ops.py` 先用 AST 白名单拦截 `import / while / exec / read_pickle / to_file` 等，
  再在受限命名空间里跑；先拿前 200 个要素试跑，确认后才落盘到 `data/operators/`，
  重启自动装回，与内置算子同权（工具表、提示词、工具库三处同步可见）。
  **这不是 OS 级沙箱**，只应运行可信代码；算子名不能覆盖内置算子，执行时传原图层副本以守住「只读」。

---

## 6. 交互状态

| 状态 | 存在哪 | 要点 |
|---|---|---|
| 选区 | `mapview._sel = {layer_id: np.ndarray}` | 只作用于当前图层；发送指令时复制成 `原名_选中N` 独立图层再运算 |
| 高亮 | `mapview._hl = (layer_id, pos)` | 属性表点行 → 高亮 + 缩放；和 hover 分开，互不覆盖 |
| 撤销栈 | `app._undo_stack`（20 步） | 只记「加图层 / 删图层 / 改名」；重做需要图层对象，所以存 `(lid, layer)` |
| 贴底 | `chat._stick` | 用户在底部才跟随；`rangeChanged` 兜住「内容后来才长高」的情况 |
| 载入进度 | `app._load_total/_done/_cancel` | 按文件推进；取消 = 当前文件读完就停，已载完的保留 |

---

## 7. 验证与性能工具

改渲染或算子前后，按这个顺序跑：

```bash
.venv\Scripts\python.exe tools\test_agent_v2.py     # 工具契约/引擎/多轮/自定义算子安全
.venv\Scripts\python.exe tools\test_raster_ops.py   # 8 个栅格算子 + 规则规划 + $prev
.venv\Scripts\python.exe tools\test_raster.py       # 栅格载入/混合渲染/显隐/缩放
.venv\Scripts\python.exe tools\test_raster_tiles.py # 栅格 tile cache 首帧/平移复用
.venv\Scripts\python.exe tools\test_raster_source_cache.py  # 源块/overview 选择/跨缩放复用
.venv\Scripts\python.exe tools\test_overview_auto.py        # 缺 overview 时后台补 .ovr
.venv\Scripts\python.exe tools\test_agent_llm.py    # 假 LLM：校验修复/执行修复/澄清/reply
.venv\Scripts\python.exe tools\verify_render.py     # 完备性 + 像素比对（最该看的）
.venv\Scripts\python.exe tools\test_provider_render.py  # provider 只读/bbox 渲染一致性
.venv\Scripts\python.exe tools\test_provider_stream.py  # Arrow 惰性流：首批早于全量
.venv\Scripts\python.exe tools\test_vector_lod_cache.py  # 投影图层简化 LOD 缓存 / 平移过滤
.venv\Scripts\python.exe tools\test_render_guards.py      # 旧 provider 范围后台化 / 在线瓦片上限
.venv\Scripts\python.exe tools\test_chat_persist_cards.py # 重启后恢复澄清卡/计划卡/步骤卡
.venv\Scripts\python.exe tools\test_no_hover.py          # 悬停已移除：移动不触发拾取
.venv\Scripts\python.exe tools\test_parallel_layers.py   # 并行层 job 与串行逐像素一致
.venv\Scripts\python.exe tools\bench_vector_5m.py --generate  # 5M 点：首帧/全图/城市窗口
.venv\Scripts\python.exe tools\build_spatial_index.py layer.shp  # 提前建 .qix
.venv\Scripts\python.exe tools\perf_profile.py      # 一帧耗时拆到 构建/简化/绘制/合成
.venv\Scripts\python.exe tools\perf_wide_view.py    # 宽视野：整层流式读 vs 粗路径缓存
.venv\Scripts\python.exe tools\perf_label_latency.py  # 标注：按视口重读 vs 整层锚点表 + 拖动跟随
.venv\Scripts\python.exe tools\test_ux_batch.py     # 选区/撤销/属性表联动
.venv\Scripts\python.exe tools\test_attr_table_provider.py  # 属性表不加载全量几何
.venv\Scripts\python.exe tools\test_chat_table_layout.py     # 执行卡小表格不裁行
.venv\Scripts\python.exe tools\test_layer_style.py           # 图层样式与要素标注
.venv\Scripts\python.exe tools\test_online_map.py            # 在线地图 URL/天地图/Token/参数/瓦片/WMS/图层登记（离线）
.venv\Scripts\python.exe tools\test_online_tiles_parallel.py  # 在线瓦片并发下载（并发度/耗时/落位/取消/失败/缓存）
.venv\Scripts\python.exe tools\test_db_conn.py              # 数据库连接：配置/假驱动取数/连接树/双击加图层/页签
.venv\Scripts\python.exe tools\test_db_provider.py          # 按视野取数：SQL 形状/1 万一批/探测/拾取/会话描述
.venv\Scripts\python.exe tools\test_render_backend.py       # CPU/GPU 后端：配置/切换/设备坐标绘制等价性/设置面板
.venv\Scripts\python.exe tools\test_memory_budget.py        # 内存：启动不导入 pandas/geopandas/pyproj、pyogrio 不连坐、低内存模式
.venv\Scripts\python.exe tools\test_tool_manage.py           # 工具库管理（启用/停用/自定义工具编辑）
.venv\Scripts\python.exe tools\smoke_app.py         # 整机冒烟 + 截图
```

`perf_roads.py` / `perf_backend.py` 是「换实现之前先量一下」的工具：
前者比笔宽/端帽/抗锯齿，后者比 CPU 光栅与 OpenGL。

---

## 8. 扩展指引

**加一个算子**：矢量算子在 `engine.py` 写 `_my_op(store, layer, ...) -> Result`，栅格算子在
`raster_ops.py` 写同名签名并加入它的 `OPERATIONS`；然后在 `tool_registry.py` 加 `ToolSpec`
（参数 schema / 模板 / 分组 / 中文名），工具库按钮、大模型提示词、规则校验三处自动可见。
栅格算子记得只在函数体里 import rasterio，保持启动惰性。

**加一个渲染特性**：先想清楚它属于哪一层——几何构建（`_build_*`）、绘制（`_paint_layer`）、
还是交互叠加（`_draw_*`，画在屏幕坐标系）。要改画笔，记得世界坐标下必须 cosmetic。

**加一个交互**：状态尽量放在 `MapView`（视图相关）或 `MainWindow`（文档相关），
两者通过信号通信（`selectionChanged` / `picked` / `mapMenu`），别互相直接调方法。

---

## 9. 与 QGIS 渲染管线的对照

| QGIS | 本实现 | 状态 |
|---|---|---|
| `QgsVectorDataProvider::getFeatures(filterRect)` | `VectorProvider.iter_bbox()` + `pyogrio.open_arrow()` | 已对齐 |
| `QgsFeatureIterator` 惰性取要素 | `pyarrow.RecordBatchReader` 逐批产出 | 已对齐 |
| `QgsVectorLayerRenderer::render()` | `vectorstream.paint_stream_layer()` 按层画到独立 QImage | 已对齐（简化版符号） |
| `LayerRenderJob::image` | 每层一张整视口 `QImage` | 已对齐 |
| `QgsMapRendererParallelJob::composeImage()` | 常驻 `_ComposeWorker` 叠层 | 已对齐 |
| `QgsFeedback::cancel()` | `_RenderJob.cancelled` + batch 边界检查 | 已对齐 |
| `QgsMapRendererParallelJob` 并行层 job | `_render_job_parallel()`：每层一个任务、各画各的 QImage，按原顺序回传 | 已对齐（`GIS_AGENT_PARALLEL_LAYERS=0` 可退回串行对照） |
| `QgsFeatureRenderer` / symbol / `QgsPalLayerSettings` | 每层可配填充/描边/点符号 + 单字段标注（字号/颜色/白边） | 部分对齐（无分类/分级符号、无表达式标注、避让是简化版） |
| 矢量瓦片 / 预生成金字塔 | 无；靠 bbox + 简化 + 分块 | **未对齐** |
| Shapefile `.qix` | 后台自动补 sidecar | 已补齐 |
| 栅格 `QgsRasterIterator` 分块 | `rasterio.read(out_shape=...)` 按视口抽像元 | 行为等价 |
| 栅格 `QgsRasterBlockCache` | `RasterSourceCache`：overview 层固定 256px 源块 + LRU | 已对齐（源块级；另有屏幕 tile 层） |
| 栅格 overview 选择 | `select_overview_index()` 选不粗于目标分辨率的层 | 已对齐 |
| 栅格 overview 生成 | 载入询问 + 首次渲染缺层时后台 `.ovr` | 已补齐 |

所以“严格复刻”目前落在**数据取用、逐层 QImage、并行层 job、合成、取消**这条主链上；
符号系统、标注、矢量瓦片仍是 QGIS 的完整实现才有的部分。
500 万点的流畅度靠上面第 3 节的像素桶 + 惰性 Arrow 流，而不是靠抽样。

## 10. 已知边界

- 源文件 provider 打开只读文件头（毫秒级）；首屏的 bbox 读取在无空间索引的 Shapefile 上
  仍是顺序扫描，只是不把范围外要素读进内存。应用会在后台补 `.qix`，GPKG 有索引时更快；
- 5M 点全图实测（1000×700）：首帧 ~200ms、整帧 ~6s；城市窗口 ~0.65s。全图仍不是
  60fps，因为 5M 个 WKB 解码 + 5M 次坐标投影本身约 2.6s；这是“渐进可用”而不是魔法。
  线/面 5M 仍按块建路径，性能取决于顶点总数，当前没有矢量瓦片/预生成金字塔；
- 投影坐标的大多边形图层（21k 块 / 4480 万顶点）首帧仍需约 4s 解码 + 简化；
  之后同档位平移约 0.2s，跨 4 倍简化档位重建一次约 4~5s。渲染 LOD 缓存只存
  简化几何（上限 96MB），不是原始全量；
- provider 大图层（`_gdf is None`）的点击拾取只查属性，不建全量索引；框选 `_select_rect()`
  仍不支持整层框选，`zoom_to_feature()`/属性表点行改成 provider 单要素读取，不再加载全量几何；
- 栅格有两层缓存：**源块**（overview 层固定 256px，键不含视口，跨缩放复用）
  和**屏幕 tile**（同一 scale 平移复用）。源影像小于 200 万像元时自动关闭
  屏幕 tile（整窗更快，也避免小块边界误差）。仍有边界：跨 overview 层的
  新块要首次读取；没有 overview 时源块路径不启用，回退 `read_window()` 的
  整窗/目标块路径，同时由后台 overview 管理补 `.ovr`——所以大图最终仍应
  有金字塔；`overviewNeeded` 只对与当前视口相交的栅格发，视口外的图层不会
  触发 `.ovr` 生成；
- 大栅格读取有两条内存保护：`GDAL_CACHEMAX=128 MB`（否则 GDAL 按物理内存
  放大缓存）和超过 400 万源像元时的 256×256 目标块分块读取。无 overview 的
  448 MB / 20673×29673 TIFF 实测 WorkingSet 从 1.4~1.9 GB 降到约 85 MB，
  代价是首帧更慢；有 `.ovr` 时读取走缩减层，0.3 s 级。
- 点像素桶只对 `Point/MultiPoint` 生效；线/面靠简化 + 分块，不做像素级聚合；
- 放大级别的 1 秒左右主要在几何构建（每个顶点一次 `path.lineTo`）与简化，属于每级只付一次的成本；
- 单机单会话，图层存内存，关窗即清空（需要留存就导出 GeoJSON/GPKG）；栅格派生结果写
  `data/cache/R*.tif`，随图层删除/清空清理；
- 栅格工具覆盖体检/裁剪/重投影/重采样/计算/分区统计/镶嵌/转矢量，但没有栅格属性表、
  没有伪彩色/拉伸面板。
