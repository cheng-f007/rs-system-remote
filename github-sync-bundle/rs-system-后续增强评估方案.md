# RS-System 后续增强评估方案

> 评估性质：3 组专家并行只读评估 + 首席裁决。
> 评估对象：色带切换、`_aoi_window` 重投影根治、WorldCover 在线伪标签。
> 基线：全量 110 passed / 3 skipped；当前交付包 `/workspace/rs-system-optimized.zip`。

## 实施状态更新（2026-12-03，用户裁决「增强与检索一起做」）

下表为原评估方案的执行结果；原评估正文保留作决策依据。

| 增强项 | 原裁决 | 本轮状态 | 结论 |
|---|---|---|---|
| 色带切换 | 下轮最小闭环 | **已实施** | `RAMP_DEFS` 单一源 + eco 补齐 + 预览重着色 + 卷帘 A/B 同色带；7 用例；全量 138 passed |
| WorldCover 伪标签 | 下轮先离线 A/B | **A/B 已做，未接入** | 真数据 WC 取数成功、6 类均衡、OA 0.82 vs tree 1.0（自蒸馏虚高）；无独立真值无法证伪增益，维持 tree，待 `--reference` 判定 |
| `_aoi_window` 根治 | 暂缓 | **仍暂缓** | 无真实旋转 AOI 案例，重构风险高于收益 |

同期另完成：陆探一号下载功能下线 → CRESDA 官网检索助手（详见研讨报告 4.21）。全量测试由 110 → **138 passed / 3 skipped**。

## 一、总览（首席裁决）

| 增强项 | 收益 | 改动范围 | 风险 | 工作量 | 建议排期 |
|---|---|---|---|---|---|
| 色带切换（9 指数重渲染） | 中高 | 中（后端渲染+API+前端控件） | 中（色带双源/图例失同步/卷帘 A/B 不一致） | 4–6 人日 | **下轮**（先做预览重着色最小闭环） |
| `_aoi_window` 重投影根治 | 低中 | 大（核心读带链路） | **高**（易破 11 项网格回归与 100% 有效结果） | 5–8 人日 | **暂缓** |
| WorldCover 在线伪标签 | 中（打破误差相关） | 中（取数-训练-API-测试链路未通） | 中高（语义/时相错配、外部服务可用性） | 2–3 人日 | **下轮**（先离线 A/B 验证增益） |

**一句话裁决**：本轮不实施任何一项；下轮优先做「色带切换最小闭环」和「WorldCover 离线 A/B」，暂缓 `_aoi_window` 根治（无真实旋转数据驱动，重构风险高于收益）。

---

## 二、逐项评估

### 2.1 色带切换（9 指数按色带重渲染）

**收益**：中高。9 指数预览可换色带，跨期对比更直观；指数值无需重算，可基于已存 TIF 重着色，成本可控。

**改动范围**：
- `registry.py`：统一色带表并补元数据。现状存在**双源**——`CLASS_COLORS` 与 `utils.RAMPS`，且 RSEI 的 `eco` 在 `RAMPS` 缺失、静默回退 `veg`（应补齐）。
- `utils.py`：重着色函数 + 分级符号化文件（`.qml`/`.lyrx`）重建。
- `pipeline.py`：`emit`/`ProcessIn` 增加色带参数透传。
- `app.py`：新增色带查询/预览重渲染接口。
- `frontend/app.js`：预览控件 + 图例 + 卷帘对比两图共用色带。
- 测试：色带一致性 + 卷帘 A/B 同步。

**风险**：
- 预览 PNG 与 `stats.json` 图例、分级图、`.qml`/`.lyrx` 可能失同步 → 需统一由色带表驱动。
- 卷帘对比 A/B 两图色带不一致会误导判读 → 强制同色带或显式标注。
- 历史任务重跑可能覆盖用户色带选择 → 色带选择存任务元数据而非产物。

**工作量**：4–6 人日（仅预览重着色 3–4 人日）。

**建议排期**：**下轮**。最小闭环 = 统一色带表 + 预览重着色 + 前端控件；全量分级图/符号化文件重渲染暂缓。

### 2.2 `_aoi_window` 重投影根治

**收益**：低中。当前实现仅取对角线 2 角点 warp 包络，旋转/大 AOI 仍可能残留 1 像元偏差；根治可去掉读带后对齐兜底依赖。

**改动范围**：`utils.py`（`_aoi_window`/`read_band_grid`/`read_profile`/`_repeat_align`）、`pipeline.py`（`_prepare`/`SceneCtx`）、`geom.py`；回归覆盖 11 项网格对齐测试 + 真实 6 指数 100% 有效结果 + 需新增旋转 AOI 基准数据。

**风险**：**高**。核心读带链路易破坏已通过的 11 项回归与端到端 100% 有效结果；当前**无真实旋转数据源**，收益难以验证；placeholder CRS 下 NaN nodata 的旋转 bilinear 隐患未被测试覆盖。

