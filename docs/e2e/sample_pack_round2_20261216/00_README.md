# 二轮四期乱序样包（N01~N05 整改证据）

- 生成时间：2026-12-16 10:40:41
- 项目：二轮四期样包矿（Peefae7a6f3）
- 创建顺序：2025-01 → 2025-03 → 2025-04 → 2025-02（02 为补跑）
- 各期运行与基准：
  - 2025-01：run_20261216_104037_ff31，基准=None（None），partial
  - 2025-03：run_20261216_104037_bc6c，基准=2025-01（run_20261216_104037_ff31），success
  - 2025-04：run_20261216_104038_7cb2，基准=2025-03（run_20261216_104037_bc6c），success
  - 2025-02：run_20261216_104038_6970，基准=2025-01（run_20261216_104037_ff31），success

- 文件 306，可打开 306，失败 0
- 一致性断言：
  - [通过] n01_backfill_baseline_is_january
  - [通过] n01_all_baselines_strictly_earlier
  - [通过] n02_boundary_effective_all_periods
  - [通过] n02_imaging_dates_recorded
  - [通过] n03_all_results_have_manifest
  - [通过] fvc_mean_monotonic_across_four_periods
  - [通过] n05_feb_reviewed
  - [通过] n05_april_patches_independent_pending
  - [通过] report_confirmed_status
  - [通过] report_no_pending_in_confirmed_text
  - [通过] report_contains_batch_id
  - [通过] reclamation_has_project_and_parcel
  - [通过] archive_full_delivery_categories
  - [通过] archive_delivery_file_types
  - [通过] archive_manifest_matches_project_period
