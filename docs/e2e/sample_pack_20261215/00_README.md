# 三期样包打开与一致性校验记录

- 生成时间：2026-12-15 16:52:44
- 项目：复验样包矿（Pe76d049efd），分区：一号采坑（Zd43a1cea75）
- 期次：2025-01、2025-02、2025-03
- 运行编号：
  - 2025-01：`run_20261215_165241_dd69`（partial）
  - 2025-02：`run_20261215_165241_6b26`（success）
  - 2025-03：`run_20261215_165241_3964`（success）

## 逐文件打开

- 文件总数 234，可打开 234，失败 0

| 类型 | 总数 | 可打开 |
|---|---|---|
| .clr | 18 | 18 |
| .csv | 8 | 8 |
| .docx | 2 | 2 |
| .gpkg | 3 | 3 |
| .json | 53 | 53 |
| .lyrx | 18 | 18 |
| .pdf | 6 | 6 |
| .png | 40 | 40 |
| .qml | 18 | 18 |
| .tif | 64 | 64 |
| .zip | 4 | 4 |

## 结果对应关系

| 校验项 | 结果 | 预期 | 实际 |
|---|---|---|---|
| 2025-01_process_results | 通过 | "3 个指数" | 3 |
| 2025-02_process_results | 通过 | "3 个指数" | 3 |
| 2025-03_process_results | 通过 | "3 个指数" | 3 |
| indices_version_dirs_exist | 通过 | true | true |
| independent_version_dirs_per_period | 通过 | "每期 3 个独立版本目录" | {"2025-01": 3, "2025-02": 3, "2025-03": 3} |
| fvc_mean_increases_with_recovery | 通过 | "P1 < P2 < P3" | {"2025-01": 0.2447916567325592, "2025-02": 0.4895833134651184, "2025-03": 0.7343749701976776} |
| zone_stats_csv_matches_json | 通过 | {"json_records": 3} | {"csv_rows": 3} |
| zone_stats_zone_id_present | 通过 | "Zd43a1cea75" | "Zd43a1cea75" |
| patches_count_matches_rule_substatus | 通过 | {"count": 1, "sub_sum": 1} | 1 |
| patches_csv_matches_json | 通过 | 1 | 1 |
| patches_gpkg_matches_json | 通过 | 1 | 1 |
| patches_previous_run_linked | 通过 | "run_20261215_165241_6b26" | "run_20261215_165241_6b26" |
| reclamation_fvc_increment | 通过 | ">0" | 48.9583 |
| reclamation_control_used | 通过 | "control_mean/ratio 非空" | {"control_mean": 0.979167, "ratio": 0.75, "ratio_reason": null} |
| reclamation_series_stability | 通过 | 3 | {"valid_observations": 3, "total_periods": 3, "meet_sequence": [false, true, true]} |
| reclamation_trend_three_points | 通过 | "3 期且单调不减" | [0.244792, 0.489583, 0.734375] |
| reclamation_trend_table_and_map | 通过 | "stats_table/change_grade_map 非空" | {"table": 7, "map": 16} |
| report_docx_contains_project_and_period | 通过 | "含矿名/监测报告/期间" | {"chars": 4673} |
| report_confirmed_and_artifacts | 通过 | "confirmed + artifacts.docx/pdf" | {"status": "confirmed", "artifacts": ["docx", "pdf"]} |
| map_single_links_and_run | 通过 | {"run": "run_20261215_165241_3964", "periods": ["2025-03"]} | {"run_ids": ["run_20261215_165241_3964"], "periods": ["2025-03"]} |
| map_compare_two_runs | 通过 | "两期运行与期间" | {"run_ids": ["run_20261215_165241_dd69", "run_20261215_165241_3964"], "periods": ["2025-01", "2025-03"]} |
| gis_bundle_contains_tif_and_manifest | 通过 | true | {"entries": 6} |
| archive_contains_report_maps_stats | 通过 | "4 类目录齐全" | ["10监测报告/复验样包矿 · 2025-03 监测报告（confirmed v1）_r_20261215_165241_3b65.docx", "10监测报告/复验样包矿 · 2025-03 监测报告（confirmed v1）_r_20261215_165241_3b65.pdf", "08专题地图/复验样包 NDVI 单期图_2025-03.png", "08专题地图/复验样包 NDVI  |
| archive_manifest_matches_project_period | 通过 | {"project": "Pe76d049efd", "period": "2025-03"} | {"project": "Pe76d049efd", "period": "2025-03"} |

## 关键交付件

- report_docx：`04_exports/监测报告_2025-03_确认版.docx`（3517 字节）
- report_pdf：`04_exports/监测报告_2025-03_确认版.pdf`（109025 字节）
- map_single_png：`04_exports/专题图_NDVI_2025-03.png`（197208 字节）
- map_single_pdf：`04_exports/专题图_NDVI_2025-03.pdf`（45859 字节）
- map_compare_png：`04_exports/对比图_NDVI_2025-01_2025-03.png`（267390 字节）
- map_compare_pdf：`04_exports/对比图_NDVI_2025-01_2025-03.pdf`（47029 字节）
- gis_bundle：`04_exports/GIS成果包_2025-03.zip`（7043 字节）
- archive：`04_exports/归档包_2025-03.zip`（432803 字节）
- zone_stats_csv：`04_exports/分区统计_2025-03.csv`（1056 字节）
- zone_stats_json：`04_exports/分区统计_2025-03.json`（3602 字节）
- patches_json：`04_exports/变化图斑_2025-03.json`（5030 字节）
- patches_csv：`04_exports/变化图斑_2025-03.csv`（843 字节）
- patches_gpkg：`04_exports/变化图斑_2025-03.gpkg`（98304 字节）
- reclamation_json：`04_exports/复垦评价_2025-03.json`（11473 字节）