**工作量**：5–8 人日。

**建议排期**：**暂缓**。理由：现有 reproject 兜底已保证形状与配准正确、端到端通过；缺真实旋转数据驱动，不宜冒险重构核心链路。若后续遇到真实旋转 AOI 精度问题，再以「先造基准数据、后重构」方式立项。

### 2.3 WorldCover 在线伪标签

**收益**：中。现有 `samples.py` 的 tree 通道与决策树同源，属"规则自蒸馏"，误差相关；WorldCover 是独立全球产品，可打破误差相关，对草地/灌丛/农田等易混类有增量价值。但局限明显：
- WC 仅 11 类，`WC_MAP` 已丢弃裸地/冰雪/苔藓；`80/90→湿地水体`、`95→森林` 为粗糙合并。
- 10m 与 Sentinel 匹配，但与 30m Landsat 需重采样。
- 2021 年产品与景日期/季相不一致（`accuracy.py:138` 已对 >30 天给 WARN）。
- 输入影像云影导致标签错位。
- WC 非实地真值：若验证集也用 WC，OA/Kappa 会虚高，不能算精度提升。

**改动范围**：可复用 `samples.py` 的 `WC_MAP`、`worldcover_tile`、`wc_cog_url`、`_erode_boundaries`、`stratified_sample`；但**缺 `samples_from_worldcover` 实际取数**。需改：`samples.py`（COG 开窗投影对齐 + 重映射）、`ml.py`（train 增加 source 分支与 meta 标注）、`app.py`（白名单放通）、`test_eco_ml.py`（补 3–5 例网络失败/对齐/降级）、README 边界声明。`scenes.json` 无 bbox/center，需从栅格 profile 或 AOI 推算。

**风险**：
- 公共 S3 免鉴权（无账号配额成本），但跨境可用性/超时/限流是主要风险。
- 必须带超时重试、失败降级回 tree、按 `{tile}/{version}` 本地缓存（推荐 rasterio `/vsicurl` 开窗读，避免下载 3° 整幅数百 MB）。
- 标签噪声直接抬高训练上限；无独立标注时收益无法证伪。

**工作量**：2–3 人日（实现 1.5、测试 0.5、离线 A/B 与文档 0.5–1）。

**建议排期**：**下轮**。先离线小样本 A/B（tree vs WC vs 本地标签），确认有显著增益再上线；不宜本轮直接接入。

---

## 三、建议的下轮执行顺序

1. **色带切换最小闭环**（收益确定、风险可控）：统一色带表 → 预览重着色 → 前端控件 + 图例 → 卷帘 A/B 同色带。
2. **WorldCover 离线 A/B**（低成本验证）：补 `samples_from_worldcover` 取数 → 小样本对比 → 有增益再接入 API；否则维持决策树伪标签。
3. **`_aoi_window` 根治**：保持暂缓，待积累真实旋转 AOI 案例后再立项。

> 本方案不改动任何代码；如采纳某项，需按「多专家评估 → 首席裁决 → 实施 → 回归 → 打包回写」流程另行推进。

---

## 四、本轮追加实施：SHP × 边界 空间匹配表单（用户新增，已完成）

**需求**：输入 SHP 要素 + 检索边界 + 覆盖度百分比，自动匹配出表单。

**三专家评估共识与裁决**：
- 覆盖度默认取「要素被边界覆盖 %」（A 基准），第二基准「边界被要素覆盖 %」可切换，字段分离不与检索页覆盖度混用。
- 输入走前端 shpjs 转 GeoJSON（服务端不解析二进制 SHP），零新增依赖、不落盘。
- 面积按 LAEA 等积投影（米制）计算，避免经纬度畸变；非 WGS84 坐标直接拒绝并提示重投影。
- 入口复用检索下载页，守住历史滚动/焦点约束。

**状态**：✅ 已完成并通过端到端验证。新增 `/api/spatial-match`（匹配）+ `/api/spatial-match/export`（CSV/GeoJSON 导出），前端匹配面板 + 可排序结果表 + 地图高亮 + 导出，`tests/test_spatial_match.py`（10 用例）。全量测试 **148 passed / 3 skipped**。

**已知边界**：SHP 需为 WGS84 经纬度（CGCS2000/UTM 投影须先重投影）；单次上限 5000 要素 / 20 万顶点 / 返回 200 条；结果内存缓存 1 小时，过期需重新匹配。

> 后续若需「检索结果影像 footprint 批量入表」「匹配结果直接驱动指数处理」可作为增强项另立评估，本轮未纳入。

---

## 五、本轮追加实施：矿山专题与生态监测 上传边界裁剪（用户新增，已完成）

