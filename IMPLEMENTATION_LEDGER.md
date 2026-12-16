# RS-System 全功能开发进度台账

| 项目 | 内容 |
|---|---|
| 依据 | 《WorkBuddy-矿山环境监测全功能开发任务书》RS-DEV-002 1.0 + 《RS-SRS-001 V1.1 评审稿》 |
| 工作分支 | `feature/mine-monitoring-v12` |
| 回退快照 | `903faf4648ad468516616215f9cfb69ceff06a7a`（分支创建点，`.git/snapshot-before-v12`）；文件副本 `.snapshot-v12/` |
| 起始状态 | main 与远端一致，工作区干净，472 passed / 3 skipped |
| 台账规则 | 每项填写"实现位置 / 变更版本 / 测试编号 / 实测结果 / 证据 / 状态"；状态取值：未开始 / 进行中 / 完成 / 受阻 / 跳过 |

## 状态符号
- ✅ 完成（有实现 + 测试 + 证据）
- 🔄 进行中
- ⛔ 受阻（写明原因与复测步骤）
- ⬜ 未开始

---

## V1.2 批次 — 成果隔离、环境、历史与状态修正

| 编号 | 任务摘要 | 状态 | 实现位置 | 测试/证据 |
|---|---|---|---|---|
| RS-01 | 重算按运行编号隔离写入，先临时目录后发布，历史绑定不可变清单 | ✅ | `history.py`:new_run_id/run_layout/begin_run/commit_run/abort_run/build_artifact_manifest/freeze_result_dir | `test_ledger_v12_rs01_isolation.py`（7 用例） |
| RS-02 | 基础依赖含投影库；基础版/含模型版各一条安装测试；启动前验证导入 | ✅ | `requirements.txt` 增 `pyproj>=3.6,<4`；`backend/preflight.py`（必需 9 项 + 可选 2 项导入自检，中文缺失提示）；`buildings.py` 顶层 pyproj 改为惰性导入；`app.lifespan` 启动前 `assert_ready()` | `tests/test_rs_remediation_v20.py`：基础清单声明投影库且不含模型扩展、预检通过/缺 pyproj 中文拒绝、基础版屏蔽 samgeo/torch/lightgbm 仍可导入主应用并读取指数列表、含模型版清单与 SAM 诊断/测地面积/矩形度可用 |
| RS-03 | 批处理部分失败状态与计数、失败明细、按失败子项重试 | ✅ | `tasks.py`:batch_summary/failure_rows/retry_subitems；`history.py`:_digest_process/failures_csv | `test_ledger_v12_rs03_partial.py`（8 用例） |
| RS-04 | 差值统计三态（可用/无有效像元/失败），零变化不得误报为失败 | ✅ | `history.py`:diff_stat_state | `test_ledger_v12_rs04_diffstate.py`（8 用例） |
| RS-05 | 跨期输入校验前后端一致，同景/缺景拒绝，返回缺失列表 | ✅ | `app._validate_periods`（去重→核实存在→日期时相→有效时相数；`PeriodCheckError` 400 带 `code`/`missing`/`dates`/`scenes_by_date`），口径「同日不同景=同一时相」写入 `SAME_DATE_POLICY`；接入 diff/timeseries/mining 两接口/eco growth/transition/urban/water/farmland/fragmentation；前端 `crossPeriodError` 同口径预检 | `tests/test_rs_remediation_v20.py`：同景/缺景（missing 列表）/同日不同景/无日期景均拒绝不出结论；正常两景差值与时序仍出结果；7 个跨期路由共用同一校验 |
| RS-06 | LST 归一化说明统一由执行结果生成，记录请求/实际方法与跳过原因 | ✅ | `frontend/app.js` 时序页：appliedCount/skippedCount 从 `norm.applied`/`norm_note` 推导 | `tests/test_rs06_norm_note_source.py`（3 用例）；状态区分已应用/已跳过/未生效三态 |
| RS-07 | 历史产物清单完整分页、总字节、任务固化目录、超 400 条归档提示 | ✅ | `history.py`:build_artifact_manifest/paginate/manifest_page/archive_stats；`add(result_dir=)` | `test_ledger_v12_rs07_manifest.py`（7 用例） |
| RS-16 | 数据库连接显式关闭、事务提交回滚、高频写入耗时记录 | ✅ | `task_store.py`:_managed/upsert_many/write_stats | `test_ledger_v12_rs16_dbsession.py`（6 用例） |
| RS-17 | 首次启动不误报历史损坏；有效/损坏/缺失三类区分；测试改为可配置夹具 | ✅ | `history.py`:classify_load/_load_with_status/last_load_status | `test_ledger_v12_rs17_loadstates.py`（6 用例） |
| M01-基础 | 项目与边界持久化基础（完整功能在 V1.3） | ⬜ | 待定 | 待补 |

**V1.2 阶段验证**：旧成果可恢复、基础环境可启动、异常重算不影响历史。

## V1.3 批次 — 项目管理、智能选景、按需下载与拼接

| 编号 | 任务摘要 | 状态 | 实现位置 | 测试/证据 |
|---|---|---|---|---|
| M01-01 | 项目列表/创建/编辑/复制/归档/恢复/搜索/切换，编号冲突提示 | ✅ | `projects.py` + `app.py` `/api/projects*`（12 路由） | `test_app_routes_v15.py`（CRUD/冲突/搜索/复制/归档恢复） |
| M01-02 | 四类边界（矿权/监测/缓冲/修复责任），SHP/ZIP/GeoJSON/KML 导入与绘制编辑 | ✅ | `projects.py`:add_boundary/parse_boundary_file + `/api/projects/{id}/boundaries[/import]` | `test_app_routes_v15.py`（四类校验、非法类型拒绝、测地面积） |
| M01-03 | 分区类型与稳定区号、生效日期、版本；旧任务加载旧版 | ✅ | `projects.py`:add_zone/update_zone_boundary/get_zone_version/list_zone_versions + `/api/zones/*` | `test_app_routes_v15.py::test_zone_versioning_keeps_history`（v1 停用保留、?version=1 可取） |
| M01-04 | 临时 AOI 保留，明确保存才持久化；删除/归档列明影响 | ✅ | `projects.py`:project_impact/delete_project + `/api/projects/{id}/impact` | `test_app_routes_v15.py::test_project_impact_before_delete`（删项目保留边界版本） |
| M01-05 | 项目首页聚合待下载/进度/缺测/待复核/最近成果/历史批次 | ✅ | `projects.py`:project_summary + `/api/projects/{id}/summary` | `test_app_routes_v15.py::test_project_summary_aggregates` |
| M02-01 | 检索保留 + 项目多边形/传感器/季相筛选、分页、重复合并 | ✅ | `selection.py`:dedup_products/paginate + `coverage.py` + `/api/selection/paginate` | `test_selection_v13.py` + `test_app_routes_v15.py` |
| M02-02 | 两步质量判定：元数据初筛 + 真实矿界内质量波段复核 | ✅ | `selection.py`:prescreen/mine_boundary_quality + `/api/selection/prescreen` `/quality` | `test_app_routes_v15.py::test_selection_prescreen_reports_reasons`（逐条拒绝原因） |
| M02-03 | 可配置评分、候选对照、质量叠加图、逐项得分、拒绝原因、人工指定 | ✅ | `selection.py`:score_candidate/rank_candidates/apply_manual_override + `/api/selection/rank` `/override` | `test_app_routes_v15.py`（排序稳定、逐项得分、缺波段硬拒、人工指定必填理由并留痕） |
| M02-04 | 日/月/季/年/跨年同期检索，多景组合覆盖、并集去重的面积 | ✅ | `selection.py`:period_to_window/combine_tiles + `/api/selection/period` `/combine` | `test_app_routes_v15.py::test_selection_period_cross_year`（闰日回退 2/28）、`combine_tiles` |
| M02-05 | 统一日期时间校验，归档不晚于本地今天，未来计划可存不可提前下载 | ✅ | `selection.py`:validate_archive_window/validate_future_plan + `/api/selection/validate-window` | `test_app_routes_v15.py::test_selection_archive_window_rejects_future`（归档拒未来、计划可存 executable=false） |
| M03-01 | 依模板求资产并集，下载前展示必要/已缓存/缺失/体积/空间 | ✅ | `downloader/jobs.py`:required_bands/build_asset_plan + `/api/download/plan` | `test_projects_v13.py::test_build_asset_plan_cached_missing_update`、`test_app_routes_v15.py::test_download_plan_lists_necessary_cached_missing`（四态+体积+空间+通道+分辨率） |
| M03-02 | 按波段/整包/窗口读取，显示实际传输量与保存量 | ✅ | `downloader/jobs.py`:DownloadJob.net_bytes/saved_bytes | `test_projects_v13.py::test_download_job_state_machine` |
| M03-03 | 资产缓存去重索引，兼容旧场景与不完整场景补齐 | ✅ | `downloader/jobs.py`:asset_key/cache_put/cache_get/cache_verify/mark_stale/backfill_scene_assets + `/api/download/cache*` | `test_projects_v13.py::test_cache_dedup_verify_and_backfill`（范围参与键，小范围缓存不得误当全景） |
| M03-04 | 暂停/恢复/取消/重试/通道切换/空间不足提示/校验失败重取 | ✅ | `downloader/jobs.py`:DownloadJob 状态机（7 态）+ choose_fallback + `/api/download/fallback` | `test_projects_v13.py::test_download_job_space_insufficient`、`test_app_routes_v15.py::test_download_fallback_actions`（替换→扩窗→缺测不制造指数值） |
| M03-05 | 多景统一网格拼接，重叠区优选，保留来源索引 | ✅ | `coverage.py`:mosaic_scenes + `/api/download/mosaic` | `test_projects_v13.py::test_mosaic_cross_date_requires_permission`、`test_app_routes_v15.py::test_download_mosaic_requires_cross_date_permission` |
| M03-06 | 下载后按分区复算有效率/云影/完整性，自动备选与缺测记录 | ✅ | `coverage.py`:recompute_zone_quality + `/api/download/zone-quality` | `test_app_routes_v15.py::test_download_zone_quality`（矿界内真实比例） |
| RS-08 | 重新启用调度 30 秒内实际启动，记录启用/入队/启动时间 | ✅ | `scheduler.py`:`_wake_event`/`wake()`/`update_schedule`/`_run_due`/`_loop` | `tests/test_scheduler_wake_v20.py`（5 用例通过）；Event 唤醒替代 sleep(60)，enable→enqueue→start 三段计时 |
| RS-09 | 近似重跑分别存原范围/几何/栅格化面积，近似标识透传 | ✅ | `geom.polygon_area_km2`（与 `parse_aoi` 同一球面算法）；`_rect_clip` 写 `area_original_km2`/`area_geometry_km2`，主 `area_km2` 改为实际几何面积；`pipeline._annotate` 落盘 `area_rasterized_km2` + `approx` 到 stats.json；`_rerun_process` 新历史记录与响应带 `approx` 及三种面积；历史摘要与前端结果卡明确标注「矩形近似」 | `tests/test_rs_remediation_v20.py`：带孔多边形原面积<矩形面积可区分、重算值与 pyproj 独立计算偏差<0.5% 且与 parse_aoi 一致、stats.json 含三面积与 approx、近似重跑历史/响应透传 |

