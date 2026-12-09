# 指数处理算法专家研讨与优化报告

> 组织方式：遥感首席专家主导，4 位专家并行审查（指数算法 / 大气校正与 6S / 管线与时序 / GIS 工程性能），共提出 25 项建议；经评估采纳 22 项（含两轮），1 项复核为误报，3 项列为遗留建议。二期生态分类另组织 4 位专家（土地覆盖分类 / 景观生态 / 干旱区生态遥感 / Web 工程架构）并行详细设计。三期/四期组织 6 位专家（景观格局 / 城市遥感 / 水文湿地 / 土壤水保 / 农业遥感 / Web 架构）并行设计 + 首席专家裁决。
> 验证方式：33 项 pytest 通过（1 跳过）+ 真实袁大滩矿区数据（127033 两期 Landsat C2 L2）回归 + 合成高分/高景场景 Playwright 端到端（含三期/四期 7 个交互按钮）。
> 日期：2026-11-25（二期 2026-11-30 更新，三期/四期 2026-11-30 实施）

---

## 一、基线审查结论（第一轮，已并入）

| 项 | 内容 | 依据 |
|---|---|---|
| 1 | RSEI 湿度分量系数按传感器自适应（Landsat→Baig 2014 OLI；Sentinel→Shi & Xu 2019 S2 MSI：0.2578/0.2305/0.0883/0.1071/−0.7611/−0.5308） | 原 S2 套用 OLI 系数有系统偏移；系数经 NASA/ESSD/ScienceDirect 多源核实 |
| 2 | RSEI 干度 IBI 改 Xu 2008 原始比值式 `a1/(a2+a3)`（原归一化差近似压低干度对比度） | Xu 2008 原始定义 |
| 3 | NDWI 注册表 formula/desc 与默认行为（MNDWI）对齐 | 语义一致性 |
| 4 | TVDI 干边 R²<0.5 拟合优度预警 | 结果可解读性 |

## 二、第二轮专家研讨采纳项（本次实施）

### 指数算法专家（采纳 7/8）

| # | 严重度 | 优化内容 | 落点 |
|---|---|---|---|
| 1 | P1 | **LST 分级按景分位自适应**（P2/25/50/75/98），替代固定 0/10/20/30℃——榆林矿区夏季景 LST 30.7~42.4℃，旧断点下几乎全落「酷热」档，新断点拉开 5 档有效分级；可切回固定模式 | registry+lst.py |
| 2 | P1 | **RSEI PC1 典型性校验**：绿/湿载荷为正、干/热为负，不满足时输出「非典型生态梯度」告警，防止跨期 RSEI 反向不可比 | rsei.py |
| 3 | P1 | **归一化范围记录**：normalize01 支持 return_range，RSEI 输出四分量与 PC1 的 0-1 对应物理区间（component_norm_range/pc1_norm_range），跨期可比可还原 | utils+rsei |
| 4 | P1 | **EVI2 备选**（2.5(NIR−RED)/(NIR+2.4RED+L)，Gitelson 2007）：免蓝波段，S2 蓝波段 20m 升采样与气溶胶敏感问题规避；实测 EVI2 mean 0.2797 vs EVI 0.2879 | ndvi_fvc+registry |
| 5 | P1 | **水体判定阈值参数化**（NDWI/RSEI 各自 water_th，默认 0 / 0.1），浑浊煤泥水、尾矿库建议 0.1~0.2 | water_soil+registry |
| 6 | P2 | TVDI 湿边拟合失败退化为常数时明示「结果偏保守」 | tvdi.py |
| 7 | P2 | FVC 裸土端元物理下限（P5<0.03 抬升+告警，防阴影/水体残留导致 FVC 高估） | ndvi_fvc.py |
| — | P2 | TVDI 高程混杂提示：**遗留**（系统无 DEM 数据源，待接入 DEM 后实施） | — |

### GIS 工程性能专家（采纳 5/6）

| # | 严重度 | 优化内容 | 效果 |
|---|---|---|---|
| 1 | **P0** | **RSEI PCA 重构**：协方差按 ≤100 万像元抽样估计，得分逐分量加权累加（不再 stack float64 全量矩阵）。8000² 全景内存峰值从 2-4GB 降到 ~200MB；抽样数学上等价——真实数据回归 RSEI mean=0.3520 与旧版逐位一致 | 内存 ↓90%，耗时秒级 |
| 2 | P1 | **SceneCtx raw/refl 双份波段内存释放**：反射率生成后释放原始 DN 波段（raw() 幂等可重读），大影像省 ~50% 波段内存 | pipeline.py |
| 3 | P1 | **GeoTIFF 写出优化**：tiled 512×512 + predictor=3（浮点差分预测），体积 ↓30-60%、写盘加快 | utils.py |
| 4 | P2 | **失败残留清理**：指数落盘中途失败时删除半成品结果目录，防止重跑前被误当有效结果 | pipeline.py |
| 5 | P2 | **降采样质量声明**：max_px 生效时 quality.warnings 注明「重采样估算值」 | pipeline.py |
| — | P2 | save_result 多次全量扫描：**遗留**（重构面大、收益中等，建议下版本专项处理） | — |

### 管线与时序专家（采纳 4/5）

| # | 严重度 | 优化内容 | 落点 |
|---|---|---|---|
| 1 | **P0** | **时序 valid_pct 分母修正**：裁剪时用边界内像元数（profile 附带 `_total_px`），不再被边界外 NoData 稀释；并对 valid<40% 或云掩膜≥50% 的景输出 `quality.warning`，防云污染景均值混入序列造成假台阶 | pipeline+app.py |
| 2 | **P0** | **PIF/直方图归一化剔除云像元**：fit_against 读取目标期 QA/SCL 生成云掩膜传入 fit_band，防止云整体抬高 gain、差值出现假变化 | normalize.py |
| 3 | P2 | **双线性对齐边缘守卫**：有效权重和 <0.2（源边缘只剩弱邻点）时置 fill，避免边缘噪声放大 | utils.py |
| 4 | P2 | （随 #1 附带）时序输出 max_px 降采样 note | app.py |
| — | P1 | 旋转网格 reproject 化改造、差值互相关配准容差检查：**遗留**（旋转网格场景在本系统数据源中不存在；互相关配准建议下版本专项） | — |

### 大气校正专家（采纳 3/6，1 项误报）

| # | 严重度 | 优化内容 | 落点 |
|---|---|---|---|
| 1 | P1 | **desert 气溶胶模型打通**：AEROSOL_MODELS 补 `desert`（α=0.7, SSA=0.90, g=0.75，6S IAER=4 口径 80% dust-like）。原 registry 有该选项但 preprocess 不识别、静默回落 rural——矿区西北干旱高粉尘场景校正偏差数个百分点 | preprocess.py |
| 2 | P1 | **DDV 暗目标云防护**：ddv_mask 增加"剔除蓝光前 40% 亮的候选点"，防薄卷云/云边缘把暗目标观测拉高、反演出虚假偏大 AOD（对齐 MODIS DT 的蓝光检验） | sixs.py |
| 3 | P1 | **DOS 亮地表守卫**：暗像元值>0.06（亮裸地场景更可能是地表信号）时强制告警建议改 6S/RT，防整幅系统性偏暗 | preprocess.py |
| 4 | P1 | 太阳高度角缺失静默取 40° 时输出 `sun_elev_assumed` 标记 | preprocess.py |
| — | P0 | "6S 逐波段独立反演 AOD"：**复核为误报**——pipeline._apply_6s 本就走 sixs.atcorr() 多波段入口共用一次 AOD，专家只审查了 DOS 分支 | 无需修改 |
| — | P2 | product 模式 diagnose 报告：**遗留**（diagnose 已实现未接入，收益低） | — |

## 三、真实数据回归验证

- **81 项 pytest 全部通过**（含本轮新增 RSEI 抽样 PCA/符号校验、湿度系数、IBI 比值式用例）
- 袁大滩 127033 景（有效像元 99.8%）：
  - RSEI mean=0.3520（与重构前逐位一致，抽样 28.3 万像元，0.1s）；载荷 绿+0.496/湿+0.506/干−0.517/热−0.480，PC1 占比 91.4%，通过典型性校验
  - LST 自适应断点 30.7/36.6/38.9/40.5℃（旧固定断点下 99% 像元挤在「酷热」一档）
  - EVI2 0.2797 vs EVI 0.2879（差异即蓝波段误差量级，符合预期）
  - NDWI water_th=0.15 生效，note 正确提示尾矿库场景用法

## 四、矿山环境监测场景适配说明

所有指数优化均以**矿山环境监测**为应用目标，对应关系如下：

| 矿山监测任务 | 对应指数/参数 | 本轮适配点 |
|---|---|---|
| 生态环境年度考核（复垦恢复评价） | RSEI | 湿度系数按传感器自适应、干度改 IBI 比值式突出排土场/采坑干化、PC1 典型性校验保证跨期可比、归一化物理区间记录可还原比对 |
| 矸石山/排土场自燃与热岛监测 | LST | 分位自适应分级——矿区夏季整体高温（30.7~42.4℃），固定断点失效；新断点可识别相对热异常区（自燃点、新排弃区） |
| 尾矿库/沉陷积水面积变化 | NDWI (MNDWI) | water_th 参数化（0.1~0.2），浑浊煤泥水比清澈水体反射特性偏正，需收紧阈值防漏提 |
| 植被长势与复垦植被覆盖度 | NDVI/FVC | EVI2 备选（矿区高粉尘 S2 蓝波段不可靠时）；FVC 裸土端元下限守卫防排土场阴影导致覆盖度高估 |
| 干旱半干旱矿区荒漠化/粉尘 | TVDI + 大气校正 | TVDI 干边质量预警；desert 气溶胶模型适配高粉尘场景；DDV 云防护防薄云高估 AOD；DOS 亮地表守卫防裸土场景整幅偏暗 |
| 多期动态变化检测 | 时序管线 | valid_pct/云预警防污染景混入序列；PIF 归一化剔云拟合防假变化 |

**矿山专项用法建议**（可直接在系统中操作）：
1. 复垦区评价：AOI 圈定复垦范围 → NDVI+FVC+LST 时序 → RSEI 两期对比（用 component_norm_range 核实可比性）。
2. 尾矿库监测：NDWI water_th=0.15 + 面积时序；浑浊期建议上调至 0.2。
3. 热异常巡查：LST class_mode="auto" 分级，取最高档（>P98）像元作为疑似自燃/新排弃热点。

### 4.5 矿山专题产品（第三轮新增，已上线）

新增「矿山专题」页签与 3 个后端接口（`backend/mining.py`，复用指数流水线的云掩膜/边界裁剪/定标），均输出面积表（km²）+ CSV 报表（`data/results/mining/`）：

| 专题 | 接口 | 算法 | 真实数据验证（袁大滩，2026-09-01 vs 2026-10-11 LC08/LC09） |
|---|---|---|---|
| 尾矿库/沉陷积水面积时序 | POST /api/mining/tailings-series | 逐景 MNDWI/NDWI > water_th 像元面积序列 + 首末趋势；water_th 默认 0.1（浑浊煤泥水 0.1~0.2）；有效像元 <40% 打质量标记 | 两期 0.100→0.081 km²，收缩 -18.9% |
| 采坑/排土场裸土分级 | POST /api/mining/bare-grade | 单景 BSI 四级（<-0.1 覆盖 / -0.1~0.1 轻度 / 0.1~0.3 中度 / >0.3 重度采掘面），面积表 | 中重度合计 46.2%（有效像元 100%） |
| 排土场变化/复垦检测 | POST /api/mining/dump-change | 两期 BSI 差值 >th=扩张、<-th=复垦；**NDVI 交叉验证**排除季相同步升降；跨传感器（LC08/LC09）自动告警建议 PIF 归一化 | 扩张 86.9% / 稳定 12.7% / 复垦 0.4%（跨传感器告警已触发） |

前端「矿山专题」页签：场景多选（复用 AOI 范围）、水体面积时序曲线（SVG）、分级/变化面积表、CSV 报表路径展示。新增 `tests/test_mining.py` 7 用例；全套 **88 项 pytest 通过**；Playwright 浏览器端到端三按钮实测通过。