**需求**：矿山专题、生态监测两页都增加上传边界裁剪功能，与指数处理/时序分析口径一致。

**三专家评估共识与裁决**：
- **后端零改动**：矿山 3 接口、生态 4 接口的请求模型均已有 `clip` 字段，链路 `_resolve_clip` → `_mining_scope` → `mask_for_grid()` 已支持逐像元裁剪；缺口纯在前端未接入。
- **状态独立**：`miningClipAoi` / `ecoClipAoi` 各自上传、各自释放，不与检索页/时序页 AOI 互相干扰；重传前释放旧 id。
- **phase3/4 不传 clip**：三期/四期消费已落盘 codes 栈，裁剪须在「单景分类」逐景完成并保证跨期同边界，`ecoSeriesPost()` 保持无 clip。
- **守滚动坑**：不新增 focus/wheel 监听，边界控件不形成嵌套滚动容器。

**状态**：✅ 已完成并通过浏览器端到端验证。新增 `tests/test_mining_eco_boundary.py`（18 用例），全量测试 **166 passed / 3 skipped**。

**端到端实测**：两页上传即启用、aoi_id 相互独立；`/api/mining/bare-grade`、`/api/eco/classify|growth|ml-predict` 请求体均带 `clip:{aoi_id}` 且 `bbox:null`；移除/重传生命周期正确；上传后仍可上滑（焦点在 BODY，无 file input 锚定）。

**已知边界**：临时边界仅存服务内存，不落盘/不进历史，移除或重启后需重新上传；跨期分析须用同一边界逐景分类以保证可比；裁剪为逐像元多边形判定（非外包矩形），边界外为 NoData、面积只计边界内像元。

---

## 六、本轮反馈修复：上传失败可见性 / 二期正名 / 全系统体检（已完成）

**用户反馈**：「生态监测的边界上传异常」「怎么只有 1 3 4 5 期，二期呢」「整体检查下，不想再出现不该有的 BUG」。

**已修复（多专家诊断 + 首席裁决）**：
- ✅ **边界上传静默失败（"上传异常"根因）**：四处上传（检索/时序/矿山/生态）catch 后被 setState 覆盖错误提示。改为 catch 内 `return` 保留错误、暂存 `oldAoi` 成功后才释放。浏览器实测非法边界错误可见、重传失败保留旧边界。
- ✅ **ZIP 上传后「开始处理」提示未勾选**：上传成功加入 `selScenes`。
- ✅ **number 空值静默归零**：空/非有限值跳过该键。
- ✅ **生态二期正名**：功能本就存在（六类分类），原误标「一期·本底反演」；一期实为 GF/SV1 数据接入在检索页。子标签改为「二期·生态分类（本底）」，README 同步，期次现为 二/三/四/五 连贯。

**状态**：新增 `tests/test_upload_error_regression.py`（7 用例），全量测试 **173 passed / 3 skipped**。

**列入后续增强（本轮未改）**：
- `/api/aoi` 缺 CRS 校验：投影坐标（CGCS2000/UTM）会被接受，与 `spatial_match.py` 的 `_lonlat_ok` 拒绝口径不一致。建议统一 bounds 校验并明确 400 提示重投影。
- 认证头不匹配：`RS_AUTH=1` 时前端发 `Bearer`、后端只认 `X-Local-Token`/cookie（默认关闭，非默认场景）。
- LST 差值极性语义、跨期 water/fragmentation 景数校验、InSAR 并发临时文件、ML 预测 busy 锁、README 过时引用与 InSAR 空态文案。

> 专家静态提出的 `/api/eco/urban` with_green "400" 经实测不成立（有 try/except 兜底，返回 200 并降级 warning），未做改动。

---

## 七、UI 重构：模块分类 + 数据看板 + 陆探检索独立（用户本轮新增，已完成）

**用户诉求**：陆探一号检索助手另起模块，不与检索下载混放；UI 重新设计、各功能模块重新分类，新增大数据看板。

**多专家并行评估**（UI/UX / 前端架构 / 后端数据 / 信息架构）后裁决实施：

- **导航重分类**：左侧栏由 9 项平铺改为 5 组 11 项——概览〔数据看板〕、数据获取〔检索下载、陆探检索〕、分析处理〔指数处理、时序分析、InSAR 形变〕、专题应用〔矿山专题、生态监测〕、系统管理〔自动任务、历史记录、设置〕。分组标题 `.rail-sep`，不折叠，窄屏降级细线 + 纯图标。数据看板为默认首屏。
- **陆探检索独立**：新 `data-tab="lutan"` 独立页，独立地图/AOI/时间/重叠度，复用 `/api/lutan/assist` 与弹窗；检索页去掉 lutan radio 与 SAR 残留提示；InSAR/README 文案同步。自动任务 lutan 目录监控保留。
- **数据看板**：定位"本地资产驾驶舱"（非实时云端大数据）。KPI + 环形 + 7 日趋势 + 进行中任务 + 最近活动 + 快捷入口，全部读现成接口，后端零改动；纯 CSS/`var()` + 内联 SVG，不引第三方库、不新增内滚容器。