**V1.3 阶段验证**：跨两景覆盖矿区、重复执行不重复下载。

## V1.4 批次 — 六个新指数、九套模板、批处理、统一网格、跨期基准

| 编号 | 任务摘要 | 状态 | 实现位置 | 测试/证据 |
|---|---|---|---|---|
| M04-01 | 新增 NDMI/MSAVI2/NDRE/AWEI/NDBSI/WET 六个入口，注册表 ≥18 | ✅ | indices/new_indices.py、registry.py、pipeline.py 头部 | test_new_indices_v14.py（30 用例） |
| M04-02 | 同批同入口不同公式独立文件/图例/汇总/缓存/历史 | ✅ | indices/new_indices.py、registry.py、pipeline.py 头部 | test_new_indices_v14.py（30 用例） |
| M04-03 | 新增指标全面接入波段规划/预览/直方图/分级/统计/差值/时序/分区/报告/下载/重跑 | ✅ | indices/new_indices.py、registry.py、pipeline.py 头部 | test_new_indices_v14.py（30 用例） |
| M04-04 | 九套内置模板 + 自定义模板复制/编辑/保存/删除、版本化 | ✅ | `backend/templates.py`（9 内置 + 自定义版本式存储 + 校验 + 依赖预览 + 基准拟合 + 冻结 + 渲染快照）+ `app.py` `/api/templates*`（14 路由） | `tests/test_templates_v14.py`（13）：九套齐全可提交、哨兵-2 无热红外→LST/TVDI/UTFVI 不适用且 RSEI 降级三分量、Landsat 无红边→NDRE 不适用、AWEI 双公式同批复现（AWEI/AWEI_NSH）、内置只读需复制、编辑追加 v2 旧版不变且可复算、删除后指定版本可取、check_selection 不得静默跳过必选项、基准拟合统计与权重归一化、冻结后新版不改旧冻结版、渲染 hash 稳定与 overrides 校验；`test_app_routes_v15.py::test_template_routes_end_to_end` |
| M04-05 | 批处理按期间/场景/指数/公式记录状态，多项目排队与失败子项重试 | ✅ | `backend/batch.py` + `/api/batch*`（8 路由） | `tests/test_batch_v14.py`（10）：维度状态、partial_success 计数、异常隔离、运行中取消保留已完成项、重试只跑 failed、FIFO 串行、CSV BOM+JSON 导出；`test_app_routes_v15.py::test_batch_routes_end_to_end` |
| M05-01 | 项目标准网格与统一对齐模块，错位/不同 CRS 配准或阻断 | ✅ | geom.py/normalize.py/rsei.py/quality.py | test_quality_v14.py（45 用例） |
| M05-02 | 连续/分类分别重采样，记录原始与输出分辨率方法 | ✅ | geom.py/normalize.py/rsei.py/quality.py | test_quality_v14.py（45 用例） |
| M05-03 | 跨传感器 PIF/直方图匹配、共同有效区、TOA/BOA 阻止差值 | ✅ | geom.py/normalize.py/rsei.py/quality.py | test_quality_v14.py（45 用例） |
| M05-04 | FVC 项目统一端元、基准期估计、历史端元锁定与版本 | ✅ | geom.py/normalize.py/rsei.py/quality.py | test_quality_v14.py（45 用例） |
| M05-05 | RSEI 单期/联合归一化/固定基准三模式，四分量导出与冻结 | ✅ | geom.py/normalize.py/rsei.py/quality.py | test_quality_v14.py（45 用例） |
| M05-06 | 时序差值同一参数快照；共同有效区/有效率/缺测/间隔显示 | ✅ | geom.py/normalize.py/rsei.py/quality.py | test_quality_v14.py（45 用例） |
| M05-07 | 每次分析输出质量报告，阻断/警告/可用三态 | ✅ | geom.py/normalize.py/rsei.py/quality.py | test_quality_v14.py（45 用例） |
| RS-13 | 降采样状态由输入输出网格计算，写入失败阻止发布 | ✅ | indices/utils.py:read_profile 内嵌原始网格；pipeline.py:_annotate/compute_array 实测判定 | test_rs13_downsample_state_v14.py（3 用例） |
| RS-14 | EVI2 两波段不被三波段校验拦截，前后端共用规则 | ✅ | indices/new_indices.py、registry.py、pipeline.py 头部 | test_new_indices_v14.py（30 用例） |

**V1.4 阶段验证**：同一参数快照可重复计算，错误口径被阻止。

## V1.5 批次 — 分区统计、变化图斑、复垦评价与复核

| 编号 | 任务摘要 | 状态 | 实现位置 | 测试/证据 |
|---|---|---|---|---|
| M06-01 | 按项目/分区/期间/指数/公式批量统计全套统计量 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M06-02 | 几何/栅格/有效/无效/共同有效面积与有效率，三种单位，禁经纬度当米 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M06-03 | 独立统计与互斥汇总，重叠/越界/空区诊断，并集去重 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M06-04 | XLSX/CSV/SHP/GeoPackage 导出，中文长字段与 SHP 短字段映射 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M07-01 | 六类候选规则，可配置阈值/最小面积/连续期数/邻域/分区 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M07-02 | 共同有效区差值、多指标判定、噪声过滤、连通域、矢量化与几何修复 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M07-03 | 图斑稳定编号与完整属性、前后对照、证据图、CRS | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M07-04 | 待复核/确认/驳回/需现场核查四态，修改轨迹，不自动判违规 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M08-01 | 复垦地块档案、三期间与对照区配置、时间顺序校验 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M08-02 | 七项复垦指标，含公式/期次/单位/分母/质量标签 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M08-03 | 地块与年度趋势、等级面积堆叠、变化分级图与统计表 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |
| M08-04 | 恢复后再退化与持续改善识别，四类序列状态 | ✅ | backend/mine_{stats,patches,reclamation}.py + mining.py 门面 | test_mine_business_v15.py（21 用例） |

**V1.5 阶段验证**：地图、图斑、统计和复核记录互相对应。

## V1.6 批次 — 制图、报告、归档与 GIS 成果

| 编号 | 任务摘要 | 状态 | 实现位置 | 测试/证据 |
|---|---|---|---|---|
| M10-01 | A3/A4 横纵模板、完整地图要素、四种纸张 300 DPI PNG/PDF | ✅ | `reporting.py`:render_thematic_map/render_map_templates | `test_reporting_v16.py`（四模板尺寸、300DPI、中文0缺字） |
| M10-02 | 单期/对照/差值/分级/复垦/图斑专题图，多期统一断点色带 | ✅ | `reporting.py`:render_thematic_map(kind 六类)/`_norm_rgba` | `test_reporting_v16.py`（NoData≠真实0、shared_scale 同色） |
| M10-03 | GeoTIFF/SHP/GPKG/CSV/Excel/Pro 图层/QGIS 样式导出 | ✅ | `reporting.py`:export_geotiff/export_vector/export_table/export_gis_bundle；`symbology.py` | `test_reporting_v16.py`（SHP/GPKG中文、xlsx、样式校验） |
| M10-04 | 可编辑 Word 与 PDF 报告，数字与 Excel/栅格一致，不编造缺测结论 | ✅ | `reporting.py`:write_monitoring_report + `_improvement_or_neutral` | `test_reporting_v16.py`（11章节、缺测期剔除诱导结论） |
| M10-05 | 11 类目录归档、整批打包、完整性验证、历史下载、文件名规范 | ✅ | `reporting.py`:build_archive_name/archive_batch/verify_archive/list_archives | `test_reporting_v16.py`（去重命名、凭据剔除、篡改检出） |
| RS-15 | InSAR 独立解缠预览、单位标注、配对口径与排序 | ✅ | `insar/pipeline.py`:PREVIEW_UNITS/pair_priority/suggest_pairs/run_pair | `tests/test_diagnostics_v20.py`（0/1/2/3 天优先级、同日先于相邻、配对产物带单位） |

**V1.6 阶段验证**：在交付软件中实际打开成果，核对内容与版式。

## V2.0 批次 — 周期调度、全链路联调、整改与验收