### 4.6 全矿区生态监测 · 一期：高分本底反演（多专家研讨后新增）

四专家（遥感分类 / 土壤水保 / 景观格局 / 工程架构）并行研讨 + 首席专家裁决，确认四项决策：国产高分 GF-1/2/6 数据源、一期本底反演、决策树起步再上机器学习、退化指标接受"表观/风险"代理表述。

**研讨共识（4/4）**：NDVI/SAVI 不能单独分六类；高分与宏观定位存在尺度错配；盐渍化/沙化/侵蚀只能做代理指标；景观格局指标链路全缺。

**一期已实施（本底反演）**：
- 新增 `backend/downloader/gf.py`：GF-1/2/6 数据源说明、产品名解析、波段映射（GF B1=蓝/B2=绿/B3=红/B4=近红，与 Landsat 相反）、XML 定标系数提取、`/api/gf/info`
- `indexer.py`：GF 波段优先识别（避免与通用 `_B2` 规则冲突）；高分场景从产品名/波段文件名解析级别、日期，读取 XML 定标
- `preprocess.py`：GF 分支——L1A `ρ=DN/10000×gain+offset`（系数来自产品 XML，缺失时告警不静默套用）、L2A `ρ=DN/10000`；GF 中心波长表；`detect_level` 识别 `L1A/L2A`
- `app.py`：`_guess_source` 识别 GF；`/api/upload` 自动注册 GF 场景
- `tools/make_synth_gf.py` 合成 GF-2 PMS 产品 + `tests/test_gf.py` 7 用例；合成数据实测 NDVI 草地 0.82 / 水体 −0.67、SAVI 正常，上传 API 端到端识别通过。`tests/` 按前轮确认本已剔除，本轮因 GF 功能重建仅含 `test_gf.py`；交付包不含合成影像，2 个依赖合成数据的用例自动跳过（5 passed / 2 skipped），需要完整验证时先运行 `python tools/make_synth_gf.py` 并注册场景

**后续期次**（未实施，待一期验证后推进）：二期六大生态系统分类（决策树→LightGBM + 公开产品伪样本）、三期格局/边界/城镇/水域、四期沙化/盐渍化/侵蚀风险 + 耕地碎片化。

### 4.7 高景一号 SuperView-1 接入（同一导入通道扩展）

用户需求"再增加个高景基接入"，经确认指高景一号 SuperView-1，并核实产品命名、波段配置与分发渠道（ENVI 国产卫星工具 / Geopera 文档 / 新华网，2026-11-30 查证）。

- `gf.py`：SV_NAME_RE 解析 `SV1-02_20170401_L1B...` / `SVN1-01` / `SV-2` 等变体；波段映射复用（B1蓝/B2绿/B3红/B4近红+PAN，与高分一致）；`is_gf()` 同时识别两种产品；`info()` 增 superview 说明
- `indexer.py` / `app.py`：上传 ZIP 从解压内容探测来源（文件名不含产品名时也能识别）；`gf_series=superview/gf` 标记；产品名日期回填 scene.date
- `preprocess.py`：定标文案按 series 区分高景 L1B / 高分 L1A；高景 L1B 走 `ρ=DN/10000×gain+offset`
- 验证：合成 SV1 L1B 产品解析 → 定标 → NDVI（草地 0.82 / 水体 −0.67）、SAVI 正常；上传 API 端到端识别 source=gf / series=superview / level=L1B。新增 5 项测试，全套 10 passed / 2 skipped

### 4.8 二期：六大生态系统分类与宏观生态监测（4 专家详细设计后实施）

用户"二期启动，所有专家介入"，组织 4 位专家并行详细设计 + 首席专家裁决，采用 numpy 决策树（不上 sklearn）、7 编码（0 无效 + 6 类）、景观专家配色、面积分母仅含有效像元、长势用区域相对距平 + Mann-Kendall。

**后端 `backend/eco/`（新建 5 文件）**：

| 文件 | 职责 |
|---|---|
| `rules.py` | 类别/配色/决策树规则表；`RULE_PARAMS` 阈值校验；传感器 `alt` 降级判据；阈值写入 meta 供跨期一致性校验 |
| `classify.py` | 逐像元判定；置信度按"歧义度"（同时命中 N 类→1/N，低置信归未分类）；四波段传感器用 `NDWI`/`BSI4B` 自动替代 `MNDWI`/`BSI` |
| `stats.py` | 面积占比（分母仅有效类）、格局基线（NP/LPI/SHDI，4 邻域）、植被长势动态（NDVI 均值 + 区域基线距平 + Mann-Kendall，NaN 安全） |
| `io.py` | 复用 `save_result` 写 GeoTIFF/色标预览/符号化文件，补写 `eco_meta.json` / `eco_area.csv` |

**六类编码与配色**：0 无效 `#E0E0E0`、1 森林 `#1B5E20`、2 灌丛 `#66BB6A`、3 草地 `#AED581`、4 湿地水体 `#00838F`、5 农田 `#FBC02D`、6 城镇 `#C62828`。

**传感器自适应决策树**（按优先级短路）：水体 `MNDWI>0.1 & NDVI<0.35`（四波段→`NDWI>0.15`）；城镇 `NDVI<0.30 & BSI>0.05`（四波段→`NDVI<0.28 & BSI4B>0.20`，`BSI4B=(RED−BLUE)/(RED+BLUE)` 读反射率）；农田 `NDVI>0.50 & FVC>0.60`；森林 `NDVI>0.65 & FVC>0.75 & EVI>0.50`；灌丛/草地按 NDVI/FVC 区间。**单景下森林/农田/灌丛重叠，靠歧义置信度标记复核**。

**5 个 API**：`GET /api/eco/rules`、`POST /api/eco/classify`（单景分类+面积表）、`POST /api/eco/growth`（长势时序）、`GET /api/eco/report/{scene}`、`GET /api/eco/file/{scene}/{csv}`。

**前端**：新增「生态监测」页签（`tab-eco` + `frontend/eco.js`）：场景多选、可编辑阈值面板（22 项）、单景分类（专题图 + 六类面积表 + 色标）、长势动态（SVG 折线，红=负距平/绿=正距平 + Mann-Kendall 表）。复用矿山页 AOI 口径。

**验证**：合成 GF-2 PMS / 高景 SV1 L1B 场景端到端分类（草地 48.24% / 水体 12.70% / 农田 39.06%，有效像元 100%，pct_sum=100）；5 个 API 全部 200；Playwright 三交互（分类/长势/规则面板）通过，无 JS 错误；`tests/test_eco.py` 10 用例 + GF 回归，全套 **20 passed / 1 skipped**。

**边界声明**：阈值为经验值待实地标定；无气象数据，距平反映气候波动非退化归因；格局/边界/城镇水域变化（三期）、沙化盐渍化侵蚀+耕地碎片化（四期）、机器学习分类（LightGBM+公开产品伪样本）为后续期次，本轮未实施。

### 4.9 三期：格局演变 / 生态边界 / 城镇扩张 / 水域演变（6 专家并行研讨后实施）

用户"三期、四期同时展开，所有专家介入"，组织 6 位专家（景观格局 / 城市遥感 / 水文湿地 / 土壤水保 / 农业遥感 / Web 架构）并行详细设计 + 首席专家裁决。核心裁决：新建统一底座 `codes.py`（读 ECO.tif，网格从 TIF profile 读而非 meta，lru_cache 按 mtime 失效）；跨期校验分 BLOCK（规则版本/阈值/像元面积/transform/shape 不一致→HTTP 409）/ WARN（跨传感器、有效交集<50%、季相>30 天）两级；不新建顶层 tab，在生态页内加二级子面板。

**后端新增 5 模块**：

| 文件 | 职责 |
|---|---|
| `codes.py` | 跨期底座：`load_codes_stack` 读多景编码栅格并校验；`check_consistency` BLOCK/WARN 分级；`EcoAlignmentError` |
| `transition.py` | 格局指标 PD/ED/SPLIT/AI/SIDI（扩展二期 NP/LPI/SHDI，4/8 邻域）；6×6 转移矩阵（行列和一致性校验+TOP 方向+净变化）；`cKDTree` 逐类边界位移中位数/P90 |
| `urban.py` | 城镇扩张 UEII 年扩张强度/重心迁移；形态紧凑度 C/形状指数/分形维数/凸包比；城镇绿化覆盖 UGC |
| `water.py` | 水域面积变化率/Mann-Kendall 趋势；水系格局（连通性/LPI/岸线/LSI/分割度）；频次法永久(≥0.75)/季节(0.25~0.75)/偶发水体 |
| `io_analysis.py` | 分析结果 CSV+meta 落盘 `<scene>/ECO/analysis/<metric>/`，文件名双白名单 |

**4 个 API**：`GET /api/eco/stack/quality`（跨期预检）、`POST /api/eco/transition`、`POST /api/eco/urban`、`POST /api/eco/water`。

**边界声明**：格局指标尺度敏感（PD/ED 随分辨率单调增），仅同分辨率同网格可比；4 邻域默认，8 邻域 NP/AI 不可混用；MNDWI/NDWI 跨传感器数值不可直接比；水位季节涨落易误判为面积变化。

### 4.10 四期：土壤退化代理 / 耕地变化与碎片化（同期实施）

**后端新增 2 模块**：
- `degradation.py`：沙化（BSI/NDVI/FVC 组合，四波段降级 BSI4B）、盐渍化（NDSI+SI，无 SWIR 仅"可疑级"、植被掩盖标未判）、侵蚀风险（ERS=(1−FVC)×0.6+BSI4B×0.4，可选 dem_path 加坡度；**非 RUSLE 侵蚀模数，缺 R/K/LS/P**）。三指标全部 `proxy:true`，每指标带 `statement/applicable_sensors/limitation`；分级面积占比分母含未判级，合计 100%。
- `farmland.py`：耕地稳定/转入/转出/净变化 + 年动态度 + 退耕还林/建设占用方向（6×6 转移矩阵子集）；碎片化 NP/MPA/PD/ED/DIV/AI/LSI + FI 综合指数（首期基线=1，各分项裁剪[0,2]防极值，权重 PD.25/ED.20/DIV.20/AI_INV.20/LSI.15）；**季相 QC**：doy 差>30 天 strict 模式拒绝出数。

**5 个 API**：`GET /api/eco/degradation/rules`、`POST /api/eco/degradation`、`POST /api/eco/farmland`、`POST /api/eco/fragmentation`、`GET /api/eco/analysis/{scene}/{metric}/{fname}`（双白名单防穿越）。

**前端**：生态监测页加二级子面板（一期本底 / 三期格局·城镇·水域 / 四期退化·耕地），各含独立控制区与结果区；跨期预检、SHDI/水域面积/FI 折线图、6×6 转移矩阵热力图（SVG）、退化分级表（色标+面积+占比+边界声明）。复用已验证的 `requestWithProgress` + `mini-table` + `callout` 模式。

**验证**：`tests/test_eco34.py` 13 用例（格局/转移/边界/城镇/绿化/水域/退化分级/碎片化/季相拒绝/一致性 BLOCK/WARN），全套 **33 passed / 1 skipped**；9 个新 API 全部 200；Playwright 实测子面板切换 + 三/四期 7 个按钮全部通过，无 JS 错误；核心路由与矿山/一期生态回归正常。

**边界声明**：三期/四期指标均为经验/表观/风险代理，非实测非反演；季相/传感器/分辨率不一致会产生伪变化；机器学习分类（LightGBM+公开产品伪样本）、三/四期成果的实地标定为后续工作。

### 4.11 五期：LightGBM 机器学习分类（4 专家并行研讨 + 首席裁决后实施）

**组织方式**：按用户"所有专家介入评估配合完成"要求，召集机器学习算法、样本/伪标签、精度评价、Web 工程架构 4 位专家并行只读评估，首席专家统一裁决后编码，专家意见与裁决逐条落表。

**首席裁决要点（含对专家意见的取舍）**：