**状态**：新增 `tests/test_dashboard_lutan_ui.py`（12 用例），全量测试 **185 passed / 3 skipped**；浏览器端到端验证看板渲染、磁盘兼容（253 GB）、明暗主题、陆探引导弹窗、AOI 取 bbox、快捷跳转、上传后上滑无回归。

**后续可选增强（本轮未纳入）**：
- 看板如需更细的专题成果指标（尾矿库面积/生态六类占比/形变统计趋势），可新增轻量聚合接口 `GET /api/stats/overview|results|storage`，避免前端逐场景拉取。
- 趋势图目前按历史记录条数统计；如需按指数类型/传感器分色堆叠，需 history 补更细的产出字段。
- 陆探独立地图底图为在线瓦片（与检索页一致）；如需完全离线底图，需另备本地瓦片包。

---

## 八、本轮进阶优化：GitHub 取长补短 + 命名规范 + 需求核对 + 确定性缺口修复（用户新增，已完成）

**用户诉求**：对现在所有功能在 GitHub 搜索可应用项目取长补短；检查所有功能命名规范；核对历史对话与需求实现情况；对整项目做进阶优化。

**三专家并行评估 + 首席裁决**：

| 评估维度 | 结论要点 |
|---|---|
| 代码库体检 | 81 API 端点、前端 5 组 11 tab；18 项命名问题（基础风格健康，问题集中在跨模块缩写/别名/语义碰撞）；74 条历史诉求逐条核对，明确需求均已闭环 |
| GitHub 调研 | 7 方向 30+ 项目，低成本高收益 5 项（rioxarray/shapely2/sklearn Pipeline/titiler/Py6S），中长期 4 项（STAC/InSAR 流水线/DAG/元数据平台） |
| 首席裁决 | GitHub 建议多为核心重构，按历史"重构风险高于收益则暂缓"先例列入中长期；本轮只做 3 路交叉确认的 6 项确定性缺口 |

**本轮实施（6 项，实证复现后修复）**：

| # | 缺口 | 修复 | 状态 |
|---|---|---|---|
| 1 | LST/TVDI/BSI 差值极性语义反转（升温被判"变好"） | `app.py` 加 `_LOWER_IS_BETTER` + `_change_stats()`，翻转统计口径与 note；TIF/色带不变 | ✅ |
| 2 | `/api/aoi` 无 CRS 校验（投影坐标算出 910 亿 km²） | `geom.py:parse_aoi` 加 WGS84 经纬度校验（±0.5° 容差），400 提示重投影 | ✅ |
| 3 | `credsda_url` 拼写错误 | 后端键 + 前端读取 + 测试契约同步为 `cresda_url` | ✅ |
| 4 | InSAR 已下线下载文案残留 | README + app.js 清理误导文案 | ✅ |
| 5 | `syncSarFields` 遗留函数名 | 更名 `syncSourceFields`（3 处） | ✅ |
| 6 | README 章节编号乱序 | 8.4/8.5/8.6/8.7 严格递增 | ✅ |

新增 `tests/test_advanced_optimization.py`（13 用例）。全量测试 **185 → 198 passed / 3 skipped**；浏览器端到端 11 tab / 看板 / 陆探地图 / 主题切换全通过，无 4xx/5xx；JS/Python 语法检查通过。

**列入中长期（本轮未实施，避免核心重构风险）**：rioxarray/xarray 统一栅格 IO、STAC 统一检索层（pystac-client + odc-stac）、titiler 瓦片服务、MintPy/dolphin 式 InSAR 配置驱动流水线、eo-learn DAG 化、`/api/stats/overview` 聚合接口、认证头 Bearer 对齐（非默认场景）、`_aoi_window` 根治（仍暂缓）。空间匹配：shapely 已 2.1.2 且用 `prep()` 预筛，STRtree 向量化收益有限，不动。避坑：sentinelsat 已归档、stackstac 停滞、titiler 元包废弃需装分包、shapely 2.x 几何不可变。

---

## 九、本轮追加实施：参数说明预览（点击 ? 查看，用户新增，已完成）

**用户诉求**：在各项功能参数配置时，增加各项参数的说明预览（点击）。

**两专家评估（前端参数盘点 + 架构方案）+ 首席裁决**：
- 全系统约 77 个可调参数，绝大多数此前无说明机制；后端元数据（registry 的 label/formula/hint/min/max/options、rules.py 的 note/比较符）已是天然文案源，只是前端未暴露。
- 裁决：专用「?」按钮（非点标签，避焦点坑）+ 复用 `.modal`（非 popover，避滚动裁剪）+ 独立 `param-docs.js` + JS 自动注入静态按钮 + document 级事件委托。