| 编号 | 任务摘要 | 状态 | 实现位置 | 测试/证据 |
|---|---|---|---|---|
| M09-01 | 项目级月/季/年/自定义周期，业务时区、月底闰年、暂停恢复补跑 | ✅ | `backend/cycle.py` + `scheduler.py` 周期字段/预览/触发/暂停恢复/补跑 | `tests/test_cycle_v20.py`（10）：十种周期、Asia/Shanghai 时区、闰年与月末夹取且设定日不降级、`period_key`、`missed_runs` 补跑截断 |
| M09-02 | 按项目快照串联全链路，修正只取最新景与参数为空 | ✅ | `backend/flow.py`（执行标识 `ex_`+sha256[:24]、八步状态机、预算/并发闸门、`seq` 稳定排序）+ `scheduler._run_project_flow` | `tests/test_flow_v20.py`（14）、`tests/test_schedule_m09_v20.py`（8）：模板快照进入 cfg、带孔边界原样 clip 与 boundary_version、同快照重复跳过、无边界报原因 |
| M09-03 | 每步输入输出/耗时/状态/失败原因/重试，断点恢复与幂等 | ✅ | `flow.resume_run`/`retry_run`/`cancel_run`、`_write_run` 取消合并、`_mark_downstream` | `tests/test_flow_v20.py`：断点恢复跳过已完成、失败重试、取消保留已完成、幂等跳过 |
| M09-04 | 候选替换/时间扩展/缺测处置/并发内存磁盘预算 | ✅ | `flow._try_replace`/`_rebind_and_rerun`、`DEFAULT_POLICY`、`_adapter_budget`、搜索窗口 `max_expand_days` | `tests/test_flow_v20.py`：磁盘预算不足 paused、并发上限阻塞第二 run、候选替换受 `max_replace` 限制、缺测降级策略 |
| M09-05 | 待复核版与确认版报告，两版关联与变更日志，禁止覆盖确认成果 | ✅ | `backend/flow_reports.py`（draft/confirmed、`parent_id`/`supersedes`/`superseded_by`、`diff_payload`）+ `/api/reports*`（5 路由） | `tests/test_flow_reports_v20.py`（5）：同期重跑独立版本不动确认版、`superseded_by` 链、diff 定位图斑/指数/参数/面积、确认版拒绝修改 |
| RS-10 | 模型不可用原因细分（未安装/动态库/权重缺失/推理异常）与最小自检 | ✅ | `eco/ml.py`:_classify_lgb_error/diagnose_lightgbm；`buildings.py`:_classify_sam_exception/diagnose_sam | `tests/test_diagnostics_v20.py`（21 用例，四类原因 + 探测异常归类） |
| RS-11 | 空间/随机验证分列，激活条件与真实版本号修正，版本唯一后缀 | ✅ | `eco/ml.py`:plan_validation/_new_version_id/VALIDATION_LABELS/ptr_active_matches | `tests/test_diagnostics_v20.py`（样本/类别不足降级、严格模式拒退化、版本唯一后缀、两次训练激活一致） |
| RS-12 | 看板成功率分母与业务时区日统计准确 | ✅ | `dashboard_stats.py`:`business_day`/`compute_summary`/`dashboard_payload` | `tests/test_dashboard_stats_v20.py`（7 用例）；终态分母、取消/中断不计成功、UTC+8 边界 00:30/07:59/08:00 |

**V2.0 阶段验证**：新建项目与旧版升级两条路径均完成验收。

## E2E 验收场景

| 编号 | 场景 | 状态 | 证据 |
|---|---|---|---|
| E2E-01～13 | 见任务书第 14 章，逐项登记通过/未通过/受阻/未执行/不适用 | ✅（10 通过 / 2 部分通过 / 1 未执行） | `E2E-验收登记-20261215.md`：E2E-01 迁移回退（`tests/test_migrate_v20.py`）、E2E-03/04/05 补充用例（`tests/test_e2e_acceptance_v20.py`）、E2E-02 真实影像证据（`docs/e2e/E2E-02-real-data-20261215.json`）；部分通过=E2E-02 在线下载、E2E-11 人工打开；未执行=E2E-13 固定机性能签认 |

---

## 本轮集成记录（2026-12-15）

| 项 | 内容 |
|---|---|
| NDRE 红边波段映射修正 | `indexer.py`：B8A 由 `nir` 改为独立逻辑波段 `nir2`（B8A 与 B08 在 L1C 平铺目录同分，映射到 nir 会让 NDVI 随机换波段）；B05→`re`；`_band_score` 把 `nir2` 归入 20m 组 |
| NDRE 近红外回退显式化 | `new_indices.run_ndre`：优先 `nir2`（B8A 20m，与红边同分辨率），缺失回退 `nir` 并写 `nir_fallback=true`；`registry.NDRE` 增加 `optional_needs=["nir2"]` |
| 红边按需下载 | `sentinel.band_suffixes_for(name, need_red_edge)`；默认不含 B05/B8A（体积不变），NDRE 时追加；`jobs.needs_red_edge(indices)` + `DownloadJob` 透传 |
| app.py 业务路由集成 | 新增 52 个路由：M01 项目/边界/分区（18）、M02 选景（11）、M03 下载编排（7）、M06-M08 矿山业务（7）、M10 制图/报告/归档（8）、诊断（1）；API 路由总数 99→151 |
| 集成期发现并修复的缺陷 | ① 图斑 `_geom`（shapely）无法 JSON 序列化 → `_jsonable_patches` 转 GeoJSON `geometry`，内部字段不外泄；② profile 的 Affine 无法序列化 → `_jsonable_profile`/`_profile_from_json` 往返；③ 近似分区（仅外包框）参与栅格统计 → 显式 400 报错而非静默跳过；④ **`selection.mine_boundary_quality` 违反 `mask_for_grid` 契约**——先把几何转成栅格 CRS 再传入被二次投影，报 `PROJ: utm: Invalid latitude`，矿界内质量复核在 UTM 栅格上全部返回未知；改为只把非 4326 输入归一到 4326 |
| 测试 | 新增 `tests/test_app_routes_v15.py`（36 用例）+ `test_l1c_regression.py` 红边用例（+7）；全量 **749 passed / 3 skipped / 0 failed** |
| M04-04 模板层 | `backend/templates.py`：9 内置模板只读、自定义模板版本追加（v1→v2，旧版永不变）、copy/update/delete(保留版本)/restore、`validate_template`、按传感器依赖预览（RSEI 三分量降级 / NDRE 无红边不适用）、`check_selection` 防静默跳过必选、`fit_baseline`（分位统计+权重归一）、`freeze_template`、`render_template` 快照（spec_hash 16 位）；14 条 `/api/templates*` 路由；测试 13+1 |
| M04-05 批处理 | `backend/batch.py`：子项按 项目/期间/场景/指数/公式 记录状态；单 worker FIFO 串行队列（多项目排队）；`cancel_batch` 运行中取消保留已完成项；`retry_failed` 只重置 failed（成功项与产物不动）；`export_batch` CSV(BOM)+JSON；并发写入合并取消标志防止覆盖取消；8 条 `/api/batch*` 路由；测试 10+1 |
| M09-01 周期调度 | `backend/cycle.py`：`cycle` 十种周期（interval/daily/3day/weekly/monthly/quarterly/yearly/custom）、业务时区 Asia/Shanghai（zoneinfo 失败回退固定偏移）、`next_run_ts`/`preview_next`、`period_key`、`missed_runs` 补跑（截断标 `truncated`）；月底/闰年夹取但设定日不降级；`scheduler` 增 `compute_next_run`/`preview_schedule`/`trigger_schedule`/`pause_schedule`/`resume_schedule`、`last_period`/`missed_count` 记录 |
| M09-02 流程引擎 | `backend/flow.py`：执行标识 `ex_`+sha256[:24]（同执行标识已成功→`skipped_duplicate`，`force` 则新 run 并关联 `previous_run_id`）；八步状态机 search→select→download→quality→process→stats→patches→report；`seq` 单调序号保证列表倒序稳定；磁盘预算不足→paused、并发上限→queued；下载命中场景库→cached |
| M09-03 断点恢复 | `flow.resume_run`/`retry_run`/`cancel_run`：已完成步骤跳过、失败步骤重跑、下游步骤标 `blocked_by`；取消写入合并避免覆盖 |
| M09-04 候选替换与调度串联 | `_try_replace`+`_rebind_and_rerun`（候选替换上限 `max_replace`、降级策略 `on_missing`）；`scheduler._run_project_flow`：模板 `render_template` 快照（spec_hash、参数/阈值/公式）→ 项目边界（带孔原样 clip + `boundary_version`）→ `flow.create_run(trigger="schedule")` |
| M09-05 报告两版 | `backend/flow_reports.py`：draft/confirmed 两版、`parent_id`/`supersedes`/`superseded_by`、`change_log`（含 `diff_payload` 定位指数/参数/图斑/面积）；已确认报告不可覆盖（`ReportError`）；5 条 `/api/reports*` 路由 |
| 本轮测试汇总（M09） | 新增 `tests/test_cycle_v20.py`(10)、`test_flow_v20.py`(14)、`test_flow_reports_v20.py`(5)、`test_schedule_m09_v20.py`(8)；全量 **811 passed / 3 skipped / 0 failed**（774 → 811，+37） |
| RS-02 依赖与启动预检 | `requirements.txt` 补 `pyproj>=3.6,<4`；新增 `backend/preflight.py`（必需 9 项+可选 2 项，中文缺失提示与安装命令）；`buildings.py` 顶层 pyproj 改惰性 `_geod()`；`app.lifespan` 启动前 `preflight.assert_ready()`，可选模型缺失仅告警 |
| RS-05 跨期输入校验 | 新增 `_validate_periods`：去重→核实场景存在（`missing` 列表）→成像日期必填→按日期计有效时相（同日不同景=同一时相，`same_date` 策略）→不足 2 期拒绝；`PeriodCheckError` 统一 400 响应含 `code/missing/dates/scenes_by_date`；覆盖 diff、timeseries、mining/tailings-series、mining/dump-change、eco/growth、eco/transition、eco/urban、eco/water、eco/farmland、eco/fragmentation；前端 `crossPeriodError` 同口径预检 |
| RS-09 近似裁剪三种面积 | `geom.polygon_area_km2`（与 `parse_aoi` 同算法）；`_rect_clip` 分别写 `area_original_km2`/`area_geometry_km2` 且主面积改用实际几何；`pipeline._annotate` 落 `area_rasterized_km2`+`approx` 到 stats.json；`_rerun_process` 新历史与响应透传 `approx` 与面积并生成区分说明；历史摘要/前端结果卡明确标注「矩形近似」 |
| 本轮测试汇总（RS 整改） | 新增 `tests/test_rs_remediation_v20.py`（16）；全量 **827 passed / 3 skipped / 0 failed**（811 → 827，+16） |
| 升级/备份/迁移/回退（E2E-01） | 新增 `backend/migrate.py`：zip 备份 + manifest（逐文件 sha256/字节）、幂等迁移（schema_version、旧历史缺精确范围只标 `scope_precision=insufficient`「历史信息不足」不伪造面积、项目时区/归档与调度周期默认值）、回退校验摘要并清除迁移元数据；CLI `python -m backend.migrate status|backup|migrate|rollback`；4 条 `/api/upgrade/*` 路由（回退路径限定 data/backups） |
| 真实影像缺陷修复 | Landsat C2 L2（uint16 SR/ST）在 `max_px` 降采样时 `ma.filled(np.nan)` 抛 `TypeError: Cannot convert fill_value nan to dtype uint16` → 先转 float32 再填充（`indices/utils.py`）；真实 S2B/Landsat-9 抽检通过：`docs/e2e/E2E-02-real-data-20261215.json`；回归 `tests/test_band_read_uint16_v20.py` |
| E2E 登记 | `E2E-验收登记-20261215.md`：E2E-01～13 逐项状态/实测/证据/缺口（10 通过、2 部分通过、1 未执行）；补充 `tests/test_e2e_acceptance_v20.py`（5：质量优选三景、按需补齐与缓存复用、模板×传感器无伪 LST、注册表入口与公式变体） |
| 本轮测试汇总（E2E） | 新增 `tests/test_migrate_v20.py`(6)、`test_e2e_acceptance_v20.py`(5)、`test_band_read_uint16_v20.py`(2)；全量 **840 passed / 3 skipped / 0 failed**（827 → 840，+13） |
| 前端集成（V2.0 工作台） | 新增 `frontend/v2.js` + `index.html` 7 个新标签/面板：项目与边界（M01：项目 CRUD/切换/复制/归档/恢复/删除前 impact 确认、四类边界文件导入与 GeoJSON 粘贴、分区与摘要）；智能选景（M02：六项权重保存、预筛/排序、人工指定带理由）；监测模板（M04-04：列表/版本/删除恢复/复制、按传感器依赖预览、选择校验、渲染快照、冻结、自定义模板校验创建）；批处理（M04-05：创建入队/队列状态/明细/开始/取消/重试/导出）；流程与报告（M09：周期调度 10 种周期+预览/触发/暂停/恢复/删除、项目流程发起/详情/恢复/重试/取消/导出、报告两版生成/确认/diff）；升级维护（状态/备份/迁移/回退二次确认）；矿山业务（M06 分区统计+导出、M07 图斑提取/四态复核/导出、M08 复垦评价+趋势、M10 制图/报告/GIS 包/归档）；样式 `style.css` 追加 `.v2-*`；测试 `tests/test_frontend_v2_ui.py`（10：标签面板配对、脚本顺序、路由覆盖、安全转义、破坏性操作确认、传感器/复核状态取值一致、静态服务可达） |
| 本轮测试汇总（前端 V2.0） | 同步更新 `test_dashboard_lutan_ui.py` 导航断言（6 分组 / 20 标签）；全量 **850 passed / 3 skipped / 0 failed**（840 → 850，+10） |
| 界面中文化 / 去参数化（V2.1） | `frontend/v2.js`：修复 `table()` 的 HTML 列被转义（操作按钮/状态标签显示源码文本），全部 HTML 列改用 `h:` 渲染；后端枚举统一中文标签（边界类型、分区类型、周期、触发方式、状态、波段、模板名、升级字段）；移除全部 JSON 输出（快照/差异/报告/运行/调度预览改为中文文本），移除指纹与各类内部编号列；选景候选、分区统计场景、图斑/复垦场景、流程/调度模板、报告对比全部改为下拉多选。`frontend/index.html`：隐藏算法参数、识别参数、预处理细节、差分干涉/小基线集参数、训练参数与矿山阈值；移除参数说明弹层与 `param-docs.js` 引用；移除模板新建/报告载荷/批处理场景映射/制图载荷等 JSON 输入，改为中文业务控件；雷达干涉、陆地卫星、高分、AOI/NoData/SLC/TOA 等表述全部中文化。`frontend/app.js`：`docBtn` 返回空串、停用静态「?」注入；历史与结果文案中文化。新增 `tests/test_ui_chinese_v21.py`（6 用例），调整 `test_param_doc_regression.py` 为「界面不加载说明脚本 + 字典数据仍完整」；全量 **856 passed / 3 skipped / 0 failed**（850 → 856，+6） |