| 决策点 | 裁决 | 来源 |
|---|---|---|
| 模型 | LightGBM 4.7，`multiclass` 7 类（0 未分类），**不引 sklearn** | 算法专家 + 工程专家 |
| 缺失特征 | 缺 SWIR/LST 维度填 `NaN` 由 LightGBM 原生处理，不用哨兵值 | 算法专家 |
| 特征集 | 公共 11 维（NDVI/FVC/EVI/SAVI/NDWI/BSI4B + 蓝绿红近红 + NDVI 局部方差纹理）+ 扩展 3 维（MNDWI/BSI/LST），共 14 维固定顺序 | 算法 + 特征工程 |
| 抽样 | 每类上限 2 万 + 总数上限 10 万 + 空间去重（block_size=3） | 算法 + 样本 |
| 验证集 | 优先空间分块 holdout；小样本/少类别（<500 或<3 类）或空间块类别不全时退化分层随机，保证各类都有代表 | 精度专家（采纳+加固） |
| 输出目录 | 独立 `results/<sid>/ECO_ML/`，meta 带 `method=lgbm`，**不污染 ECO.tif**，避免跨期 `check_consistency` 的 thresholds 快照 BLOCK | 算法 + 工程 |
| 训练调度 | 复用 `tasks.create_task` 异步，前端轮询 `/api/tasks/{id}` | 工程专家 |
| 依赖 | 只加 `lightgbm>=4.0,<5` + `joblib>=1.3`，模块级 try 导入优雅降级 | 工程专家 |

**伪标签三通道**（样本专家）：

1. **tree 引导（默认、零标注可用）**：复用知识决策树高置信（conf≥0.7）像元作伪标签，形态学侵蚀去边界 + 分层抽样——无标注即可训练（务实兜底）。
2. **local 本地标签**：用户上传 label GeoTIFF，校验同网格（shape/transform/CRS）+ nearest 保类别码，失配拒收。
3. **worldcover 在线 COG（已查证，可选增强）**：样本专家实测纠正了此前 404 的 URL——正确地址为 `https://esa-worldcover.s3.eu-central-1.amazonaws.com/v200/2021/map/ESA_WorldCover_10m_2021_v200_{TILE}_Map.tif`（`eu-central-1` + tile 为 3° 格网左下角）。类别映射 10→森林/20→灌丛/30→草地/40→农田/50→城镇/80·90→湿地水体/95→森林，60 裸地·70 冰雪剔除。本轮代码预留 `worldcover_tile()`/`wc_cog_url()`，在线开窗采样列为后续增强，默认走零标注 tree 通道。

**精度评价**（精度专家，纯 numpy）：混淆矩阵 + OA/Kappa/PA/UA/F1/AWA/mF1；空间分块 CV 防随机划分虚高（空间自相关致高估 5–15 个百分点）；McNemar 检验（`(|b−c|−1)²/(b+c)`，χ²>3.84 判显著）用于决策树 vs ML 对比；面积无偏估计（Olofsson/Goodchild）。

**后端新增 4 模块**：
- `accuracy.py`：上述精度指标纯 numpy 实现，`_rnd` 过滤 NaN 保 JSON 安全。
- `features_ml.py`：14 维特征固定顺序 `FEATURE_ORDER`，缺失填 NaN，`_local_variance` 轻量纹理（不上 GLCM），`stack_matrix` 按像元索引抽矩阵。
- `samples.py`：三通道样本 + `_remap_labels`（WorldCover 映射）+ `_erode_boundaries` + `stratified_sample`（分层+空间去重）。
- `ml.py`：优雅降级导入、`train`（异步 update 回调）/ `predict`（512 行分块推理，写 codes.tif+conf.tif）/ `compare`（与决策树一致性 OA/Kappa+面积差）/ 模型版本管理 `data/models/eco_ml/` + `active.json` 指针。

**6 个 API**：`GET /api/eco/ml/status`（缺依赖 HTTP 200 返回 available=false）、`POST /api/eco/ml/train`（异步 task_id）、`GET /api/eco/ml/models`、`POST /api/eco/ml/activate`、`POST /api/eco/ml/predict`、`POST /api/eco/ml/compare`。

**前端**：生态页新增第四个二级子面板 `data-eco-sub="ml"`（模型状态/训练/管理/ML分类对比四区），`eco.js` 追加 `waitMlTask` 异步轮询、`mlAccTable` 混淆矩阵渲染、`loadMlStatus`/`loadMlModels` 及 6 个按钮事件，复用既有 `apiFetch`/`operationError`/`ecoClassTableHtml`。

**验证**：`tests/test_eco_ml.py` 13 用例（混淆矩阵/完美与已知精度/McNemar 显著与一致/面积校正和/空间分块不相交/WorldCover 映射/边界侵蚀/tile 计算/分层上限/状态/API 路由与降级）；全量 **46 passed / 1 skipped**（原 33+1，新增 13）。合成 GF 场景端到端闭环：训练→推理→对比全通，异步任务轮询正常。Playwright 浏览器实测 ML 面板状态/模型列表/训练（异步完成）/推理/对比全链路通过，无 JS 错误。

**边界声明**：当前默认决策树高置信引导样本属自监督伪标签，验证集精度非独立实地验证；跨传感器/跨期须用同模型同特征（缺失模式一致）；WorldCover 在线采样、多模型批量预测、训练进度细粒度回调为后续增强。系统保留决策树与 ML 并存，ML 结果写独立目录不覆盖一期本底。

### 4.12 哨兵 L1C 下载全部失败修复（3 专家并行诊断 + 首席裁决后实施）

**现象**：用户选择 L1 级别检索到 `S2*_MSIL1C_*` 产品后，整包下载全部在 94% 处失败，报 `RuntimeError: 场景 xxx.SAFE 缺少红/近红外波段文件，无法处理：已找到 []`，即下载成功但注册阶段 `scan_bands` 返回空。

**根因（专家研讨 + ESA 权威核实）**：
- ESA SentiWiki 确认 **L1C 波段文件无分辨率后缀**（`T49QCC_20210502T032249_B04.jp2`，平铺在 `IMG_DATA/`，无 R10m 子目录、无 SCL）；带 `_10m/_20m` 后缀且在 R 子目录的是 **L2A**。第一位产品结构专家曾误将 L2A 结构套用到 L1C，经 WebFetch 官方页与实测双重核实纠正。
- `indexer.py` 的 `PATTERNS` 只匹配 `_B04_10m.jp2` 等带后缀形式；`GENERIC_RE` 用 `\b(B0?4)\b` 词边界，而下划线属 `\w`，`T032249_B04.jp2` 中 B04 前 `\b` 不成立，通用兜底也失配 → 空波段。
- 连带 bug：`s2_boa_offset`（docstring 明确为 L2A BOA 偏移）从产品名解析 `N0509≥0400` 就减 1000，L1C（TOA）被错减后 `DN<1000` 像元判为无效，指数失真。

**裁决与实施**：
| 修复点 | 决策 | 依据 |
|---|---|---|
| `indexer.PATTERNS` | S2 后缀设为可选 `_B04(?:_10m)?\.jp2$`，B11/12 同理，tif 组同步 | 波段识别专家 |
| `GENERIC_RE` | `\b` 改 `(?<![A-Za-z0-9])…(?![A-Za-z0-9])`，修词边界 | 波段识别专家 |
| `scan_bands` | 按期望分辨率打分覆盖（10m 波段 R10m 优先、20m 波段 R20m 优先），避免选到 60m 重采样副本 | 波段识别专家 |
| `sentinel.BAND_SUFFIXES` | 新增 `band_suffixes_for(name)` 按 MSIL1C 选无后缀集（无 SCL），bands/tif/full 三模式统一 | 回归专家 |
| `s2_boa_offset` | L1C（产品名含 MSIL1C）返回 0，L2A 分支不变 | 回归专家 |

**验证**：`tests/test_l1c_regression.py` 27 用例（L1C 无后缀 jp2/tif、L2A 带后缀回归、Landsat、GF 优先级、B8A/B05 不误匹配、后缀选择、L1C/L2A offset、L1C 平铺目录端到端、L2A 多分辨率优先级）；全量 **71 passed / 3 skipped**（ML 期结束为 46 passed / 1 skipped，本阶段新增 27 用例，skipped 从 1 增至 3）。构造 L1C 平铺目录实测：从空波段恢复为 blue/green/red/nir/swir1/swir2 全识别。

**边界声明**：L1C 无 SCL，云掩膜自动跳过（pipeline 已有预警）；QI_DATA 云概率未接入；L1C 的 TOA 与 L2A 地表反射率不可直接混用于跨期差值；baseline≥04.00 的 L1C 亦有 RADIO_ADD_OFFSET，本项目未解析，L1C 按纯 TOA DN 处理。

### 4.13 旋转投影 + 边界裁剪广播错误修复（3 专家并行诊断 + 首席裁决后实施）

**现象**：用户批量处理 4 景（NDVI/FVC/SAVI/NDWI/BSI），启用「边界裁剪」后失败：
`RuntimeError: Could not broadcast input array from shape (667,1372) to shape (607,1372)`（行数差 60，列数相同）。

**根因（已在当前环境复现坐实）**：
- `utils.py` 的 `_repeat_align`（旋转网格兜底）用 `np.repeat(round 倍)+切片`：源 (607,1372)、目标 (667,1372) 时 `round(667/607)=1` 不放大，`out[:667,:]` 仍返回 (607,1372)。随后 `raw()` 中 `arr[self.mask]=np.nan`（mask 为 self.shape=(667,1372)）广播失败。
- 该兜底仅在 transform 旋转（b/d≠0）时触发；无旋转走 nearest/bilinear 正常。已实测复现：旋转网格 align 输出 (607,1372)，无旋转输出 (667,1372)。
- 连带发现 `_bilinear_align` 的行/列 1D 边界掩码直接 `&` 广播失败（`(iy<sh)&(ix>=0)` 形状 (667,) vs (1372,)），无旋转放大 20m→10m 时触发。
- 根本诱因：`_prepare` 用 red 波段定 `self.shape`；不同分辨率波段用同一 bbox 读出的窗口形状本就不同（诊断实测 10m=1012×495、20m=506×305，属正常），须靠对齐统一；旋转下 `from_bounds` 取整差异放大了行数差。

**裁决与实施**：
| 修复点 | 决策 | 依据 |
|---|---|---|
| `_repeat_align` | 改用 `rasterio.warp.reproject` 真正仿射重投影（掩膜 nearest、连续 bilinear），bool 转 uint8 处理；补齐 `fill` 语义 | 工程专家（方案 B）|
| `_bilinear_align` | 行/列边界掩码分别升维 `(th,1)`/`(1,tw)` 再广播 | 首席（复现发现）|
| `align_to_grid` | 所有返回前加形状守卫 `out.shape==dst_shape`，否则抛明确错误 | 两位专家 |
| 根本诱因 | `_aoi_window` 旋转取整差异用 reproject 按地理坐标消化，本轮不重构读波段流程（高风险、低收益）| 首席裁决（权衡）|

**验证**：`tests/test_grid_align_regression.py` 11 用例（旋转放大/缩小/bool/int、无旋转 bilinear/最近邻回归、同网格早退、边界广播、形状守卫）；全量 **82 passed / 3 skipped**（原 71+3，新增 11）。旋转投影 + 边界裁剪 `compute_array` 端到端不再报错。

**边界声明**：旋转网格下 `from_bounds` 的亚像元取整误差仍在（被 reproject 消化，形状与配准正确，但极少量边缘像元可能有 1 像元级偏差）；真正根治需重构 `_aoi_window` 走重投影，列为后续增强。

### 4.14 全系统功能/UI 审查 + GitHub 案例取长补短（4 专家并行 + 首席裁决后实施）

**组织**：后端功能审查、前端 UI 审查、GitHub 案例调研（可视化/工程实践两组）四组专家并行只读审查；首席对每条结论做源码/运行时实证核对后裁决。实证确认：`/api/fs/mkdir` 可在 `/etc` 下建目录（HTTP 200）、前端 `csv_url`/histCard 未转义、`_safe_final_url` 的 HEAD 与 GET 重定向不一致风险。