**状态**：✅ 已完成。新增 `frontend/param-docs.js`（77 条说明 + 23 静态映射）、`app.js`（docBtn/openDoc/injectStaticDocButtons + 事件委托 + paramCtrl 生成问号）、`eco.js`（22 规则问号）、`index.html`（#doc-modal + 脚本顺序）、`style.css`（.doc-*，无内滚）。新增 `tests/test_param_doc_regression.py`（12 用例）。浏览器端到端实测点击弹层/三种关闭/不误勾选/22 规则/主题配色/滚动无回归。全量测试 **210 passed / 3 skipped**。

**已知边界**：说明为经验参考值（默认值/推荐范围取自后端元数据与文档），非实地标定结论；静态控件映射需随新增参数手工追加 `STATIC_DOC_TARGETS`（动态参数由后端 key 自动覆盖）。弹层内容刻意控制在短文案、不滚动，若将来单参数说明显著变长需重新评估弹层形态。

---

## 十、本轮追加实施：用户截图反馈 5 项 UI 异常集中修复（已完成）

**用户诉求**（附 4 张截图）：检索下载地图显示异常；SHP × 边界空间匹配区块移除显示（注掉不删）；指数处理预处理 UI 异常；点击上传边界后界面异常；ML 提示 lightgbm 未安装。

**前端专家交叉评估 + 首席裁决**：专家实测纠正了初判（AOD550 竖排系 `<sub>` 独占 flex item，非 doc-btn），并发现 doc-btn 被 flex-wrap 挤到第三行的二次副作用；首席据此确定 6 处精确修复。

**实施**：
1. `app.js`：tab 切到 download 时 `map.invalidateSize()`（地图瓦片 1→15）
2. `index.html`：AOD550 `<sub>550</sub>` → 纯文本（label 101→59px）
3. `style.css`：参数问号 label 改 grid（文案+`?` 同行、控件跨行），`.chk` 保留 flex；问号 y=3 / 输入框 y=38，label 87→77px
4. `index.html`：空间匹配区块整块 HTML 注释隐藏（287-340 行），JS null 守卫自动跳过
5. `app.js`：file input 焦点滚动恢复（click 捕获记位 + focus 兜底 + change blur 后异步还原）
6. `backend/eco/ml.py`：lightgbm 未安装提示补充"安装后需重启服务 + requirements 已含 + 仅五期受影响"；沙箱实测 lightgbm 4.7.0 已装、API 返回 available=true

新增 `tests/test_ui_fivefixes_regression.py`（8 用例）。浏览器端到端 7 项全通过、全局零 JS 错误。全量测试 **210 → 218 passed / 3 skipped**。

**备注**：修复 4 的真实场景（先滚到按钮可见再点击）滚动位置全程不变；playwright 从顶部直接 click 的跳变是测试工具自身 scrollIntoView 假象，非产品缺陷。SHP 空间匹配功能代码完整保留，去掉 HTML 注释即可恢复。

---

## 十一、本轮追加实施：热红外「无有效像元」运行错误精准诊断（已完成）

**用户反馈**：运行中出现 `RuntimeError: RuntimeError: 地表温度波段无有效像元（可能整幅被云掩膜剔除）`。

**多专家交叉评估**：
- 遥感算法专家：旧文案"可能整幅被云掩膜剔除"是**猜测**，真实根因至少三类——云掩膜剔除全部、边界裁剪后范围无像元、ST 波段定标/产品级别误判（哨兵-2 无热红外被误用、L1 误判为 L2、DN 全越界）。裸抛异常让用户拿到失败卡片后无法自助排查。
- 前端专家：`app.js:2194` 直接展示 `it.error` 原文，因此后端诊断文案质量直接决定用户能否自助解决，无需前端改动即可闭环。
- 架构专家：LST/TVDI/RSEI 三条路径共用 `ctx.st()`，诊断逻辑必须集中在 `SceneCtx`，避免三处重复；RSEI 本就允许无热红外 3 分量，不应被热度分量拖成整景失败。
- 首席裁决：采用**分级诊断 + 可操作建议**，不静默改数据语义（不自动关云掩膜重算），把选择权交还用户；RSEI 例外降级。

**实施**：
1. `pipeline.py`：`SceneCtx._st_unmasked()` 读取未应用掩膜的原始 ST 定标结果作对照；`st_nodata_detail()` 分 A 源数据/定标、B 边界裁剪全剔除、C 云掩膜剔除全部三类根因；`st_nodata_error()` 组装含诊断数据与建议的异常。
2. `lst.py`/`tvdi.py`：裸抛笼统文案改为复用 `st_nodata_error()`；TVDI 另拆 NDVI 全无效分支，避免误判为 LST 问题。
3. `rsei.py`：ST 整幅无效且 `allow_no_heat=True` 时降级 3 分量并标注，修正原本会误标「Sentinel-2 无热红外」的文案；`allow_no_heat=False` 时抛确诊异常。
4. 新增 `tests/test_st_nodata_diagnosis.py`（10 用例）。全量测试 **218 → 228 passed / 3 skipped**。