## 下一项编号
**交付收尾（非代码阻塞）**
1. GitHub 推送：本地待推提交需经 `socks5h://127.0.0.1:10808` 代理并一次性注入 classic PAT（`feature/mine-monitoring-v12` → `origin/main`）。
2. 人工验收项：E2E-02 在线检索/下载、E2E-11 Word/Excel/GIS 阅读器打开核对、E2E-13 固定测试机性能签认。
3. 真实 `data/` 迁移演练：先 `python -m backend.migrate backup` 再 `migrate`，必要时 `rollback`。

前置已完成：后端全量接口与测试、V2.0 全部前端入口（7 个新页面）、E2E-01～13 登记。

## 批量完成记录
（每批次完成后在此追加：完成时间、实测统计、遗留问题、下一批次）

## 复验整改批次（2026-12-15，V2.1 复验整改）

| 项 | 内容 |
|---|---|
| 依据与范围 | 复验报告 F01～F08 整改 + 复验台账逐项核销（50 开发任务 / 17 整改复验 / 13 综合验收 / 9 模板验收 / 111 原需求 / 20 原验收，合计 220 项）；完整报告见 `docs/复验整改与复测报告-20261215.md` |
| F01 运行隔离与校验发布 | `backend/history.py`（run_layout/begin_run/commit_run/abort_run/verify_run/recover_interrupted/isolation_key）、`backend/indices/pipeline.py`（逐指数独立运行目录→校验清单→发布）、`app.py` 结果接口 `run_id`；回归 `tests/test_review_f01_isolation.py`(3) |
| F02 共用配置生成器 | 新增 `backend/flow_config.py`；`/api/flow/runs` 与 `scheduler._run_project_flow` 共用项目边界+模板快照+期间窗口+TVDI 固定边；回归 `test_review_f02_flow_config.py`(4) |
| F03 期间检索与矿内质量 | `flow._adapter_search/_adapter_select/_candidate_quality`；回归 `test_review_f03_period_quality.py`(5) |
| F04 网格对齐与共同有效区 | `mining.dump_change`、`app._load_rasters` 统一 `StandardGrid+align_to_standard`；回归 `test_review_f04_align.py`(3) |
| F05 下载编排 | `flow._ensure_product_assets/_adapter_download/_mosaic_products/_adapter_quality`（资产计划/缓存核验/差量补齐/替补/拼接/矿界质检）；回归 `test_review_f05_download_quality.py`(5) |
| F06 AWEI_NSH 与 TVDI 基准 | `registry.py` AWEI_NSH、`new_indices.py` 双公式与 NDRE 红边、`templates.py` fit/set/get TVDI 基线、`/api/templates/{tid}/tvdi-baseline`；回归 `test_review_f06_awei_tvdi.py`(4)、`test_review_templates_all.py`(1：九模板×两传感器实际计算+导出) |
| F07 全链路与子项状态 | `flow._adapter_stats/patches/report` 子项状态与 partial、`mine_patches.py` 复核持久化、`flow_reports.attach_artifacts`；回归 `test_review_f07_flow_chain.py`(2) |
| F08 成果页出图/复垦/归档 | `app.py` `_resolve_map_rasters/_pick_flow_run/_compose_report_from_record/_collect_run_archive_items`、reporting 8 路由、复垦 evaluate/trend 全期次；前端 `v2-mt-*`/`v2-mr-*`；回归 `test_review_f08_reporting.py`(5) |
| 真实页面操作复验 | Playwright(Edge headless) 在隔离样包数据上点击复垦评价/趋势、单期图、对比图、缺图层提示、报告、GIS 打包、整批归档、列出归档：21 步全过、0 失败；证据 `docs/e2e/ui_real_page_20261215.json` + `docs/e2e/ui_shots_20261215/` |
| 页面复验发现并修复 | ① `/api/reporting/archive` 空清单报成功（444B 仅 manifest）→ 自动收集运行成果，空/不存在一律 400 且不残留 zip；② 失败后旧下载链接残留 → 执行前/失败清空；③ 恢复稳定性显示 `[object Object]` → 文本化；回归 `test_f08_archive_no_empty_success_and_collects_run_artifacts` 等 |
| 三期样包 | `tools/build_review_sample_pack.py` → `docs/e2e/sample_pack_20261215/`：234 文件全部可打开（0 失败）、24 项结果对应断言全过；运行 `run_20261215_165241_dd69`(2025-01 partial)/`6b26`(2025-02)/`3964`(2025-03)，确认版报告 `r_20261215_165241_3b65` |
| 测试批次 B1～B3 | F01～F08 专项 31 + 九模板 1 + 样包 1 = 33 用例通过、0 失败、0 跳过 |
| 测试批次 B4 | 真实页面操作 21 步通过、0 失败（不计入 pytest） |
| 测试批次 B5 全量 | **889 passed / 3 skipped / 0 failed**（较上轮 856 +33）；3 skipped 为 `tests/test_gf.py:35/72/127` 合成 GF 产品未生成/未注册（需 `tools/make_synth_gf.py` 并在隔离数据注册） |
| 未执行批次 B6～B9 | B6 两源真实在线下载（无授权账号/外网）；B7 真实 `data/` 迁移回退演练（保留给管理员在场执行）；B8 桌面 Office/GIS 人工打开（本机无桌面软件，已程序化打开 234 文件替代）；B9 E2E-13 性能签认（需固定测试机） |
| 交付材料 | `docs/变更清单-20261215.md`、`docs/用户与管理员手册-20261215.md`、`docs/接口与算法字典-20261215.md`、`docs/复验整改与复测报告-20261215.md`、三期样包、台账回填（原件备份于 `C:/Users/Administrator/Documents/Codex/2026-12-15/ok/outputs/备份-20261215-复验整改/`）；`E2E-验收登记-20261215.md` 已追加本轮复核 |
| 下一项编号 | **R-01 外验补做**：① 真实 `data/` 备份→迁移→回退演练；② 授权环境两源在线下载；③ 桌面 Office/GIS 打开样包 `04_exports/`；④ 实机 30 秒唤醒时间戳；⑤ SAM 目标机样例；⑥ E2E-13 性能签认；⑦ AC-19/DR-RET-03 制度签认 |