**P0 安全（全修）**：
| 项 | 修复 |
|---|---|
| `fs/mkdir` 父目录未校验 | 父目录改走 `_guard_fs_path`，`/etc`、`~/.ssh` 实测返回 403 |
| 前端 XSS | `eco.js` 5 处 `csv_url` 改 `safeUrl`；混淆矩阵 `escH`；`app.js` coverage 属性与 histCard 的 `e.id`/`kind`/`status` 全转义 |
| SSRF GET 绕过 | `http_utils.py` 新增 `_safe_get` 逐跳校验重定向（禁自动跟随），lutan 下载传 `validate_url`；`UnsafeRedirect` 不可重试 |

**P1 功能/体验**：
- `/api/preprocess` 多景显式拒绝（原静默只处理首个）；`/api/diff` 同景拒绝；`/api/timeseries` 单景拒绝（实测均 400）
- 时序/矿山页签切回保留已勾选场景与差值选择（原清空）
- `.table-wrap` 加 `overflow-x:auto`（窄屏表格可横向滚动）
- `waitMlTask` 加独立 10 分钟硬超时 + `r.ok` 校验（原后端挂起会永久轮询）
- 27 处 `r.json()` 统一为 `readJson(r)`（后端纯文本错误不再抛解析异常）

**GitHub 案例借鉴（查证仓库，落地低难度高价值项）**：
| 借鉴 | 来源（已实读） | 落地 |
|---|---|---|
| 卷帘/双屏对比 | `sentinel-hub/EOBrowser`、`opengeos/leafmap` | 结果卡新增「⇔ 对比」按钮，两次选取打开卷帘灯箱（拖拽分割线 + A/B 标签），纯前端复用现有预览 PNG；Playwright 实测拖动 clipPath 正确、无 JS 错误 |
| 色带图例/参数化渲染 | `developmentseed/titiler`、`gee-community/geemap` | 列为后续（需后端按色带重渲染 9 指数，风险高，本轮不动）|
| 任务持久化（SQLite）| `python-arq`、`fastapi/full-stack-fastapi-template` | 列为后续（当前内存队列重启丢失，改造需新增表与状态恢复）|
| 下载校验/退避 | `huggingface_hub` | 列为后续（当前断点续传可用，校验增强非紧急）|

**验证**：`tests/test_security_regression.py` 9 用例（mkdir 黑名单/穿越、SSRF 重定向、3 个 API 校验）；全量 **91 passed / 3 skipped**（原 82+3，新增 9）。Playwright 遍历 9 页签 + 4 生态子面板、卷帘对比交互，均 0 JS 错误。

**边界声明**：本轮修复的是专家实证确认的问题；后端审查提出的"任务队列重启丢失""下载无 checksum 校验""凭据明文"等属架构级改进，收益高但需较大改造，已列入后续增强清单，本轮未动以保证稳定。

### 4.15 架构加固期：任务持久化 / 下载校验 / 凭据治理（3 专家并行 + 首席裁决后实施）

**组织**：后端架构、数据下载、安全三组专家只读评估（分别覆盖 `tasks.py`/`scheduler.py`、downloader 全链路、`config.py`+设置页），首席裁决：三项属架构级但互相独立，按模块实施并分别回归，不另起队列中间件（单机部署下 Celery/Redis 属过度设计）。

| 项 | 实施 |
|---|---|
| 任务队列持久化 | 新增 `backend/task_store.py`（SQLite+WAL，状态镜像）；`tasks.py` 在进度/终态/取消/清理时同步 CRUD，启动 `recover_tasks()` 把 running/cancelling 标记 `interrupted` 且不自动重跑；新增 `register_task_factory`，`app.py` 为 download/process/insar/insar_download/eco_ml_train 注册 payload→作业工厂，使重启后仍可「重试」；前端任务卡展示「已中断（服务重启）」并提供重试按钮 |
| 下载校验 | 新增 `backend/downloader/checksum.py`（增量 hash + 按长度推断算法 + ZIP/栅格可打开性校验）；`http_utils.py` 三个下载函数在 `os.replace` 前统一 `_finalize_download`，失败删除 `.part`；Sentinel 整包取 CDSE OData `Checksum`，Landsat 主通道取 USGS M2M `checksum`（SHA-512 自动识别），无官方值时仍做完整性校验 |
| 凭据治理 | `config.py` 收敛全部凭据读取：环境变量（4 个 `RS_*`）优先、`Fernet` 加密落盘（密钥取 `RS_CRED_KEY` 或 0600 的 `data/.cred_key`）、旧明文首次读取自动迁移；`GET /api/settings` 只回布尔标志，不再下发掩码，前端字段只读提示「已由环境变量覆盖」，`POST` 返回被忽略字段清单；`requirements.txt` 加 `cryptography`，`.gitignore` 补 `.cred_key`/`.env` |

**关键技术决策**：① 不自动重跑未完成下载，避免服务重启引发批量任务风暴；② 闭包作业不可序列化，只持久化状态快照 + 按 kind 注册重建工厂，链式定时任务重启后仍需人工介入（该边界已于 4.17 修复）；③ 校验参数默认可选，无官方 checksum 时不做强制 hash 比对，避免 GF/CRESDA 等无校验值数据源大面积失败。

**验证**：新增 `tests/test_arch_hardening.py`（6 用例：恢复标记、工厂重试、加密/环境变量覆盖、明文迁移、hash 校验、损坏 ZIP 拒绝）；全量 **97 passed / 3 skipped**。TestClient 实测 `/api/settings` 不泄露明文/掩码、环境变量覆盖字段被忽略；Playwright 打开全部页面 0 JS 错误；`node --check` 前后端语法通过。

**待核实/边界（历史状态，4.18 已升级）**：架构加固期按校验值长度推断算法（多为 MD5）；该 64 位歧义与 BLAKE3 支持已在 4.18 重构为「信任官方 Algorithm + 可验证算法择优」。USGS 备用通道（Planetary Computer）与 GF/CRESDA 无官方校验值，仅做本地完整性校验并记入审计文件。

### 4.16 袁大滩 L1C 真实数据六指数测试（3 专家并行 + 首席裁决后修复）

**组织**：数据接入、L1C 指数链、测试验收三组专家只读评估。用户提供的 Windows 本地 ZIP 在 Linux 沙箱不可达，但专家一致确认可通过系统已配置 CDSE 账号按产品名取到**同一景**（产品 ID `a4079dd1-f4e8-432c-b018-1f3031240f85`），据此走等效替代路径。

**结果**：KML（单 Polygon、386 顶点、bbox 109.4214–109.5943°E / 38.2264–38.3779°N、面积 189.991 km²）裁剪后，NDVI/FVC/SAVI/EVI/NDWI/BSI 六指数均有效像素 100%，输出 10 m、EPSG:32649、1657×1539；裁剪面积 189.603–189.607 km²（与 KML 面积差 0.2%）。6 张预览均非空，NDVI 可见清晰矿区和地块纹理。

**实测发现并修复的真实缺陷**：
| 缺陷 | 根因 | 修复 |
|---|---|---|
| L1C 波段下载失败 | `_collect_band_files` 只遍历 IMG_DATA 下的 `R10m/R20m` 子目录，L1C 实际平铺 JP2 | 同时扫描平铺层与 `R\d+m` 目录；新增 L1C/L2A 回归 2 条 |
| NDWI/BSI valid_pct=0% | `_bilinear_align` 用 `np.full(fill=NaN)` 作累加初值，`NaN+0=NaN` 污染 SWIR1 20m→10m 上采样结果 | `out` 改零初始化，末尾按 wsum 归一化；原测试补有限比例断言 |
| CDSE checksum 解析 | OData `Checksum` 返回 `{Value,Algorithm}` 数组，旧代码只认字符串 | 识别 `{Value,Algorithm}` 结构，按官方 Algorithm 择优（4.18 进一步完善 BLAKE3 支持） |

**验证**：全量 **99 passed / 3 skipped**（架构加固后 97 passed / 3 skipped；当前基线见 4.17/4.18 已达 110 passed）；端到端 AOI→场景→任务→结果 JSON/预览读取无错误。详细统计见 `/workspace/rs-system-袁大滩真实数据测试报告.md`，预览图在 `/workspace/yuandatan_test/`。

### 4.17 定时任务链式处理重启恢复（3 专家并行 + 首席裁决后实施）

**组织**：并发一致性、测试回归、架构兼容三组专家只读评估。核心问题：`scheduler._run_optical` 的 `_chain()` 是进程内闭包轮询线程，服务重启后无法重建，导致「下载完成后自动计算指数」链路丢失。专家指出方案 A（payload 内 `chain_done` 标记）与方案 B（独立 chains 表）两条路线，首席裁决采用 **A+改良**：侵入小、不改保留期架构，且用 6 项加固覆盖 B 的全部正确性优势（不另起表）。

| 加固项 | 实施 |
|---|---|
| 写库可靠性 | `task_store.upsert` 由吞异常改为返回 `bool`；`_persist_locked` 传播落盘结果（节流跳过视为成功） |
| 领取原子性 | `consume_chain` 改为「判定 + 置位 + 强制落盘」闭环，仅落盘成功才返回链描述；写库失败回滚内存标记，避免「内存已消费但库里未消费」重启重复触发；返回深拷贝防 payload 污染 |
| prune 豁免 | `_prune_locked` 对「done 且 chain 未消费」的任务豁免清理，避免 `resume_chains` 边遍历边建任务时 `max_keep=200/24h` 把尚待补跑的链永久清除 |
| retry 语义 | `retry_task` 深拷贝 payload；链已领取（`chain_done=True`）的重试不重复触发，下载失败（链未领取）的重试保留链正常触发 |
| 链路重建 | `_run_optical` 把 chain 描述（indices/source/auto/fallback_scene_id）写进 download payload 一并落盘，删除 `_chain` 闭包线程；新增 `_on_task_finish` hook（仅 done 触发）、`_launch_chain`、`resume_chains`（两阶段领取，`start()` 中注册 hook 后补跑），`scene_id` 优先取下载结果、否则回退产品名 |

**验证**：新增 `tests/test_chain_regression.py`（6 用例：payload 落盘可序列化 / hook 仅 done 且幂等 / 8 线程并发领取仅 1 次 / 重启补跑+prune 压力 / scene_id 优先级 / retry 深拷贝与语义）；全量 **105 passed / 3 skipped**（原基线 99 passed 未破坏）。关键不变量：chain 领取始终经 `consume_chain`（并发、重启、finish hook 三条路径共用同一原子入口），故「恰好触发一次」成立。

**待核实/边界**：领取成功后到 process 任务 `create_task` 之间若进程崩溃，链已标记消费但下游未建（方案 A/B 共有的窄窗口）；可通过独立 chains 表事务彻底消除，但需引入新表与双写，当前单机部署下收益不足，暂不采用。

### 4.18 下载 checksum 算法覆盖完善（2 专家并行 + 首席裁决后实施）

**组织**：密码学校验、实现回归两组专家只读评估。首席裁决：采用「可选 blake3 依赖 + 可审计替代校验」组合；明确否决用 `hashlib.blake2b` 冒充 BLAKE3（校验值永不相等，会全量失败或放行损坏数据）。

| 项 | 实施 |
|---|---|
| BLAKE3 支持 | `checksum.py` 以 `try import blake3` 绑定能力标志；`hash_file` 对 blake3 走 `blake3.blake3()`（非 `hashlib.new`）；缺包时官方 BLAKE3 条目被安全跳过，退化为本地完整性校验，不阻断下载。标准库无 blake3，故列为可选依赖，不进 `requirements.txt` |
| 算法判定 | 新增 `normalize_algo`/`pick_official_checksum`：信任官方 `Algorithm` 字段、64 位歧义（SHA-256/BLAKE3）不再按长度猜；保留 `detect_algo` 长度推断以兼容 USGS M2M（128 位 SHA-512）与现有调用；CDSE 校验值数组按「当前环境可验证的算法」择优 |
| 可审计策略 | 每次校验写结构化日志 + append-only `data/checksum_audit.jsonl`（大小/算法/是否官方值/完整性类型/成功失败，上限 2000 条轮转），覆盖无官方校验值数据源（GF/CRESDA/Planetary Computer）；校验失败删 `.part`、抛异常并由任务错误字段持久化 |
| 文档/测试 | README 8.6/8.7 节更新；新增 `tests/test_checksum_b3.py`（5 用例：blake3 可用/缺包两路径、官方声明优先于长度、CDSE 数组择优、无官方值审计落盘） |