**用户侧效果**：同类错误现在会显示具体根因（如"云掩膜剔除了本景 100% 的像元…诊断：未掩膜有效像元 100%，掩膜策略 cloud，掩膜剔除 100%"）+ 建议（如"将掩膜策略改为 none 重试"），可直接照做；RSEI 场景不再整景失败而是降级产出 RSEI-3。

---

## 十二、本轮追加实施：整景重试模式（已完成）

**用户诉求**：遇到「边界裁剪后无有效像元」这类失败时，点击重试应触发整景处理，整景处理后再把结果按原边界裁剪输出。用户确认两点策略——入口「两者都加」（失败卡片 + 任务列表）、兜底「先兜底再提示」（整景后边界内仍无像元先自动关云掩膜重试，仍无再明确提示）。

**多专家交叉评估 + 首席裁决**：
- 遥感算法专家：根因有两层——① 边界内样本太少时 TVDI 干湿边拟合 / RSEI 主成分分析会失败，② 边界内含云时 ST 有效像元被云掩膜剔除。整景计算能同时缓解两者（全局统计样本充足、边界外晴空像元参与拟合），再把结果按边界裁剪即可。**关键约束**：统计分母必须仍用边界内像元数，否则 `valid_pct` 会被整景分母稀释失真。
- 后端架构专家：整景逻辑应集中在 `SceneCtx`/`run_indices`，前端只投递模式标志。裁剪必须放在 `emit()` 统一入口（TIF/预览/分级/统计共用同一 arr），不能在某个 runner 内单独做。兜底需要能重建 ctx 切换云掩膜策略。
- 前端专家：双入口都要复用同一后端端点；失败卡片数据（仅 sid+index）不足以还原原参数，应优先复用内存里匹配的失败任务（参数/边界几何完整），找不到才回退用当前 UI 参数。
- 首席裁决：**计算期跳过边界掩膜、输出期统一裁剪、stats 分母保持边界内、先兜底再提示、双入口复用同一端点**。

**实施**：
1. `pipeline.py`：`SceneCtx.__init__(full_scene=)`；`_build_mask()` 整景模式只返回云掩膜（仍调用 `_clip_mask()` 保留 `inside`）；新增 `_run_one_full_scene()` / `_full_scene_attempt()` / `_full_scene_failure()` / `_no_valid_in_clip()` / `_clean_index_dir()`；`run_indices(..., full_scene_retry=)` 路由；`_annotate()` 写回 `full_scene_retry`/`fallback_no_mask` 并注入质量预警。
2. `common.py`：`emit()` 在保存前对整景模式 `arr[~inside]=nan`，保证 TIF/预览/统计口径一致。
3. `app.py`：`ProcessIn.full_scene_retry` 字段；`api_process`/历史重跑透传；`POST /api/tasks/{task_id}/retry-full-scene` 端点；`_rebuild_process()` 读回标志（进程重启后重建保持整景语义）。
4. `tasks.py`：`retry_task(full_scene_retry=)` 强制覆盖新任务参数（进程内复用 `_job_specs` 完整 args、重启后走工厂重建）。
5. `frontend/app.js`：任务卡片失败态新增「整景重试」按钮、失败 err-card 新增按钮 + `fullSceneRetryFromCard()`（优先复用匹配失败任务，回退当前 UI 参数）、成功卡片新增「整景重试/无掩膜兜底」标签、`taskAction()` 支持新 action。
6. 新增 `tests/test_full_scene_retry.py`（16 用例）：覆盖掩膜分流、输出裁剪、兜底三态（成功/兜底/确诊）、静态契约、前端双入口标签。全量测试 **228 → 243 passed / 3 skipped**。

**用户侧效果**：同类失败点「整景重试」后，系统整景计算再按边界裁剪，边界内样本充足则直接出结果；若边界内确实全云，自动关云掩膜兜底并在结果卡片标注「无掩膜兜底」+ 质量预警；兜底仍无则给出带根因诊断与建议的明确提示，不再静默失败。

---

## 十三、数据处理批量上传与文件夹自动检索（已完成）

**用户需求**：所有的数据处理增加「上传文件夹自动检索该文件夹所有支持文件包和文件」；增加数据处理上传多选功能。