## 二轮整改批次（2026-12-16，V2.2 二轮整改，代码提交 5af4637）

| 项 | 内容 |
|---|---|
| 依据与范围 | 二轮核验报告与台账（N01~N05 + 报告第 3 节补正 + 队列/SAM）；完整报告 `docs/复验整改与复测报告-20261216.md`、变更 `docs/变更清单-20261216.md` |
| 基线副本复现 | `f44320b` 归档副本运行附件 `tests/test_acceptance_20261216.py`：5 failed（`baseline_failures.txt`）；修复后 5 passed |
| N01 基期选择 | `backend/flow.py` 严格筛更早/可比/带成果运行并按观测结束日取最近，无更早删测；四期乱序 01→03→04→02，2 月基期=2025-01 |
| N02 边界生效 | `backend/flow_config.py::resolve_boundary` 默认阻断未来边界，显式回溯才允许并写 clip 说明；四期边界 v1 非回溯 |
| N03 摘要校验 | `flow._sync_scene_assets` 核对旧摘要，不一致保留可信摘要标 stale，下载后 trust=True 才更新 |
| N04 替补策略 | `flow._replacement_policy/_adapter_download` 关闭仅主景、预算共享 `max_replace` |
| N05 图斑事件化 | `mine_patches.detect_changes` 事件编号+date+tracking_id+geometry_fingerprint；`merge_stored_reviews` 同证据才继承；页面显示出现日期与四态、修复确认面积对象显示 |
| 队列与 SAM | `batch.py::_worker_loop` 异常记录并把卡住批次标 failed（`test_batch_v14` 连续 3 次 10/10）；SAM 本机 `test_buildings_sam` 2/2，证据 `docs/e2e/round2_queue_sam_diagnosis.json`（目标机自检保留） |
| 受影响运行筛查 | `tools/audit_round2_20261216.py` → `docs/e2e/round2_affected_audit.json`：run_count=7、findings=0、pending=2（旧样包缺日期图斑 4561c9be32449a8a / 644bb906ce87d93f）；历史原件未清空/未批量重算 |
| 四期乱序样包 | `tools/build_round2_four_period_pack.py` → `docs/e2e/sample_pack_round2_20261216/`：306 文件全部可打开、15 项断言通过；2 月确认面积 24294.1035 m²，4 月图斑 pending 且 date=2025-04；整批归档 14 项含 TIF/GPKG/复垦 JSON/XLSX |
| 报告第 3 节补正 | `app._compose_report_from_record`：批次号、确认版去“待复核”、清单去重、参数可读、复核意见；确认版 `r_20261216_104038_31c2` |
| 页面复验 | `tools/verify_round2_ui.py` → `docs/e2e/ui_real_page_round2_20261216.json`（32 步全过，0 异常请求）+ 11 张截图；修复页面提取接口 CRS 序列化 500、状态文案与确认面积显示 |
| 测试批次 | 原批次（二轮核验）806 例 803 passed / 2 failed / 1 skipped；上轮 2026-12-15 889 passed / 3 skipped / 0 failed；本轮新批次 **906 passed / 3 skipped / 0 failed**（新增 17 用例：核心 5 + 正向 9 + 样包/序列化/报告 3）；`docs/e2e/round2_pytest_batches.json` |
| 台账回填 | `docs/RS-System-交付核验台账-已回填-20261216.xlsx`：保留原填报/独立意见，首页追加 N01~N05 整改列与批次行，六表 220 行逐行追加交付版本/代码/证据/残留列 |
| 未实测/受阻（不标通过） | 两源真实在线下载、桌面 Office/GIS 人工打开、真实 `data/` 迁移回退、实机调度唤醒/性能签认、目标机 SAM 自检、旧样包 2 个缺日期图斑人工核对、未逐项签认条款 |
| 下一项编号 | **R2-01 独立复验确认**（N01~N05 与报告第 3 节补正）；随后 R-01 外部环境外验 |

## 三轮整改批次（2026-12-16，V2.2 独立复验 V01~V07，代码提交 f45bed3）

| 项 | 内容 |
|---|---|
| 依据与范围 | V2.2 独立复验交接包（报告、台账首页 V01~V07、新增七例 `tests/test_v22_extra.py` 原样纳入、未改断言）；完整报告 `docs/复验整改与复测报告-20261216-三轮V系列.md`、变更 `docs/变更清单-20261216-三轮V系列.md` |
| 基线复现 | 隔离副本 `79fe020` 归档 + 原样 `tests/test_v22_extra.py`：**7 failed in 6.88s**（交接包原始 4.90s）；日志 `docs/e2e/round3_pytest_baseline.txt` |
| V01 基期批准状态 | `backend/flow.py::_run_approved` 以 `flow_reports` confirmed 状态与 run 归属判定批准版；`test_v22_approved_run` 通过 |
| V02 跨步骤替补去重 | `backend/flow.py::_mark_candidates_consumed/_adapter_download` 回写 alternatives/product/replaced/replace_count 并续计预算；`test_v22_retry_across_steps` 通过 |
| V03 下载后必要波段检查 | `backend/flow.py::_check_scene_bands/_ensure_product_assets` 缺波段 `ok=False` + `missing_bands/unreadable_bands`，不置 `trust=True`；`test_v22_missing_band_after_download` 通过 |
| V04 历史下载版本绑定 | `backend/flow.py::_adapter_report` 链接与 indices 行带 `run_id`；`test_v22_report_link` 通过；页面两版下载摘要各匹配本版（SHA-256 不同） |
| V05 缺失版本错误 | `backend/app.py::_result_key_dir` 指定 `run_id` 严格查找、不存在 404 不回退；`test_v22_missing_version` 通过 |
| V06 复垦项目号/分区映射 | `backend/flow.py::_adapter_stats`、`backend/app.py::api_v15_reclamation`（`zone_mapping`）、`backend/mine_reclamation.py::compute_indicators`；样包复垦 JSON project/parcel/zone 一致；`test_v22_project_id` 通过 |
| V07 整批归档含确认版 PDF | `backend/app.py::_augment_confirmed_report_items/api_reporting_archive`（`archive_mode=full_batch/selective`）；整批 zip 含 PDF/DOCX 且与导出件字节一致；`test_v22_pdf_in_batch` 通过 |
| 新增七例 | **7 passed in 6.42s**（无告警）；`docs/e2e/round3_pytest_fixed.txt` |
| 原五例+正向+样包+相关回归 | **53 passed in 33.11s**；`docs/e2e/round3_pytest_selected.txt` |
| 完整回归 | **910 passed / 6 skipped / 0 failed（201.18s）**；6 skipped = GF 合成夹具 3 + 副本无 SAM 权重 2 + WorldCover 无端到端 TIF 1；`docs/e2e/round3_pytest_full.txt`、`round3_pytest_batches.json` |
| 真实页面两版下载核对 | `tools/verify_round3_ui.py` → `docs/e2e/ui_real_page_round3_20261216.json`（10 步全过、0 失败）：v1 `r_20261216_113356_d001` / `run_20261216_113354_beb6`（1598B，SHA-256 `7abfb230…6466`，FVC 均值 0.918）；v2 `r_20261216_113459_820c` / `run_20261216_113458_2615`（1575B，SHA-256 `161fea2c…123e6`，FVC 均值 0.9792）；不存在 run_id 返回 404 |
| 四期样包重建 | `docs/e2e/sample_pack_round3_20261216/`：308 文件全部可打开、18 项断言全过（含 `archive_confirmed_pdf_matches_export`/`archive_confirmed_docx_matches_export`/`archive_reclamation_json_matches_export`/`archive_mode=full_batch`）；二轮样包原件保留未动 |
| 生产只读排查 | `tools/audit_round3_20261216.py` → `docs/e2e/round3_prod_audit.json`：生产 `data/` 无 flow_runs.json / report_versions.json / 整批归档 zip → findings=0、pending_verification=3；8 场景波段可读；18 条 history out_dir 无缺失；未改动任何生产文件/历史、未批量重算 |
| 台账回填 | `tools/backfill_round3_ledger.py` → `docs/RS-System-V2.2独立复验台账-已回填-20261216.xlsx`：既有单元格 0 改动；sheet1 追加 G~L（V01~V07）、sheet2 追加 J~M 与第 11~15 行记录、sheet3 追加说明、sheet4~9 追加 2 列（命中 21 行：开发任务 12/整改复验 2/综合验收 7）；原件备份 `_review_work/round3/backup/` |
| 未实测/受阻（不标通过） | 两源真实在线下载、桌面 Office/GIS 人工打开、真实 `data/` 迁移回退、实机调度唤醒/性能签认、目标机 SAM 自检、旧样包 2 个缺日期图斑人工核对、未逐项签认条款、生产首次运行/报告/归档后的复查 |
| 下一项编号 | **R3-01 独立复验确认**（V01~V07）；随后 R-01 外部环境外验补做 |