**验证**：全量 **110 passed / 3 skipped**（链式恢复后 105 passed 未破坏）。关键不变量：BLAKE3 缺包走降级路径不抛阻断异常、64 位值不被误判为 SHA-256、MD5/SHA 既有链路不受影响。

**待核实/边界**：可选依赖 `blake3` 需用户自行 `pip install blake3` 才启用官方 BLAKE3 校验；离线环境缺包时该数据源退化为完整性校验（已在审计报告 `official=0` 明确标记，可追溯）。

### 4.19 指数处理页上传后无法上滑（2 专家并行 + 浏览器实测后实施）

**用户报告**：指数处理页点击上传数据后，继续设置预处理等下方选项，再无法上滑回到页面顶部（截图显示内容堆在左上窄列、下方大片空白）。

**组织**：CSS 布局、前端交互两组专家只读评估 + 首席用 Playwright/CDP 浏览器实测验证。两组专家独立收敛到同一根因，推翻了初判（`.layout2` 被 flex 压缩）。

| 项 | 结论 |
|---|---|
| 根因（实测） | `#scene-list`（`.scene-list.multi`）因 `style.css:655 max-height:260px` + `336 max-height:24vh` 形成**嵌套滚动容器**。上传后 `loadScenes()→renderSceneList()` 重建出 8+ 条，实测 `clientH=260 / scrollH=424`；用户把列表滚到底看新场景后，指针停在列表上连续上滚，前两帧滚动被列表消费（list 164→0），外层 `.panel`（唯一可滚容器，`body overflow:hidden`）纹丝不动，表现为「上滑不了」。`.layout2` 实测高 1495–1755px 远大于视口，`flex-shrink` 未生效，非根因 |
| 修复 | `style.css:655` 改为 `.scene-list.multi { max-height: none; }`（附注释）。列表自然撑开、不再形成嵌套滚动，统一由 `.panel` 滚动。5 处场景列表容器（process/series/mining/eco/insar）均带 `multi` 类，改一处全生效；JS 不动 |
| 排除 | `scrollIntoView`（仅点任务卡触发）、`details` 展开、`position:fixed` 弹窗均与上传路径无关；`overscroll-behavior:contain` 反而阻断冒泡，归零 scrollTop 治标不治本 |

**验证**：Playwright 实测——修复前列表 `clientH=260/sh=424`、上滚 panel 800→232 仅微动；修复后五页 `max-height:none`、`clientH==scrollH`（无嵌套滚动），panel 上滑 800→0 顺畅达顶。静态回归 `tests/test_ui_scroll_regression.py`（3 用例）防回归。全量 **113 passed / 3 skipped**。

### 4.20 上传边界后仍无法上滑——焦点锚定 + number 滚轮吞事件（3 专家 + 首席实测）

**用户复现**：4.19 修复后问题仍在，精确步骤为「点击上传边界后页面卡住无法上拉置顶」。说明 4.19 只处理了场景列表，未覆盖真正的两条路径。

**组织**：前端交互诊断、CSS 布局审计两组只读评估 + 首席架构师裁决 + 首席 Playwright/CDP 浏览器实测（headless + headed/Xvfb + 大视口 + 真实点击）。

| 项 | 结论 |
|---|---|
| 实测澄清 | 4.19 的 `.scene-list.multi` 修复确实生效——上传后 `nested=[]`（无任何嵌套滚动容器），视口内 42 点滚轮全部可滚。故 4.19 判断只解决了场景列表一条支线，非本轮根因 |
| 真因 1（焦点锚定） | 所有 file input（`style.css:279`）用 `position:absolute + clip` 视觉隐藏。实测上传边界后 `activeElement=#clip-file`，其 `rect.y=1309` 脱离 `.panel` 滚动流、不随滚动变化。焦点滞留视口外的绝对定位元素造成滚动锚定异常——这解释了「上传数据」与「上传边界」两个不同入口触发同一现象 |
| 真因 2（number 吞滚轮） | 预处理区（第 2 节）number 框在 Chrome 物理滚轮悬停时原生步进改值并阻止祖先滚动；CDP 合成 wheel 不触发该行为，故 headless 测不到。注：未勾场景时这些框 `disabled`，disabled 框不吞滚轮，但勾选后即生效 |
| 排除项 | Leaflet 弹窗未打开、`openModal` 不锁 body、无 scrollIntoView 锚定、`.table-wrap` 内滚与上传无关（不动，保留结果页设计） |

**修复（首席裁决 B + 改造 A + C）**：
- **B**：`app.js` 文档级 change 捕获委托，对 `input[type=file]` 在 change 后 `setTimeout(0)` 异步 `blur()`——统一覆盖 6 个上传入口（aoi/tif/scene/clip/sclip/insar），只释放焦点、不清 value，不影响各 handler 自身逻辑。
- **改造 A**：`app.js` 在 `main`（所有 `.panel` 父节点，滚轮冒泡必经，避免全局 `passive:false` 开销）委托 wheel，命中 `input[type=number]` 时 `preventDefault()` + `panel.scrollTop += deltaY`，让滚轮让位给面板滚动；键盘 ↑↓ / 直接输入调值保留。
- **C**：`style.css` 将 `.scene-list` 基础规则改为 `max-height:none; overflow:visible`，`.scene-list.multi` 补 `overflow:visible`，删除媒体查询中 `.scene-list{max-height:180px}`——彻底消除列表内滚。`.table-wrap` 不改动。

**验证**：Playwright 实测——上传后 `activeElement=BUTTON`（焦点已离开隐藏 input）；事件探针确认 number 框 wheel `defaultPrevented=true` 且 panel 1166→966 滚动、普通 DIV 不误拦截；上传后视口 20/20 点可滚；无嵌套滚动容器。静态回归 `tests/test_ui_scroll_regression.py` 扩至 8 用例（新增基础规则无内滚、媒体查询无 max-height、file blur、wheel 委托断言）。全量 **118 passed / 3 skipped**。

### 4.21 陆探一号下载功能下线 → CRESDA 官网检索助手（用户裁决 + 4 组专家 + 接口实测）

**用户裁决**：剔除陆探一号「下载」功能，改为「数据检索」——上传区域 + 云量 + 重叠度 → 检索匹配数据。经 AskUserQuestion 两轮澄清，用户最终选择「CRESDA 网页跳转助手」数据源，且「增强与检索一起做」。

**决定性事实核查（联网，4 组专家）**：CRESDA 无公开检索 API——`data.cresda.cn/#/mapSearch` 为 Vue SPA + 403 WAF + `fingerprint2` 反爬，无 OData/WFS/REST 端点；实名注册按单位审核、网页人工下单；GitHub 唯一相关项目 `hhr346/downSpectrum`（2026）检索下单仍靠人工。**结论**：在线检索全量目录不可行；LT-1 为 L 波段 SAR，云量物理上不适用（不能恒为 0，会被误读为实测无云）。

**实施**：
- 后端：新增 `POST /api/lutan/assist`（AOI/时间/重叠度 → 官网检索引导 checklist + `credsda_url`，含 SAR 云量不适用专业表述）；删除 `/api/insar/download` 路由、`InsarDownloadIn`、`jobs.download_lutan_url`、`_rebuild_insar_download` 及注册；retry 对历史 `insar_download` 明确拒绝；`lutan.py` 仅保留导入通道、`info()` 改为「检索助手 + ZIP/目录导入」。
- 前端：检索页选 `lutan` 时云量/产品级别置灰 + 专业提示；点检索调助手弹窗显示引导步骤 + "打开 CRESDA 官网"按钮（`safeUrl` + `noopener,noreferrer`）；删除 InSAR 页订单下载入口与 `insarDownloadUrl`；InSAR 导入/上传/run 与目录监控保留（否则链路断、结果无处回填）。

**验证**：接口实测——助手正常返回 5 项引导、非法 bbox/日期倒挂 400、下载接口 405 下线、保留接口 200；Playwright——选 lutan 云量/级别 disabled + 提示可见、点检索弹窗 5 步 + 打开按钮可用、切回 sentinel 恢复。新增 `tests/test_lutan_assist.py`（6 用例）。

### 4.22 色带切换最小闭环（增强方案下轮项，已实施）

**背景**：色带双源——`registry.CLASS_COLORS`（5 色分级）与 `utils.RAMPS`（连续色带，无 eco），RSEI 的 eco 在 RAMPS 缺失静默回退 veg。

**实施**：`registry.py` 建 `RAMP_DEFS` 单一数据源（veg/temp/dry/eco/water/diverge，各含 continuous/discrete），`CLASS_COLORS` 由其派生、`ramp_payload()` 供下拉；`utils.py` 的 `RAMPS` 从 registry 派生并补齐 eco，新增 `recolor_preview()`（读已存 TIF + stats.json 的 vmin/vmax 重着色，生成独立 `_preview_{ramp}.png`，不覆盖原图/不重算指数）；`app.py` 新增 `GET /api/ramps` 与 `GET /api/recolor/{scene_id}/{index}?ramp=`；前端「处理结果」区加色带下拉，切换重渲染结果卡，卷帘 A/B 强制同色带。

**验证**：双源统一自检（6 色带键一致、9 指数 ramp 全覆盖、eco 补齐）；接口实测 veg/water 生成不同预览（MD5 不同）、未知色带回退 veg、原预览未被覆盖；Playwright——下拉 7 项、切换走重着色、图片加载成功、卷帘 A/B 同色带、无 JS 错误。新增 `tests/test_ramp_regression.py`（7 用例）。

### 4.23 WorldCover 在线伪标签离线 A/B（增强方案下轮项，先验证未接入）

**背景**：现有 tree 伪标签与决策树同源（规则自蒸馏，误差相关）。裁决为「先离线 A/B 验证增益，有显著增益再接入 API」。

**实施**：`samples.py` 新增 `samples_from_worldcover()`——`/vsicurl` 开窗 + `WarpedVRT` 重采样到源网格（nearest 保类别码）→ WC_MAP 重映射 → 边界腐蚀 → 分层抽样，带 `{tile}/{version}/{grid}` 缓存与降级语义；新增 `tools/ab_worldcover.py`（读已存指数 TIF 作特征，对比 tree/WC 伪标签一致性与各自留出拟合，有 `--reference` 时才作配对显著性判定）。

**A/B 实测（袁大滩真数据，WC COG 现网可达 HTTP 200）**：WC 取数 2s/10000 样本、缓存命中 0.05s；tree 标签 7999 样本但 88% 偏城镇类、留出 OA=1.0（规则自蒸馏虚高）；WC 标签 5294 样本 6 类均衡、留出 OA=0.82；两类标签一致率仅 13%（重叠像元少、信息互补）。

**结论**：WC 打破 tree 误差相关、标签更均衡，但**无独立标注真值时无法证伪增益**（WC 自评会虚高）——按裁决**不接入 API**，维持 tree 伪标签，待用户提供独立 label GeoTIFF 用 `--reference` 作 McNemar 判定后再决定。新增 `tests/test_worldcover_ab.py`（7 用例，含缓存命中/网络失败降级/映射/脚本可导入，均不依赖真实网络）。

### 4.24 SHP × 检索边界 空间匹配表单（用户本轮新增，已实施）

**背景**：用户要求「输入 SHP 数据 + 检索边界数据 + 覆盖度百分比，自动匹配出 SHP 与边界匹配的表单」。经 GIS 算法 / 后端架构 / 前端交互三专家独立评估后裁决实施。