**专家评估**：
- 网页通（前端）：项目为原生 JS，跟随现状不引框架。三大数据处理入口为 `scene-file`（影像 ZIP）、`tif-file`（结果 TIF）、`insar-file`（LT-1 产品包）；其余 8 个为 AOI 边界矢量（一次只用一个，多选无意义，不纳入）。多选加 `multiple`；文件夹检索用 `webkitdirectory`，浏览器递归展开全部子目录文件，前端按后缀分类。
- 后端架构：`upload-tif` 已是批量；新增两个批量端点直接复用现有单文件端点（降为普通 async 函数调用），单文件逻辑零改动、零回归风险，逐文件 try 实现部分失败隔离。
- 测试 QA：覆盖端点存在性/签名、部分失败隔离、单文件兼容、前端多选与文件夹属性、后缀分类与汇总文案。

**首席裁决**：三入口全加多选 + 各配一个文件夹入口；文件夹检索后按后缀分流（.zip / .tif/.tiff / .zip+.tar.gz+.tgz），toast 报告「发现 N / 跳过 M」再批量上传；后端新增两批量端点复用单文件逻辑，旧端点完全兼容；KISS、不锁死框架。

**实施**：
1. `index.html`：三入口加 `multiple`；新增 `scene-folder`、`insar-folder` 两个 `webkitdirectory directory multiple` 输入。
2. `app.js`：新增 `DATA_EXT`（后缀分类）/ `filesOf` / `filesToForm` / `summarizeBatch`；`uploadTifFiles`/`uploadSceneFiles`/`uploadInsarFiles` 三批量函数；两文件夹 change handler 递归检索、分类后调用对应批量函数，无匹配文件时明确提示。
3. `style.css`：`.folder-label` 实线强调样式，与单文件入口区分。
4. `app.py`：`POST /api/upload/batch`、`POST /api/insar/upload/batch`，`_scene_id_of()` 提取 scene_id；逐文件 `await api_upload(f)` / `await api_insar_upload(f)`，成功进 ok、失败进 failed。
5. 新增 `tests/test_batch_upload.py`（12 用例），更新 `test_upload_error_regression.py`（selScenes 契约适配批量变量名）。全量测试 **243 → 256 passed / 3 skipped**。

**验证**：浏览器实测三入口 `multiple=true`、两文件夹 `webkitdirectory=true`、`DATA_EXT` 分类（大小写不敏感）、`summarizeBatch` 汇总文案；curl 实测 `/api/upload-tif` 批量上传 2 个 TIF 返回 2 条、`/api/upload/batch` 两个坏 ZIP 均进 failed 且端点返回 200（隔离生效）。服务与浏览器会话已清理，测试数据已删除。

**用户侧效果**：数据处理三大入口均可一次选多个文件批量入库；点「上传文件夹」选中任意文件夹，系统自动递归检索其中所有支持文件，按影像 ZIP / TIF / InSAR 产品包分类导入，并提示发现数与跳过数；个别文件损坏不影响同批其余文件入库。

---

## 十四、色带功能下线与研发重心转向专题应用（已完成）

**用户需求**：指数处理剔除色带相关功能，后续不做对应优化以及开发，重心放在专题应用模块。

**专家评估**：色带分两层。①用户可切换层（前端下拉框 + `/api/ramps`、`/api/recolor`）——用户可感知的"色带功能"，可安全剔除；②底层固定配色（`colorize`/`save_result`/符号化 QML-LYRX/专题图着色）——TIF 预览、分级统计、时序差值、生态专题图生成的渲染基础，删除会导致所有指数与专题应用出图失败，必须保留。专题应用模块（矿山/生态）本就不依赖色带切换。

**首席裁决**：仅剔除用户可切换层，保留底层固定配色；专题应用零改动。用户确认选择「仅剔除用户可切换层（推荐）」。

**实施**：
1. `index.html`：删 `select#result-ramp` + `label.ramp-pick`。
2. `app.js`：删 `rampMeta`/`activeRamp` 状态、`/api/ramps` 加载与 change 监听；`previewUrl()` 直返固定预览；`pickCompare()` 去 ramp 重着色但仍保留卷帘对比。
3. `style.css`：删 `.ramp-pick` 规则（`.legend-scale`/`.legend-ramp` 图例保留）。
4. `app.py`：删 `GET /api/ramps`、`GET /api/recolor/{sid}/{index}` 路由及 `recolor_preview` 导入；底层 `recolor_preview` 函数保留。
5. `tests/test_ramp_removed.py`（11 用例）新增，`test_lutan_assist.py` 路由测试改为 404 断言。全量测试 **256 → 265 passed / 3 skipped**。

**验证**：端点实测 `/api/ramps`、`/api/recolor` 均 404，OpenAPI 路径数 76 且不含两路径；底层调色板一致性、`colorize` 输出、专题应用 API 保留均通过测试。

**用户侧效果**：指数处理结果页不再有色带切换入口，预览使用各指数固定配色；卷帘对比功能保留；专题应用模块不受影响。后续色带相关需求不再优化开发，研发重心转向专题应用。