## 四轮 R3 整改批次（2026-12-16，V2.2 三轮验收后整改 R3-01~R3-04，代码提交 3886d04）

| 项 | 内容 |
|---|---|
| 依据与范围 | 三轮验收与整改交接包（结论、整改指令、新增四项实测日志、回归分组记录、附件 `tests/test_r3_business.py` 原样纳入未改断言）；完整报告 `docs/复验整改与复测报告-20261216-四轮R3系列.md`、变更 `docs/变更清单-20261216-四轮R3系列.md` |
| 基线复现 | 隔离副本 `2720773` 归档 + 原样 `tests/test_r3_business.py`：**3 failed, 1 passed in 2.32s**（交接包原始 3 failed/1 passed）；日志 `docs/e2e/round4_pytest_baseline.txt` |
| R3-02 精确取件 | `backend/app.py::_load_run_manifest/_resolve_manifest_artifact/_normalize_result_kind/_legacy_result_path`、`api_download_result/api_result_image/api_result_file`：按不可变清单精确取主指数/分类/预览并校验 SHA-256；缺主文件 410 不替代、摘要失配 409、清单无此图层 410、不存在版本 404；`flow._adapter_report` 输出三类 `download_urls`；`test_r3_missing_primary` 及两版/缺件/失配/不存在版本补测通过 |
| R3-01 像元校验 | `backend/flow.py::_verify_band_pixels/_check_scene_bands_detail/_cache_band_record/_ensure_product_assets`：1024 分块读像元，首次下载/补齐/缓存首次登记均校验；仅 trust+pixel_verified 写可信摘要，损坏标 stale 阻断重取；正常缓存复用不重复读；`test_r3_truncated_pixel_block` 通过；实测 `docs/e2e/round4_r3_pixel_check.json`（all_ok=true，1200×1200 4 块、截尾 4096 报错、损坏不写可信摘要、重取恢复） |
| R3-03 范围三模式 | `backend/app.py::api_v15_reclamation` 显式 zone/explicit_geometry/full_extent；不匹配 404、跨项目 409、缺范围/几何无效/与分区不一致/零重叠 400；`backend/mine_reclamation.py::compute_indicators` 输出 scope/scope_mode；`test_r3_unmatched_zone` 与补测（跨项目、带孔、空区、显式 full、导出字段）通过 |
| R3-04 页面两版下载 | `frontend/index.html#v2-r-detail`、`frontend/v2.js::reportDetail`：原生按钮每指数原始/分类/预览；真实浏览器（`tools/verify_round4_ui.py`，8901 端口）8 步全过：v1 `r_20261216_122524_b7a1`/`run_20261216_122524_0774`（1598B，SHA-256 `7abfb230…6466`，均值 0.918）、v2 `r_20261216_122800_ab2b`/`run_20261216_122759_2680`（1575B，SHA-256 `161fea2c…123e6`，均值 0.9792）；`docs/e2e/ui_real_page_round4_20261216.json`、`docs/e2e/round4_ui_evidence/` |
| 新增四例与补测 | 新增四例 **4 passed in 2.02s**；补测 `tests/test_round4_extra.py` 5 例 + 新增四例 **9 passed in 3.12s**；`docs/e2e/round4_pytest_new_batch.txt`、`round4_pytest_extra.txt` |
| 选定回归 | V01~V07+原五例+正向+样包+相关 14 文件 **95 passed, 2 warnings in 33.28s**；`docs/e2e/round4_pytest_selected.txt` |
| 完整回归 | **919 passed / 6 skipped / 0 failed（178.53s）**；6 skipped=GF 合成夹具 3+副本无 SAM 权重 2+WorldCover 无端到端 TIF 1；`docs/e2e/round4_pytest_full.txt`、`round4_pytest_batches.json` |
| 四期样包重建与独立复算 | `docs/e2e/sample_pack_round4_20261216/`：306 文件全部可打开、0 失配、18 项断言全过；`tools/verify_round4_sample_pack.py` → `docs/e2e/round4_sample_pack_check.json`（ok=true）：NDVI/FVC/BSI 四期独立复算与分区表/期望一致（FVC 0.244792/0.489583/0.734375/0.917969）；导出 17 项；确认版报告 `r_20261216_122524_b7a1`（PDF 113203B SHA-256 `98562700…7482`、DOCX 3836B SHA-256 `9582954e…22d1cf`）；整批归档 `full_batch` 字节一致；历史样包原件保留未动 |
| 外部样例 | `docs/e2e/external_samples/`：Sentinel CDSE / Landsat M2M 元数据检索各 3 条（未实际下载）；WorldCover v200 tile N39E114 真实 `/vsicurl` 取样 2.69s、缓存命中 0.001s；SAM 本机合成样例 2 栋（800/576 m²，NDVI≈0.031），本机 `tests/test_buildings_sam.py` 2 passed in 12.76s |
| 台账回填 | `tools/backfill_round4_ledger.py` → `docs/RS-System-V2.2独立复验台账-已回填-20261216-四轮R3.xlsx`：既有单元格 0 改动；sheet1 追加 M~P（7 行）、sheet2 追加 N~Q 与第 16~23 行（8 行记录）、sheet3 追加第 10 行、sheet4~9 追加 2 列（命中 13 行：开发任务 7/整改复验 2/综合验收 4）；底稿备份 `_review_work/round4/backup/` |
| 未实测/受阻（不标通过） | 两源真实在线下载闭环（仅元数据检索）、真实 `data/` 迁移回退、桌面 Office/GIS 人工打开、实机调度唤醒与 E2E-13 性能签认、目标机 SAM 依赖自检、管理/制度签认、旧样包 2 个缺日期图斑人工核对、生产数据无历史运行/报告/归档样本可核、未逐项人工签认 |
| 下一项编号 | **R4-01 独立复验确认**（R3-01~R3-04 及本轮回归/样包/页面证据）；随后外部环境外验补做 |

## 五轮 R4-02 整改批次（2026-12-16，V2.2 四轮核验后整改，代码提交 ad213fb）