**关键裁决（多专家共识）**：
- **覆盖度默认基准 = A（要素被边界覆盖）**：`area(要素∩边界)/area(要素)`。按要素出表时 A 才符合直觉；B（边界被要素覆盖）作为可切换的第二基准保留，字段名分离（`coverage` / `aoi_coverage`），不与 `coverage.py:36` 的「影像对边界 bbox」语义混用。
- **输入方式 = 前端 shpjs 转 GeoJSON 提交**：服务端不解析二进制 SHP，零新增依赖、不落盘、无解压放大/路径穿越风险，沿用既有「SHP 前端转换、接口只收几何」约定。
- **面积在等积投影下计算**：pyproj LAEA（以边界中心为原点）转米制后再求交/面积比，规避经纬度平面 cos(φ) 畸变；pyproj 缺失时降级经纬度平面并标注 warning。
- **CRS 主动防御**：全要素非 WGS84 经纬度直接 400 并提示重投影（中国 SHP 常带 CGCS2000/UTM 投影坐标，避免「0 匹配」却无提示）；混合数据集跳过异常要素并计数。
- **入口 = 检索下载页新增面板**：复用同页 AOI/地图，不新建 tab；file input 由全局捕获 blur 覆盖、number 滚轮由 `main` 委托——不新增 focus/wheel 监听，守住历史滚动坑。

**实施**：
- 新增 `backend/spatial_match.py`（纯函数）：覆盖度双基准、`_lonlat_ok` CRS 校验、make_valid 修复自相交、prep 预筛 + LAEA 等积投影、点（within 100/0）与线（长度比）判定、要素/顶点/返回三重上限、结果内存缓存（短 TTL，不落盘）、`to_csv`（BOM + SHP 属性列）/`to_geojson` 导出。
- `app.py`：新增 `POST /api/spatial-match`（复用 `_resolve_clip` 支持 aoi_id / 内联 geojson 两种边界）、`GET /api/spatial-match/export`（csv / geojson，带 Content-Disposition），补 `Response` 导入。
- 前端：检索下载页新面板（SHP 上传、边界三来源、双基准切换、阈值、匹配按钮）、结果汇总条 + 可排序表格 + 定位高亮 + CSV/GeoJSON 导出；`style.css` 新增面板样式。
- 新增 `tests/test_spatial_match.py`（10 用例）。

**端到端实测（浏览器）**：载入 3 要素 GeoJSON + 边界 → 匹配完成「2/3 命中」，表格显示 100%/100%/0% 与面积、另一基准、定位按钮；number 框滚轮使面板 300→100 且值不变（滚动委托生效）、无 JS 错误。

**本轮全量测试**：**148 passed / 3 skipped**（上轮 138，新增 10）。

### 4.25 矿山专题与生态监测 上传边界裁剪（用户本轮新增，已实施）

**需求**：矿山专题、生态监测两页都增加「上传边界裁剪」功能，口径与指数处理/时序分析的边界裁剪一致。

**三专家评估共识与裁决**：
- **后端无需改动**：`MiningSeriesIn`/`MiningBareIn`/`MiningChangeIn`/`EcoClassifyIn`/`EcoGrowthIn`/`EcoDegradationIn`/`EcoMlPredictIn` 七个请求模型均已有 `clip` 字段；缺口在前端未接入。裁剪经 `_resolve_clip` → `_mining_scope`/`mask_for_grid()` 逐像元生效（非外包矩形），统计只计边界内像元。
- **前端状态独立**：矿山用 `miningClipAoi`、生态用 `ecoClipAoi`，各自经 `uploadClipFile()` 上传拿 `aoi_id`，不与检索页 `clipAoi`/`seriesClipAoi` 互相释放；重传前释放旧 AOI，`pagehide` 统一释放。
- **phase3/4 不传 clip**：transition/urban/water/farmland/fragmentation 消费已落盘的 `ECO.tif` codes 栈，不读原始栅格；裁剪必须在上游「单景分类」逐景完成，跨期分析须用同一边界，故 `ecoSeriesPost()` 保持不注入 clip。
- **生态控件放共用范围区**：不落入 4 个 `eco-sub-ctrl` 子面板，保证所有生态分析可见。
- **守历史滚动坑**：不新增 focus/wheel 监听，`.boundary-box` 不设 `max-height`/`overflow`，避免嵌套滚动容器。

**实施**：
- `frontend/index.html`：矿山页、生态页各加一组边界控件（复选框 + 上传 + 提示 + 预览 + 移除 + 说明）；`style.css` 新增 `.boundary-box`。
- `frontend/app.js`：新增 `miningClipAoi` + `setMiningBoundaryState()`，改写 `miningBbox()` 返回 `{bbox, clip, error}`，三处矿山请求体（tailings-series/bare-grade/dump-change）挂 `clip`，`pagehide` 追加释放。
- `frontend/eco.js`：新增 `ecoClipAoi` + `setEcoBoundaryState()` + `ecoScope()`（保留 `ecoBbox()` 别名），四处生态请求体（classify/growth/degradation/ml-predict）挂 `clip`。
- 新增 `tests/test_mining_eco_boundary.py`（18 用例）。

**端到端实测（浏览器）**：
- 两页上传 GeoJSON 边界均「上传即启用」（自动勾选、预览/移除按钮激活、显示面积 389.197 km² / 5 顶点）。
- 两页 aoi_id 独立（矿山 `a306c18775a4` / 生态 `cb322446805a`），移除后清空、重传换新 id（旧 id 已释放）。
- 捕获真实请求体：`/api/mining/bare-grade`、`/api/eco/classify`、`/api/eco/growth`、`/api/eco/ml/predict` 均携带 `clip:{aoi_id}` 且 `bbox:null`；`ecoSeriesPost()` 运行时源码确认不含 clip。
- 上传边界后生态面板从底部 535px 滚轮上滑回 0，焦点在 BODY（无 file input 锚定），历史「上传后无法上滑」bug 无回归。

**本轮全量测试**：**166 passed / 3 skipped**（上轮 148，新增 18）。

### 4.26 上传失败静默 bug 修复 + 生态二期正名 + 全系统体检（用户本轮反馈，已实施）

**用户反馈**：「生态监测的边界上传异常」「怎么只有 1 3 4 5 期，二期呢」「把整体功能检查下，不想再出现不该有的 BUG」。

**多专家并行诊断**（前端 / 后端 / 产品 / QA 四路只读评估）与首席裁决：

- **P0｜边界上传失败被静默吞掉（确认为用户所说"上传异常"根因）**：`eco.js`/`app.js` 四处边界上传（检索 clip / 时序 sclip / 矿山 mt / 生态 ec）的 `catch` 写入"边界解析失败"后，紧随的 `setXxxState()` 无条件 `remove("err")` 并把文案重置成"未选择边界文件"，导致空文件、非法几何、>40MB、SHP 转换失败**全部表现为"上传没反应"**。浏览器实测复现：上传非法 GeoJSON 后界面显示"未选择边界文件"且无错误标记。
  - **修复**：四处 `catch` 内 `return`（跳过 setState，保留错误提示），并暂存 `oldAoi`、成功后再释放（失败时保留旧边界，避免状态悬空）。浏览器复测：非法输入显示"边界解析失败: 文件中没有有效多边形…"并带 `.err`；重传失败后旧 aoi_id 保持不变。
- **P0｜ZIP 场景上传后未加入选中集**：`app.js` `#scene-file` 上传成功只设 `selScene`，未加入 `selScenes`，随后「开始处理」提示"请先勾选场景"。修复：`selScenes.add(d.scene_id)`。
- **P1｜number 空值读成 0**：`readOptions()` 中 `Number("")=0` 使阈值静默归零。修复：空值/非有限值跳过该键，交给后端默认。
- **P1｜生态二期缺失实为命名错配**：二期（六大生态系统分类 + 面积统计）功能完整存在，却被误标为「一期·本底反演」。一期实为高分数据源 GF/SV1 接入与定标（在检索下载页），不在生态页。修复：`legacy` 子标签正名为「二期·生态分类（本底）」，同步 HTML 注释、README 三处表述；生态页期次现为 二期/三期/四期/五期 连贯。
- **专家静态误判已排除（未改）**：`/api/eco/urban` "with_green 广播失败致 400"——实测有 try/except 兜底，返回 200 且降级为 warning（实测失败因测试数据场景不在库，非 shape 问题）；`_resolve_clip` 过期/畸形输入均正确 400，无 500；phase3/4 不携带 clip 符合设计。
- **列入后续增强（本轮未改，避免扩大改动面）**：`/api/aoi` 缺 CRS 校验（投影坐标被接受，与 spatial_match 口径不一致）、认证头 Bearer 不匹配（`RS_AUTH=1` 才触发）、LST 差值极性语义、跨期 water/fragmentation 景数校验、InSAR 并发临时文件、ML 预测 busy 锁、README 过时引用。

**新增测试**：`tests/test_upload_error_regression.py`（7 用例，固化四处上传 catch return、成功后释放旧 AOI、ZIP 加选中集、number 空值、二期命名）；更新 `test_mining_eco_boundary.py` 旧断言以匹配"成功后释放"逻辑。

**本轮全量测试**：**173 passed / 3 skipped**（上轮 166，新增 7）。

### 4.27 UI 重构：模块分类 + 数据看板 + 陆探检索独立（用户本轮新增，已实施）

用户要求：① 陆探一号检索助手另起模块，不与检索下载混放；② UI 重新设计，各功能模块重新分类调整，加大数据看板。

**多专家并行评估**（UI/UX、前端架构、后端数据、信息架构四路只读）后首席裁决：

- **导航 IA（5 组 11 项）**：概览〔数据看板〕｜数据获取〔检索下载、陆探检索〕｜分析处理〔指数处理、时序分析、InSAR 形变〕｜专题应用〔矿山专题、生态监测〕｜系统管理〔自动任务、历史记录、设置〕。rail 平铺 + `.rail-sep` 分组标题，不折叠（避免焦点/状态副作用）；≤860px 分隔退化为细线、沿用纯图标降级。数据看板设为默认首屏。
- **陆探检索独立**：新增 `data-tab="lutan"` + `#tab-lutan`，独立 Leaflet 地图 `#lt-map`、独立 AOI（框选/坐标/上传矢量取 bbox）、独立时间/重叠度输入；复用 `/api/lutan/assist` 与 `#lutan-modal`、`runLutanAssist(statusEl)` 参数化状态条。检索页移除 lutan radio 与 SAR 专属提示，产品级别/云量恢复常驻（光学源专用）；InSAR 页与 README 文案同步指向「陆探检索」。自动任务的 lutan 目录监控保留。
- **数据看板（本地资产驾驶舱）**：KPI 区（场景总数、历史任务、运行中、今日新增、成功率、磁盘可用）+ 任务构成/存储占用环形图（conic-gradient）+ 近 7 日趋势（SVG polyline + 渐变面积）+ 进行中任务 + 最近活动 + 快捷入口。数据源全部为现成接口：`/api/history`(stats)、`/api/tasks`、`/api/scenes`、`/api/storage`、`/api/schedules`，**后端零改动**。全程 `var()` 配色自动适配明暗主题；仅用 grid，**不新增任何 max-height/overflow 内滚容器**（守住历史上传后无法上滑的坑）。
- 磁盘 KPI 兼容修复：`/api/storage` 的 `free/total` 在顶层，看板改为 `storage.disk || storage` 兼容读取。

新增 `tests/test_dashboard_lutan_ui.py`（12 用例）。浏览器端到端实测：看板默认首屏 6 项 KPI + 环形/sparkline/最近活动渲染正常，磁盘 253 GB；5 组分隔与 11 tab 顺序正确；明暗主题配色自适应；陆探页生成引导弹窗 5 步清单正常、AOI 上传取 bbox 正确；快捷入口跳转正常；陆探/检索页上传后均可上滑回顶、焦点在 BODY（滚动坑无回归）；无新增 JS 错误。

**本轮全量测试**：**185 passed / 3 skipped**（上轮 173，新增 12；后端零改动）。

### 4.28 全功能 GitHub 取长补短 + 命名规范 + 历史需求核对 + 进阶优化（用户本轮新增，已实施）

用户要求：① 对所有功能在 GitHub 搜索可应用项目取长补短；② 检查所有功能命名规范；③ 核对历史对话与需求实现情况；④ 对整项目做进阶优化。

**三路专家并行只读评估 + 首席裁决**：