---

## 十五、每日定时自动归档（云 + 本地双备份，已完成）

**用户需求**：以后每天 12:00、16:00 自动进行项目归档，云归档 + 本地归档备份（本地归档路径 G:\rs_system）。

**专家评估**：云端自动化任务运行在云端 Linux 沙箱，可经资料库做云归档；但 `G:\rs_system` 是 Windows 本机路径，云端无法访问，属硬约束。用户确认选择「云归档自动化 + 本机备份脚本（推荐）」。

**首席裁决**：云侧由项目自动化任务实现，本地侧提供 Windows 脚本由用户本机承担。

**实施**：
1. **云端自动化（2 个任务）**：
   - `项目自动归档-云归档（每日12:00）`（id `17045609`，cron `0 0 12 * * *`）
   - `项目自动归档-云归档（每日16:00）`（id `17045635`，cron `0 0 16 * * *`）
   - 均：Asia/Shanghai、ACTIVE、遥感科学与技术首席专家；prompt 固化"打包→资料库归档→下载复核→清理"流程。
   - 注意：平台对 `BYHOUR=12,16` 仅解析首个时点，故拆为两个独立任务确保双时点触发（已 show 核验 cron 正确）。
2. **本机脚本（2 个，交付于 /workspace）**：
   - `local-backup.ps1`：按日期分目录 `G:\rs_system\项目归档-YYYYMMDD` 打包产物（四类目录 + 归档清单含 MD5），保留最近 30 天，写日志；`SourceDir`/`BackupRoot`/`KeepDays` 可配。
   - `register-backup-task.ps1`：以管理员注册两个任务计划 `RS项目归档备份-1200`/`-1600`，每天 12:00/16:00 触发备份脚本。

**验证**：两个云端任务 show 返回 cron 表达式正确、next_run_at 分别为当日 12:00/16:00；本机脚本关键参数（G:\rs_system、12:00/16:00、Compress-Archive、Get-FileHash、KeepDays）静态核对通过。

**用户侧效果**：每天 12:00、16:00 自动形成云（资料库）+ 本地（G:\rs_system）双备份。用户需在本机以管理员运行 `register-backup-task.ps1` 一次，并按本机实际项目路径调整 `local-backup.ps1` 的 `$SourceDir`。**待用户确认事项**：本机项目副本的实际路径。

---

## 十六、GitHub 产物同步体系（进行中，基线待用户建仓）

**用户需求**：后续同步将所有产物更新至 GitHub。

**专家评估**：
- DevOps：GitHub MCP 连接器在当前会话已授权（账号 `cheng-f007`），具备建仓/推文件工具；但实测 `create_repository` 返回 **403 Resource not accessible by integration**，`search user:cheng-f007` 无权限、profile README 404——连接器为 GitHub App 集成模式，权限**不含建仓**，且账号下无可推送仓库。
- 平台约束：项目定时自动化可用连接器仅资料库（tdocs-app），**不含 GitHub**——"云端定时自动同步到 GitHub"不可行，持续同步只能由本机脚本承担。
- 数据安全：源码目录含 611M 真实数据（`data/downloads` 560M + `results` 51M）与 `credentials.json`，必须排除；同步范围仅为工作区交付产物。

**首席裁决**：用户确认「新建私有仓库」+「一次性推送基线 + 本机脚本定时同步」。因连接器无权建仓，进一步确认由**用户手动建空私有仓库**，AI 先交付不依赖仓库的脚本，待仓库就绪后推送基线。

**实施（已交付）**：
1. `.gitignore`：排除 `data/`、`logs/`、缓存、`credentials.json`、`*.sqlite3`、`*.jsonl`、临时文件；源码包与全量归档包默认入库。
2. `github-sync.ps1`：Token 从 `$env:GH_PAT` 读取（不写 .git/config）、首次自动 clone 并抹除 remote 中的 Token、产物白名单同步（源码 zip / *.md / *.yaml / pw-config / *.ps1 / yuandatan_test / 全量归档包）、仅变更时 commit+push、日志对 Token 脱敏、无变化跳过空提交。
3. `register-github-sync-task.ps1`：管理员注册 `RS项目GitHub同步-1200` / `-1600` 两任务计划，与已有备份/云归档形成每日三轨同步。

**阻塞与待办**：GitHub 连接器无权建仓，需用户在 github.com 手动新建空私有仓库 `rs-system-remote`（可勾 Add a README）。仓库就绪后：① AI 用连接器推送基线（若 App 未被授权到该仓库，则改用本机脚本 + PAT 完成首次推送）；② 用户在本机设置用户级环境变量 `GH_PAT`（repo 权限 PAT）并以管理员运行注册脚本。**当前状态：脚本与文档已交付，基线推送待用户建仓后执行。**