| 项 | 内容 |
|---|---|
| 依据与范围 | 交接包《RS-System-四轮独立核验与下一步计划》《WorkBuddy-R4-02复垦范围整改指令》《新增三例实测日志》《项目回归分组记录》《四期复算-期间-指标-栅格均值-分区表均值》；附件 `tests/test_r4_scope.py` 原样纳入（SHA-256 `24331186…e29b`，未改断言）；完整报告 `docs/复验整改与复测报告-20261216-五轮R4-02范围坐标系.md`、变更 `docs/变更清单-20261216-五轮R4-02范围坐标系.md` |
| 基线复现 | 交接包原始 3 failed in 1.17s；隔离副本（`3886d04` 归档 + 原样测试）**3 failed in 2.01s**；`docs/e2e/round5_pytest_handoff_3failed.txt`、`round5_pytest_baseline.txt` |
| R4-02-A 复垦评价坐标系统一 | `backend/app.py::_project_geom_to_grid/_crs_text/_same_crs/_geom_declared_crs/api_v15_reclamation`：分区几何（WGS84）/显式 GeoJSON（`geometry_crs` 优先，默认 WGS84）/对照区几何统一 `pyproj` 投影到主影像 `prof0` CRS；同口径完成原始校验→投影→一致性比较→栅格化预检→指标掩膜→对照区掩膜→导出/头/日志；对照区影像跨 CRS `rasterio.warp.reproject`；缺 CRS/无法识别/地理坐标越界/对照区空区 400 带提示；`flow._adapter_stats` 复垦分区同步投影并写 `scope`；页面增 `#v2-mr-geo-crs`、`#v2-mr-control-crs`；测试 EPSG:32650 左半 128 像元、增量 0，带孔 124，对照区相对恢复≈0 |
| R4-02-B 分区缺参阻断与旧版可追踪 | `api_v15_reclamation`：`scope=zone` 强制 `project_id`+`zone_id`（缺则 400 不输出指标）；无效分区 404、跨项目 409；`scope=geometry` 无几何 400；非法 scope 400；显式 `scope=full` 才全图；旧版无 scope 请求按结果标 `legacy_unscoped`/`legacy_inferred`，`scope.compat_source/legacy_inferred/requested_scope`、响应头 `X-RS-Scope-Source`、日志 `reclamation scope:` 可区分；`frontend/v2.js::reclamationBody` 分区模式缺参直接抛错不发请求并始终显式提交 scope/project_id/zone_id |
| 新增三例与补测 | 新增三例 **3 passed in 1.92s**；补测 `tests/test_round5_extra.py` 4 函数 + 新增三例 **7 passed in 4.28s**；`docs/e2e/round5_pytest_fixed.txt`、`round5_pytest_extra.txt` |
| 选定回归 | V01~V07+原五例+正向+样包+相关 14 文件 **95 passed, 2 warnings in 32.21s**；`docs/e2e/round5_pytest_selected.txt` |
| 完整回归 | **926 passed / 6 skipped / 0 failed（187.55s）**；6 skipped=GF 合成夹具 3+副本无 SAM 权重 2+WorldCover 无端到端 TIF 1；`docs/e2e/round5_pytest_full.txt`、`round5_pytest_batches.json`；交接包独立核验环境 1 failed/837 passed/1 skipped（SAM 动态库加载失败、WorldCover 无 TIF）单列不替代 |
| 独立复算与掩膜图 | `tools/verify_round5_scope.py` → `docs/e2e/round5_scope_check.json`（all_ok=true）：EPSG:32650（`from_origin(500000,4420000,10,10)`）左半分区/显式几何=128 像元（面积 12800m²=交集、128px）、FVC 0→0 增量 0；带孔 124 像元/12400m²；对照区 128 像元相对恢复 0；空区 400、缺参 400、显式全区 200/−14.0625；掩膜图 `round5_scope_mask_{geometry,zone,hole}.png`（浅绿范围/深灰区外） |
| 真实页面操作 | `tools/verify_round5_ui.py`（Edge headless，8902，隔离状态 `uishow_r5`）→ `docs/e2e/ui_real_page_round5_20261216.json`（ok=True steps=6 fail=0）：缺项目/缺分区页面阻断 0 请求；正常分区（`Zb3e58e0d90`）请求体显式 `scope=zone`、`mask_pixels=256`、增量 68.75；明确全区请求体仅 `scope=full`、`full_extent/explicit`；截图 `docs/e2e/round5_ui_evidence/01~04*.png` |
| 四期样包重建与独立复算 | `docs/e2e/sample_pack_round5_20261216/`：306 文件、0 失配、18 项断言全过（历史样包未覆盖）；`tools/verify_round5_sample_pack.py` → `docs/e2e/round5_sample_pack_check.json`（ok=true）：四期 NDVI/FVC/BSI 均值一致（FVC 0.244792/0.489583/0.734375/0.917969）；复垦导出 `scope/zone_mapping/control_scope` 全字段，独立复算 mask 256=256、mask_area_m2=97176.4141、FVC 增量 67.3177、`compat_source=legacy_inferred` |
| 历史只读筛查 | `tools/audit_round5_scope_history.py` → `docs/e2e/round5_scope_audit.json`：生产 `data/`（projects 1、zones 0、scenes 8、history 18 无复垦、tasks 32 无复垦、无 flow_runs/reports）无历史复垦批次；4 个历史样包只读列出（无重算；均 EPSG:4326、独立栅格化 256=分母 256；导出 JSON SHA-256 前后一致） |
| 台账回填 | `tools/backfill_round5_ledger.py` → `docs/RS-System-V2.2独立复验台账-已回填-20261216-五轮R4-02.xlsx`：既有单元格 0 改动；sheet1 追加 Q~T（7 行）、sheet2 追加 R~U 与第 24~29 行（6 行记录）、sheet3 第 11 行、sheet4~9 追加 2 列（命中 4 行：开发任务 2/综合验收 2）；底稿备份 `_review_work/round5/backup/` |
| 未实测/受阻（不标通过） | R4-03 两源授权下载与端到端（需有效 CDSE/Landsat 凭据+外网+可移交矿区与多期数据）；R4-04 目标机 SAM 动态库排查（VC++ 2015-2022/torch-CUDA/PATH/权重）、WorldCover 结果 TIF、脱敏旧数据迁移回退、调度唤醒/长稳/性能签认；R4-05 桌面 Office/GIS 人工打开、旧样包 2 个缺日期图斑、制度/留存/许可签认、生产首次运行核对、220 行逐项签认、授权环境版本同步 |
| 下一项编号 | **R5-01 独立复验确认（R4-02）**；随后 R4-03 / R4-04 / R4-05 外验 |

## 六轮 R4-02 收尾批次（2026-12-16，V2.2 五轮核验后收尾，代码提交 8b5fd56）

| 项 | 内容 |
|---|---|
| 依据与范围 | 交接包《RS-System-第五轮复验与后续任务包》与附件 `tests/test_r5_accept.py`（原样纳入隔离副本，SHA-256 `0b6d472f…e6e0`，未改断言）；保留五轮坐标转换逻辑与原始验收记录；完整报告 `docs/复验整改与复测报告-20261216-六轮R4-02收尾.md`、变更 `docs/变更清单-20261216-六轮R4-02收尾.md` |
| 基线复现 | 隔离副本（`3d2bf6f` 归档 + 原样附件）**1 failed, 1 passed in 2.00s**（`zone_id` 省略且 `parcel_id` 填已有分区号时返回 200，`assert 200 == 400`；第二例仅打印参数对照）；`docs/e2e/round6_pytest_baseline.txt` |
| 收尾-1 显式 scope=zone 严格缺参 | `backend/app.py::api_v15_reclamation`：`project_id` 与 `zone_id` 独立校验，缺任一 → 400 且不输出指标（`parcel_id` 即使等于已有分区号也不代填）；同时带显式几何 400；旧版无 `scope` 仅带兼容标识时处理：带 project 无 zone → 400，带 project+zone → `zone/legacy_inferred`，无范围无 project → `full_extent_legacy/legacy_unscoped`，`X-RS-Scope-Source` 与日志可追踪；`frontend/v2.js::reclamationBody()` 删除 `zoneId \|\| parcelId`，缺参页面抛错不发请求 |
| 收尾-2 参数快照贯通与跨端一致性 | 新增 `backend/params_snapshot.py`（schema `rs-system-params-snapshot-v1`、版本 `ps-`+内容 SHA-1 前 12、fixed/percentile/auto 标签、`resolved_endmembers` 逐期端元+`fvc-em-` 版本、source 六类）；`api_v15_reclamation` 支持请求 `params`/`options.params` 覆盖与 `save_project_params`，响应/头/日志/`zone_mapping.params_version` 全带快照；`ndvi_fvc.run_fvc` 非落盘回传 `_extra`；`reporting.py` 增加 `summarize_reclamation`/`normalize_report_for_write`/`archive_batch` 虚拟文件；报告导出与归档写快照及 `params_version`，ZIP 增 `参数快照_<ver>.json`、`复垦评价_<ver>.json`；`flow.py::_adapter_stats/_adapter_report` 带快照（`flow_run`）；页面端元选择/保存/报告/归档控件与展示；数值由 NDVI 与端元动态计算：固定 0.05/0.85 → 67.3177、自动 P5/P98 → 68.75，换端元版本与数值随动（非硬编码） |
| 收尾-3 flow_runs 原子替换与原始错误保留 | `backend/flow.py`：唯一临时名+`flush`+`fsync`；`_replace_file` 注入点 + `RS_FLOW_RUNS_REPLACE_RETRIES`（默认 12，指数退避封顶 0.5s）；每次失败/最终失败日志保留原始错误类型/消息/winerror/tmp/目标；最终 `raise` 原始异常对象并 `add_note`，`finally` 清理 tmp；`_load_unlocked(strict=False)` 读失败保留原始错误日志不静默覆盖，`_write_run` 用 `strict=True` |
| 附件与补测 | 修复后附件 **2 passed in 1.89s**（400/None、68.75、68.75、67.3177）；新增 `tests/test_round6_extra.py` 5 函数（严格缺参独立校验、固定/自动快照与保存、同版本跨端、flow_runs 注入失败保留原始错误、页面控件无代填）；附件+补测 **7 passed in 3.35s**；`docs/e2e/round6_pytest_accept.txt`、`round6_pytest_extra.txt` |
| 102 例与完整回归 | 102 例 **102 passed, 2 warnings in 65.05s**（`round6_pytest_102.txt`）；完整回归 **933 passed / 6 skipped / 0 failed（228.17s）**，较五轮 926 +7；6 skipped=GF 合成夹具 3+副本无 SAM 权重 2+WorldCover 无端到端 TIF 1；`round6_pytest_full.txt`、`round6_pytest_batches.json` |
| 样包重建与独立复算 | `docs/e2e/sample_pack_round6_20261216/`（313 文件、0 失配、313/313 可打开，历史样包未覆盖）；`tools/verify_round6_sample_pack.py` → `docs/e2e/round6_sample_pack_check.json`（ok=true）：显式 `scope=zone/explicit`；mask 256=256、area 97176.4141；固定端元独立重算 FVC 0.244792→0.917969 增量 67.3177 与导出一致；快照 `ps-47ecf9439e58` fixed/project、逐期 `fvc-em-42b8c3b5`；主/复垦报告 Word·PDF 文本含版本/方法/数值；归档 18 条目 `meta.params_version` 一致、快照与导出相同、复垦 docx/pdf 字节一致 |
| 真实页面操作 | `tools/verify_round6_ui.py`（Edge headless，8903，隔离状态 `uishow_r6`）→ `docs/e2e/ui_real_page_round6_20261216.json`（ok=True steps=11 fail=0）：缺项目/缺分区阻断 0 评价请求（地块号填已有分区号亦阻断）；项目快照固定 67.3177；切自动 68.75；显式固定回同版本；保存后刷新沿用；复垦报告 Word/PDF 与归档 ZIP 版本一致；截图 `round6_ui_evidence/01~10*.png` |
| R4-03 真实两源下载与缓存复用 | `docs/e2e/round6_external_download.json`：授权环境真实下载 Sentinel-2 L2A CDSE 3 景（`sentinel_s2a_20250414` 95.3s/599,144,922B、`sentinel_s2b_20250407` 127.8s/608,435,619B、`sentinel_s2c_20250323` 77.5s/588,315,937B，各 7 JP2）+ Landsat-8 L2SP USGS M2M 1 景（`LC08_L2SP_127033_20250423_20250429_02_T1` 144.9s/24 文件）；隔离目录 `_review_work/round6/ext/`，45 文件 SHA-256，凭据只记布尔；`cache_reuse_result.json`：4 景 29 条资产入缓存、计划 cached=6/missing=0/need_download=0、`cache_verify` 全 ok，重复下载 S2A 8.4s、Landsat 3.42s（按大小跳过完整文件/整包） |
| 单源多期实测 | `docs/e2e/round6_external_multi_period.json`：真实 Sentinel-2 `2025-03-23`→`2025-04-14`，项目 `Pd55d07791b` 分区 `Z67d56292dc`（EPSG:32649，9705 像元=970,500 m²）：NDVI 0.143742→0.151537、FVC 0.117184→0.127035、BSI 0.198848→0.211545；复垦显式 `scope=zone`、`params_version=ps-47ecf9439e58`、fixed、`fvc_increment=+0.9851 百分点`、植被恢复 1900 m²、二次退化 100 m²、裸土减少 0 m²；报告确认/导出/复垦报告/归档 ZIP 9 条目版本一致；对照 `2025-04-07`→`2025-04-14` `fvc_increment=-2.4219 百分点`；变化图斑规则摘要候选 1121/1581/1078 去噪后全过滤，`after_filter=0`、`patches=[]`（如实登记，未宣称图斑验收）；观察项 `jobs.INDEX_BANDS` 未单列 `bsi`（资产计划以 rsei/evi 并集覆盖，未改产品代码） |
| 台账回填 | `tools/backfill_round6_ledger.py` → `docs/RS-System-V2.2独立复验台账-已回填-20261216-六轮R4-02收尾.xlsx`：既有单元格 0 改动；sheet1 追加 4 列（7 行）、sheet2 追加 4 列与第 30~35 行（6 行记录）、sheet3 第 12 行、sheet4~9 追加 2 列（命中 开发任务 2 / 综合验收 2）；底稿备份 `_review_work/round6/backup/` |
| 未实测/受阻（不标通过） | Landsat 多期配对、真实矿区≥3 期/对照区/保留图斑产出；R5-01 独立复验确认；R4-04 目标机 SAM 动态库排查、WorldCover 结果 TIF、脱敏旧数据迁移回退、调度唤醒/长稳/性能签认；R4-05 桌面 Office/GIS 人工打开、旧样包 2 个缺日期图斑、制度/留存/许可签认、生产首次运行核对、220 行逐项签认 |
| 下一项编号 | **R5-01 独立复验确认（R4-02 收尾）**；随后 R4-03 多期与 R4-04 / R4-05 外验 |