- **代码库体检专家**：盘点 81 个 API 端点（全集中 `app.py`）、前端 5 组 11 tab + 生态 4 子面板、`app.js` 4597 行；列出 18 项命名规范问题（集中在跨模块缩写/别名/语义碰撞，基础风格健康：Python snake_case、JS camelCase、CSS kebab-case 全部合规）；完成 74 条历史诉求逐条核对——明确需求均已闭环，未接入项（WorldCover、`_aoi_window`）均有历史裁决依据。
- **GitHub 开源调研专家**：7 方向 30+ 项目。低成本高收益：`rioxarray` 统一栅格 IO、shapely 2.x 向量化 + STRtree 空间匹配、sklearn Pipeline + joblib、titiler/rio-tiler 瓦片、Py6S 参数对象化；中长期：STAC 检索层、MintPy/dolphin InSAR 流水线化、eo-learn DAG 化。避坑：sentinelsat 已归档、stackstac 停滞、titiler 元包废弃需装分包。
- **首席裁决**：GitHub 建议多为核心重构（按历史"重构风险高于收益则暂缓"先例列入中长期，不在本轮冒险）；本轮聚焦 3 路交叉确认的 6 项确定性缺口，全部纳入。

**6 项实施**（实证复现后修复）：

1. **LST/TVDI/BSI 差值极性反转**：`app.py` 新增 `_LOWER_IS_BETTER` 极性表 + `_change_stats()` 纯函数；`vals>th` 不再一律算"变好"——对升温=退化、干旱加剧=退化、裸土升高=退化的指数翻转统计口径与 note 文案。差值 TIF 数值与发散色带不变；前端 `diffConclusionHtml` 基于后端 improved/degraded 数值判定，自动正确。实证：矿区 LST 升高 2℃ 原被误判"100% 改善"，修复后正确归为变差。
2. **AOI CRS 校验**：`indices/geom.py:parse_aoi` 增加 WGS84 经纬度范围校验（±0.5° 容差，与 `spatial_match._lonlat_ok` 同口径），`app.py` 既有 ValueError→400 直接生效、前端零改。实证：米制投影坐标原算出 910 亿 km² 荒谬面积，修复后 400 拒绝并提示重投影。
3. **`credsda_url` → `cresda_url`**：`app.py` 返回键 + `app.js` 读取 + `test_lutan_assist.py` 契约同步。
4. **InSAR 已下线文案清理**：`README.md`、`app.js` 删除"粘贴 CRESDA 订单下载链接自动下载"误导文案。
5. **`syncSarFields` → `syncSourceFields`**：`app.js` 3 处同步更名。
6. **README 章节编号**：8.4→8.6→8.5→8.7 乱序修正为严格递增。

新增 `tests/test_advanced_optimization.py`（13 用例：极性 5 + CRS 4 + 契约 1 + 前端静态 2 + 文档 1）。浏览器端到端实测 11 tab 全部可见、看板默认首屏 6 KPI、陆探独立地图存在、主题切换正常、全流程无 4xx/5xx。JS/Python 语法检查通过。

**本轮全量测试**：**198 passed / 3 skipped**（上轮 185，新增 13）。

**列入中长期（本轮未实施，避免核心重构风险）**：rioxarray/xarray 统一栅格 IO、STAC 统一检索层、titiler 瓦片服务、MintPy 式 InSAR 配置驱动流水线、`/api/stats/overview` 聚合接口、认证头 Bearer 对齐（非默认场景）、`_aoi_window` 根治（仍暂缓）。空间匹配性能：shapely 已 2.1.2 且用 `prep()` 预筛，STRtree 向量化收益有限，不动。

### 4.29 参数说明预览：点击「?」查看配置说明（用户本轮新增，已实施）

用户要求：在各项功能参数配置时，增加各项参数的说明预览（点击）。

**两专家并行评估（前端参数盘点 + 前端架构方案）+ 首席裁决**：

- **盘点结论**：全系统约 77 个可调参数，绝大多数（19 项动态指数参数、22 项生态阈值、预处理多数项、InSAR/自动任务数值项）此前无任何说明机制；仅有约 10 处原生 `title` 与静态 `.hint`。关键发现：后端元数据已是说明的天然数据源——`registry.py` 的 `label/formula/desc/hint/min/max/options` 与 `eco/rules.py` 的 `note`/比较符均完整，只是前端未暴露。
- **方案裁决**：① 交互用**专用 `?` 按钮**而非点击标签（参数多被 `<label>` 包裹，点标签会切换勾选并触碰历史焦点坑）；② 用**独立 modal 复用现有 `openModal/closeModal`**而非 popover（`.panel` 是唯一滚动容器，绝对定位浮层会被裁剪/随滚漂移）；③ 文案集中到新文件 `param-docs.js`，在 `app.js` 前加载，纯数据无逻辑；④ 静态参数用 JS 自动扫描映射表注入按钮（不改 50 处 HTML），动态参数在渲染函数内生成；⑤ `document` 级事件委托覆盖动态重渲染。

**实施**：

- 新增 `frontend/param-docs.js`：`PARAM_DOCS`（77 条，字段 `name/meaning/range/default/effect/tip`）+ `STATIC_DOC_TARGETS`（23 个控件 id 映射）。key 规则：`static.<id>` / `global.<data-key>` / `idx.<指数>.<key>` / `eco.<rule-key>`。文案取自 registry、rules.py 与 README，22 项生态规则说明带比较符与默认值区分重名标签。
- `app.js`：新增 `docBtn()` / `openDoc()` / `injectStaticDocButtons()` + 单次事件委托（含点遮罩关闭）；`paramCtrl()` 三分支生成问号按钮；末尾注入静态按钮并绑定 `#doc-close`/`#doc-ok`。
- `eco.js`：22 项规则渲染生成问号（复用全局 `docBtn`）。
- `index.html`：末尾新增 `#doc-modal`（复用 `.modal`，关闭按钮保证焦点不落输入框）；脚本顺序 `param-docs.js → app.js → eco.js`。
- `style.css`：`.doc-btn`（24×24 触屏友好、`var()` 配色、focus-visible）、`.doc-card` 显式 `max-height:none;overflow:visible` 杜绝内滚。

新增 `tests/test_param_doc_regression.py`（12 用例：加载顺序、弹层结构、字段完整、registry/eco key 全覆盖、静态 id 存在、问号按钮与事件委托、escH 转义、无内滚、无焦点锚定）。浏览器端到端实测：静态 29 问号注入、点击弹层 5 字段齐全、ESC/遮罩/知道了三种关闭、点击指数参数问号**不误勾选 checkbox**、生态 22 问号齐全且标题带比较符、主题配色生效；滚动坑实测滚到底(1498)后 wheel 上滑回顶(0)，点问号关闭后仍可上滑，无回归。

**本轮全量测试**：**210 passed / 3 skipped**（上轮 198，新增 12）。

### 4.30 用户截图反馈的 5 项 UI 异常集中修复（用户本轮新增，已实施）

**用户诉求**（附图 4 张）：① 检索下载地图显示异常；② SHP × 边界空间匹配区块移除显示（代码注掉不删）；③ 指数处理预处理区 UI 异常；④ 点击上传边界后界面异常；⑤ ML 状态提示 lightgbm 未安装。

**前端专家交叉评估 + 首席裁决**：一名前端专家只读交叉验证根因，纠正了"预处理错位=doc-btn CSS"的初判（doc-btn 仅命中注入问号的 label，AOD550 实为 `<sub>` 独占 flex item 所致），并发现 doc-btn 被 flex-wrap 挤到输入框下方第三行的二次副作用。

**根因与修复**：

| # | 现象 | 根因 | 修复 |
|---|---|---|---|
| 1 | 地图空白/仅左上角一块瓦片 | 地图在 dashboard 首屏（download 面板隐藏）时初始化，Leaflet 量到 0×0 容器 | tab 切到 download 时 `setTimeout(()=>map.invalidateSize(),60)`（与陆探同口径） |
| 2 | AOD550 标签竖排三行 | `AOD<sub>550</sub>` 的 `<sub>` 在 flex-column label 内独占一行 | 改为纯文本 `AOD550`（全站唯一 `<sub>`） |
| 2b | 参数问号被挤到输入框下方（label 59→87px） | `label:has(> .doc-btn)` 的 flex-wrap 把 append 的 `?` 换到第三行 | 改 grid：`1fr auto` 两列，文案+`?` 同行、控件跨整行；`.chk` 保留 flex（专家方案） |
| 3 | 空间匹配区块需隐藏 | 用户不需要该功能 | `index.html` 用 HTML 注释整块包裹（287-340 行），JS 已有 null 守卫自动跳过 |
| 4 | 点击上传边界后页面跳到底部 | 隐藏 file input 被聚焦时浏览器 scroll-into-view；原 blur 不恢复位置 | click 捕获阶段记 panel.scrollTop，focus 兜底 + change blur 后异步恢复 |
| 5 | ML 提示 lightgbm 未安装 | 部署环境未装依赖；提示未说安装后需重启 | 沙箱实测已装 4.7.0、API 返回 available=true；优化 reason 文案说明"安装后需重启服务 + requirements 已含 + 仅五期受影响" |

新增 `tests/test_ui_fivefixes_regression.py`（8 用例）。浏览器端到端实测：地图瓦片 1→15、AOD550 高 101→59px、问号回到首行、空间匹配隐藏、滚动位置保持 827 不变、ML "4.7.0 就绪"、全局零 JS 错误。**全量测试 210 → 218 passed / 3 skipped**。

**说明**：修复 4 的"页面跳到底部"在 playwright 从顶部直接 `.click()` 时会因测试工具自身的 scrollIntoView 产生假象；真实用户先滚动到按钮可见再点击时，滚动位置全程保持不变（827→827），符合预期。

## 五、交付