## 七轮 R5-02 收尾与 R4-03 真实多期批次（2026-12-16，V2.2 六轮核验后收尾，代码提交 e780936）

| 项 | 内容 |
|---|---|
| 依据与范围 | 交接包《RS-System-第六轮复验与第七轮整改包》与附件 `tests/test_r5_bsi_plan.py`（原样纳入，SHA-256 `d67d122b…697e4`，未改断言）；完整报告 `docs/复验整改与复测报告-20261216-七轮R5-02收尾与R4-03实测.md`、变更 `docs/变更清单-20261216-七轮R5-02收尾与R4-03实测.md`；保留六轮坐标转换、严格缺参、参数快照与 flow_runs 原子写入逻辑 |
| 基线复现 | 隔离副本（`06cc4c1` 归档 + 原样附件，全新独占可写临时目录）**4 failed in 0.57s**（BSI 必要波段仅 `['scl']`/`['qa']`、合并 NDVI+FVC+BSI 仅 `['red','nir','scl']`/`['red','nir','qa']`，blue/swir1 全缺）；`docs/e2e/round7_pytest_baseline.txt` |
| R5-02 下载依赖唯一来源 | `backend/downloader/jobs.py`：`INDEX_BANDS` 由 `registry.ORDER`+`registry.needs_for` 生成，新增 `_bands_for_index()`（映射表 → `registry.search_entry` 别名归一化），`required_bands`/`needs_red_edge` 统一走该解析；BSI = blue/red/nir/swir1；合并计算 = red/nir/blue/swir1（共享不重复）；**不依赖额外勾选 RSEI/EVI**；修复后原样 **4 passed in 0.29s**（`round7_pytest_accept.txt`） |
| 同类缺项清查 | `tools/audit_round7_dependencies.py` → `docs/e2e/round7_dependency_audit.json`：注册表 22 项基线仅登记 8 项、**16 项缺失或映射错误**（未登记 13 项 + NDWI 缺 swir1 + RSEI 缺 blue/swir2 + BSI 全缺）；**受影响模板 7 个**；修复后 `fixed_all_match_registry=true`、`templates_fixed_all_consistent=true` |
| 真实流程缺陷修复 | ① `jobs.py` DownloadJob Landsat 分支参数顺序错位（`product_name` 与 `update` 对调 → `AttributeError: 'function' object has no attribute 'strip'`）；② `landsat.py` 残缺目录误判跳过（改为 blue/green/red/nir/swir1/swir2/st/qa 齐全才跳过）；③ `selection.py` Landsat QA_PIXEL 位定义（Clear bit6 误判云影 → 晴空 21824 有效率 0%、云影 100%，改为 LSDS-1330 bit0..5）；④ `flow.py::_reproject_zones_to_profile` 分区几何投影到成果 CRS（WGS84 直接栅格化 UTM → 掩膜 0 像元、统计与图斑全空） |
| 两源缺波段补齐实测 | `round7/ext/run_bsi_replenish.py` → `bsi_replenish_result.json`（ok=true）：真实 S2 与 L8 文件副本删除 blue/swir1 → 计划缺 `['blue','swir1']` → 各只补 2 文件（160,203,273 B / 181,483,201 B）→ 像元校验 ok → 缓存可信 → 二次复用 requests=0（3.29s/3.42s）→ BSI 出图有效像元 38137/4245；原始影像 SHA-256 未变 |
| 附件与补测 | `tests/test_r5_bsi_plan.py`（原样）+ `tests/test_round7_extra.py`（6 函数：注册表一致性与全模板、空/部分/完整/损坏四态、全模板计划、DownloadJob 参数序、QA 位定义、分区投影）**9 passed in 0.32s**（`round7_pytest_extra.txt`） |
| 回归 | 原 109 项 **109 passed, 2 warnings in 68.67s**（`round7_pytest_109.txt`）；完整回归 **945 passed / 3 skipped / 0 failed（263.70s）**，较六轮 933 +12；3 skipped = `tests/test_gf.py` 合成 GF 夹具未生成 ×3（`round7_pytest_full.txt`） |
| R4-03 真实多期 | 平朔安太堡 Sentinel-2 三期（2025-04-14/06-10/10-28，真实下载）分区 NDVI 0.137412/0.322889/0.235361、FVC 0.110877/0.341456/0.233347、BSI 0.205541/0.082939/0.181402；Landsat 同区域两期（2025-04-07 新增 + 2025-04-23）增量 NDVI +0.016506 / FVC +0.020633 / BSI −0.022541（对照区 +0.005137/+0.006414/−0.011374）；固定边界/采场分区/对照区/固定端元 0.05-0.85/云掩膜 dilate=1；默认阈值未调低；证据 `docs/e2e/round7_external_multi_period.json`、`round7_external_download.json` |
| 图斑正例与对照 | 采场分区新增采掘 7 + 新增排土 1（图斑带 date=2025-10-28、前后两期与证据）；扰动类规则在对照区为 0；对照区另有 121 个「复垦恢复」图斑（跨物候期植被回升），**如实登记未达严格 0 图斑**，建议同期对比或由验收人确认判读标准 |
| 复垦评价与报告 | 显式 `scope=zone` 评价 → 200（`params_version=ps-a978001bdbd4`、`fvc_method=fixed`、indicators 七项、control_scope、trend）；报告确认与导出 → `监测报告_平朔_确认版.docx/.pdf`，文本核对含末期期次/三指数/图斑/项目名/运行号 |
| 旧样包只读追溯 | `docs/e2e/round7_old_patch_trace.json`：缺日期仅第一轮样包 2 处（`4561c9be32449a8a` 2025-03、`644bb906ce87d93f` 2025-02，同质心同面积 24294.1035 m²），第二轮起均带 date，历史样包未修改，人工核对待验收人；样包清单复核 `round7_sample_pack_manifest.json` |
| 台账回填 | `tools/backfill_round7_ledger.py`（底稿六轮台账，备份 `_review_work/round7/backup/`）→ `docs/RS-System-V2.2独立复验台账-已回填-20261216-七轮R5-02收尾与R4-03实测.xlsx`：既有单元格 **0 改动**；sheet1 末尾 4 列（7 行）、sheet2 末尾 4 列 + 第 36~41 行（6 行）、sheet3 第 13 行、sheet4~9 各 2 列（命中 开发任务 8 / 综合验收 5 / 模板验收 1） |
| 未实测/受阻（不标通过） | R5-01 与 R4-02 正式签认；R4-03 人工判读/现场外验；R4-04 目标机 SAM 动态库、WorldCover TIF、脱敏迁移回退、调度唤醒/长稳/性能（**阈值与窗口未确认**）；R4-05 桌面 Office/GIS 人工打开、制度/留存/许可签认、生产首运核对、220 行逐项签认、授权环境版本同步；GitHub 推送 403（本地提交保留，未强推） |
| 下一项编号 | **R5-03 独立复验确认（R5-02 与模板缺项）**；随后 **R4-04 目标机外验**、**R4-05 桌面与制度签认** |