- 更新文件：`rsei.py` / `lst.py` / `ndvi_fvc.py` / `water_soil.py` / `tvdi.py` / `registry.py` / `utils.py` / `pipeline.py` / `normalize.py` / `preprocess.py` / `sixs.py` / `app.py` / 测试 2 处
- 二期新增：`backend/eco/`（5 文件）、`frontend/eco.js`、`index.html`（tab-eco + 导航）、`style.css`（callout+eco 样式）、`tests/test_eco.py`
- 三期/四期新增：`backend/eco/` 再增 7 模块（`codes/transition/urban/water/degradation/farmland/io_analysis`）、`app.py` 再增 9 路由（生态路由 5→14，总 67→76）、`index.html` 生态页二级子面板、`eco.js` 再增 ~300 行、`tests/test_eco34.py`（13 用例）
- 五期新增：`backend/eco/` 再增 4 模块（`accuracy/features_ml/samples/ml`）、`app.py` 再增 6 路由（ML 状态/训练/模型/激活/推理/对比）、`requirements.txt` 加 `lightgbm>=4.0,<5` 与 `joblib>=1.3`、`index.html` 生态页 ML 子面板、`eco.js` 再增 ~200 行、`tests/test_eco_ml.py`（13 用例）；全量测试 46 passed / 1 skipped
- L1C 下载修复：`indexer.py`（PATTERNS 可选后缀 + GENERIC_RE 词边界 + scan_bands 分辨率打分）、`downloader/sentinel.py`（`band_suffixes_for` 按级别选后缀集）、`indices/utils.py`（`s2_boa_offset` 对 L1C 返回 0）、`tests/test_l1c_regression.py`（27 用例）；全量测试 71 passed / 3 skipped
- 旋转裁剪广播修复：`indices/utils.py`（`_repeat_align` 改 reproject、`_bilinear_align` 边界广播、`align_to_grid` 形状守卫）、`tests/test_grid_align_regression.py`（11 用例）；全量测试 82 passed / 3 skipped
- 全系统审查完善：`app.py`（mkdir 路径校验 + 3 个 API 参数校验）、`downloader/http_utils.py`（`_safe_get` SSRF 逐跳校验）、`downloader/lutan.py`（传入 validate）、`frontend/app.js`（XSS 转义 + 勾选保持 + 卷帘对比 + readJson 统一）、`frontend/eco.js`（safeUrl + waitMlTask 硬超时）、`style.css`（卷帘/toast 样式）、`tests/test_security_regression.py`（9 用例）；全量测试 91 passed / 3 skipped
- 架构加固期新增：`backend/task_store.py`、`backend/downloader/checksum.py`；改 `tasks.py`（持久化/工厂重试）、`app.py`（启动恢复 + 5 类任务工厂 + 设置接口去掩码）、`config.py`（环境变量优先 + Fernet + 明文迁移）、`http_utils.py`（落盘前校验）、`sentinel.py`/`landsat.py`（官方 checksum 接入）、`frontend/app.js`（中断状态 + 凭据只读提示）、`README.md`（8.4/8.6 节）、`tests/test_arch_hardening.py`（6 用例）；全量测试 97 passed / 3 skipped
- 真实数据六指数测试与修复：`sentinel.py`（L1C 平铺节点遍历 + CDSE checksum 数组解析）、`indices/utils.py`（`_bilinear_align` 零初始化）、`tests/test_l1c_regression.py`（2 条）、`tests/test_grid_align_regression.py`（有限比例断言）；新增 `/workspace/rs-system-袁大滩真实数据测试报告.md` 与 `/workspace/yuandatan_test/`（6 张预览 + summary.json）；全量测试 99 passed / 3 skipped
- 链式恢复加固：`backend/task_store.py`（upsert 返回 bool）、`backend/tasks.py`（persist 结果传播 / consume_chain 写库失败回滚 / prune 豁免未消费链 / retry 深拷贝）、`backend/scheduler.py`（chain 描述写入 payload 落盘 + 删除 `_chain` 闭包线程 + `_on_task_finish` hook + `resume_chains` 两阶段领取）、`tests/test_chain_regression.py`（6 用例）；全量测试 **105 passed / 3 skipped**
- checksum 加固：`backend/downloader/checksum.py`（可选 blake3 + `normalize_algo`/`pick_official_checksum` + 审计 JSONL）、`backend/downloader/sentinel.py`（CDSE 校验值按可验证算法择优）、`README.md`（8.6/8.7 节）、`tests/test_checksum_b3.py`（5 用例）；全量测试 **110 passed / 3 skipped**
- UI 滚动修复（4.19）：`frontend/style.css`（`.scene-list.multi` 去 `max-height`，消除嵌套滚动）、`tests/test_ui_scroll_regression.py`（3 用例）；Playwright 实测上传后上滑可达顶；全量测试 **113 passed / 3 skipped**
- UI 滚动修复（4.20）：`frontend/app.js`（change 委托 blur 隐藏 file input 释放焦点锚定 + `main` 上 wheel 委托让 number 框滚轮滚动面板）、`frontend/style.css`（`.scene-list` 基础规则 `max-height:none;overflow:visible`、`.scene-list.multi` 补 `overflow:visible`、删媒体查询 `max-height:180px`）、`tests/test_ui_scroll_regression.py`（扩至 8 用例）；全量测试 **118 passed / 3 skipped**
- 陆探一号检索助手（4.21）：`backend/app.py`（新增 `POST /api/lutan/assist`，删 `/api/insar/download` 与 insar_download 工厂、retry 拒绝）、`downloader/jobs.py`（删 download_lutan_url）、`downloader/lutan.py`（仅保留导入通道）、`frontend/index.html`+`app.js`+`style.css`（SAR 字段置灰 + 助手弹窗 + 删下载入口）、`tests/test_lutan_assist.py`（6 用例）
- 色带切换（4.22）：`indices/registry.py`（RAMP_DEFS 单一源 + ramp_payload）、`indices/utils.py`（RAMPS 派生 + recolor_preview）、`app.py`（`/api/ramps`、`/api/recolor`）、前端色带下拉 + 卷帘同色带、`tests/test_ramp_regression.py`（7 用例）
- WorldCover A/B（4.23）：`eco/samples.py`（samples_from_worldcover 取数/缓存/降级）、`tools/ab_worldcover.py`（离线 A/B 脚本）、`tests/test_worldcover_ab.py`（7 用例）；结论为不接入 API、维持 tree，待独立标注验证
- SHP × 边界空间匹配（4.24）：新增 `backend/spatial_match.py`（双基准覆盖度 / LAEA 等积投影 / CRS 防御 / 上限 / 内存缓存 / 导出）、`app.py`（`POST /api/spatial-match` + `GET /api/spatial-match/export` + `Response` 导入）、前端检索下载页匹配面板 + 可排序结果表 + 地图高亮 + 导出、`tests/test_spatial_match.py`（10 用例）；浏览器端到端实测 2/3 命中、滚动委托正常、无 JS 错误；全量测试 **148 passed / 3 skipped**
- 矿山/生态上传边界裁剪（4.25）：`index.html`（两页各一组边界控件）、`style.css`（`.boundary-box`）、`app.js`（`miningClipAoi` + `miningBbox()` 返回 clip + 三处矿山请求体挂 clip + pagehide 释放）、`eco.js`（`ecoClipAoi` + `ecoScope()` + 四处生态请求体挂 clip，phase3/4 不传）、`tests/test_mining_eco_boundary.py`（18 用例）；浏览器端到端实测四接口带 clip、aoi_id 独立、移除/重传生命周期正常、上传后可上滑无回归；全量测试 **166 passed / 3 skipped**（后端零改动）
- 上传失败静默 bug 修复 + 二期正名（4.26）：`app.js`（四处边界上传 catch 内 return + 成功后释放旧 AOI、ZIP 加 selScenes、number 空值跳过）、`eco.js`（ec 上传同修）、`index.html`+`README.md`（二期正名）、`tests/test_upload_error_regression.py`（7 用例）+ 更新 `test_mining_eco_boundary.py`；浏览器端到端实测非法边界错误可见、重传失败保留旧边界、二期/三/四/五期标签连贯；全量测试 **173 passed / 3 skipped**
- UI 重构（4.27）：`index.html`（导航 5 组 11 项 + 数据看板 panel + 陆探检索独立 panel + 移除检索页 lutan radio + InSAR 文案）、`style.css`（`.rail-sep` 分组标题 + 看板全套 grid/环形/sparkline 样式 + 陆探页样式，无内滚）、`app.js`（看板 `initDashboard()` 聚合 5 接口 + 陆探模块 `#lt-map` 独立地图/框选/AOI 上传/`runLutanAssist` 参数化 + `syncSarFields` 简化 + 磁盘兼容读取）、`README.md`（导航说明 + 陆探检索功能项 + 过时文案修正）、`tests/test_dashboard_lutan_ui.py`（12 用例）；浏览器端到端实测看板/陆探/分组/主题/滚动全部通过；全量测试 **185 passed / 3 skipped**（后端零改动）
- 交付包：`/workspace/rs-system-optimized.zip`（内含已加密存储的账号凭据与本地密钥，注意保管；不含 586 MB 的真实下载影像）；全量测试 **218 passed / 3 skipped**
- 热红外无有效像元诊断（4.31）：`indices/pipeline.py`（`SceneCtx._st_unmasked()` 读未掩膜原始 ST 定标结果对照 + `st_nodata_detail()` 分 A 源数据/定标、B 边界裁剪全剔除、C 云掩膜剔除全部三类根因 + `st_nodata_error()` 生成带诊断数据与建议的异常）、`lst.py`+`tvdi.py`（裸抛笼统文案改为复用 `st_nodata_error()`，TVDI 另拆 NDVI 全无效分支）、`rsei.py`（ST 整幅无效且 `allow_no_heat=True` 时降级 3 分量并标注，修正误标「Sentinel-2 无热红外」）、`tests/test_st_nodata_diagnosis.py`（10 用例）；全量测试 **228 passed / 3 skipped**
- 整景重试模式（4.32）：`indices/pipeline.py`（`SceneCtx(full_scene=)` 计算期只应用云掩膜、跳过边界掩膜，`self.inside` 仍栅格化供输出裁剪/统计分母；`_run_one_full_scene()` + `_full_scene_attempt()` + `_full_scene_failure()` 实现「整景计算→按边界裁剪输出→边界内无像元自动关云掩膜兜底→仍无则确诊」；`run_indices(..., full_scene_retry=)`；`_annotate()` 写回 full_scene_retry/fallback_no_mask/quality 提示）、`indices/common.py`（`emit()` 整景模式保存前按 inside 裁剪 arr）、`app.py`（`ProcessIn.full_scene_retry` + `POST /api/tasks/{id}/retry-full-scene` + 任务工厂/历史重跑重建）、`tasks.py`（`retry_task(full_scene_retry=)` 强制覆盖）、`frontend/app.js`（失败卡片 + 任务列表双入口、结果标签、卡片级回退）、`tests/test_full_scene_retry.py`（16 用例）；浏览器端到端实测双入口按钮/标签/端点调用全部通过；全量测试 **243 passed / 3 skipped**
- 数据处理批量上传与文件夹自动检索（4.33，本轮）：`frontend/index.html`（scene-file/tif-file/insar-file 三入口加 `multiple`；新增 scene-folder/insar-folder 两个 `webkitdirectory` 文件夹入口）、`frontend/app.js`（新增 `DATA_EXT`/`filesOf`/`filesToForm`/`summarizeBatch` 通用工具；`uploadTifFiles`/`uploadSceneFiles`/`uploadInsarFiles` 三个批量上传函数；两个文件夹 change handler 递归检索并按后缀分类分流，toast 报告发现/跳过数）、`frontend/style.css`（`.folder-label` 区分样式）、`backend/app.py`（新增 `POST /api/upload/batch`、`POST /api/insar/upload/batch`，逐个复用单文件端点、部分失败隔离，单文件端点保持兼容）、`tests/test_batch_upload.py`（12 用例）+ 更新 `test_upload_error_regression.py`（selScenes 契约）；浏览器实测三入口 multiple、两文件夹 webkitdirectory 属性、后缀分类/汇总函数正确；curl 实测批量 TIF 返回 2 条、坏 ZIP 进 failed 不中断；全量测试 **256 passed / 3 skipped**
- 色带切换功能下线 + 定时归档体系（4.34，本轮）：**色带剔除（仅可切换层）**——`frontend/index.html`（删 `select#result-ramp` 与 `label.ramp-pick`）、`frontend/app.js`（删 rampMeta/activeRamp 状态、`/api/ramps` 加载、change 监听，`previewUrl()` 直返固定色带预览，`pickCompare()` 去 ramp 重着色）、`frontend/style.css`（删 `.ramp-pick` 样式）、`backend/app.py`（删 `GET /api/ramps`、`GET /api/recolor/{sid}/{index}` 路由及 recolor_preview 导入）、`tests/test_ramp_removed.py`（11 用例）+ 改 `test_lutan_assist.py`（路由存活→404）；**底层固定配色（RAMP_DEFS/RAMPS/colorize/save_result/符号化/DIVERGE_RAMP/ECO_COLORS）全部保留**，专题应用（矿山/生态）零改动。全量测试 **265 passed / 3 skipped**，端点实测 404、OpenAPI 不含两路径。**定时归档**——云端自动化两任务（每日 12:00/16:00，Asia/Shanghai，遥感科学与技术首席专家）云归档到资料库；本机 `local-backup.ps1` + `register-backup-task.ps1` 备份到 G:\rs_system。产物总包 `rs-system-全量产物归档-20261204_101740.zip`（8.35MB/26文件）已归档资料库。
- GitHub 产物同步体系（4.35，本轮）：**目标**——后续将所有产物持续同步至 GitHub 私有仓库 `rs-system-remote`（账号 cheng-f007）。**阻塞与裁决**——GitHub 连接器（GitHub App 集成模式）已授权但无权创建仓库（`create_repository` 返回 403 Resource not accessible by integration），且账号下无可用仓库；云端定时自动化可用的连接器仅资料库（tdocs-app），不含 GitHub。故裁决为「用户手动建空私有仓库 + 一次性推送基线 + 本机脚本定时同步（12:00/16:00）」双轨方案。**已交付（不依赖仓库）**——`/workspace/.gitignore`（排除 data/真实数据、缓存、credentials、临时文件）、`github-sync.ps1`（Token 从 `$env:GH_PAT` 读取且不写入 .git/config，首次自动 clone、产物白名单同步、仅变更时 commit/push、日志脱敏）、`register-github-sync-task.ps1`（管理员注册 `RS项目GitHub同步-1200`/`-1600` 两任务计划）。**待用户动作**——手动建空仓库 rs-system-remote 后即可推送基线并启用本机同步。
