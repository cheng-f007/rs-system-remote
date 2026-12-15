"""系统内定时自动任务

存储：data/schedules.json
执行：后台线程每分钟检查到期任务，按 kind 分派：
  optical - 检索 -> (可选)下载最新景 -> (可选)计算指数
  lutan   - 陆探一号：监控目录自动导入新 LT-1 产品包（ZIP/解压目录）
  insar   - InSAR 形变：自动入库新景 -> 固定主影像 + 最新未处理从影像做干涉
"""
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta

from . import history as hist
from . import coverage as coverage_mod
from . import cycle as cycle_mod
from .config import DATA_DIR, get_default_format, get_results_root, load_scenes
from .downloader import jobs, landsat, lutan as lutan_mod, sentinel
from .indices.pipeline import run_indices
from .insar import pipeline as insar_pipe
from .tasks import (consume_chain, create_task, get_task, list_tasks,
                    set_finish_hook, submit)

logger = logging.getLogger("rs-system.scheduler")

SCHED_FILE = os.path.join(DATA_DIR, "schedules.json")
_lock = threading.Lock()
_started = False
# RS-08：可中断的调度等待。重新启用任务时 wake() 立即唤醒循环，
# 避免固定 sleep(60) 导致「30 秒内执行」实际延迟可达 90 秒。
_wake_event = threading.Event()
# 启用/触发时间记录（供验收核对 30 秒口径：从 enable 事件起计时）
_trigger_log: list[dict] = []
_TRIGGER_LOG_MAX = 500


def load_schedules() -> list:
    if not os.path.exists(SCHED_FILE):
        return []
    try:
        with open(SCHED_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception as e:
        # 损坏时先备份原文件，避免下次 save_schedules 静默覆盖导致定时任务丢失。
        bad = SCHED_FILE + ".corrupt-" + time.strftime("%Y%m%d%H%M%S")
        try:
            os.replace(SCHED_FILE, bad)
        except OSError:
            pass
        logger.error("定时任务文件损坏，已备份后重建（原文件保留）：%s；错误：%s",
                     SCHED_FILE, e)
        return []


def save_schedules(items: list) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = SCHED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SCHED_FILE)


def add_schedule(s: dict) -> dict:
    now = time.time()
    item = {
        "id": uuid.uuid4().hex[:10],
        "name": s.get("name") or "未命名任务",
        "kind": s.get("kind") or "optical",      # optical / lutan / insar
        "source": s.get("source", "sentinel"),
        "bbox": s.get("bbox"),
        "days": int(s.get("days", 30)),          # 每次回看天数
        "max_cloud": float(s.get("max_cloud", 20)),
        "min_coverage": float(s.get("min_coverage", 100)),  # 最低覆盖度 %，默认 100
        "limit": int(s.get("limit", 10)),
        "interval_hours": int(s.get("interval_hours", 24)),
        "auto_download": bool(s.get("auto_download", False)),
        "auto_indices": s.get("auto_indices") or [],
        # 陆探一号 / InSAR 专用
        "watch_dir": s.get("watch_dir") or None,   # 监控目录（新包自动导入）
        "master_id": s.get("master_id") or None,   # InSAR 固定主影像
        "insar_opts": s.get("insar_opts") or {},   # InSAR 处理参数
        # M09-01 周期调度：cycle=interval 时沿用 interval_hours（旧行为）
        "cycle": s.get("cycle") or "interval",
        "tz": s.get("tz") or "Asia/Shanghai",
        "cycle_time": s.get("cycle_time") or "02:00",
        "cycle_day": int(s.get("cycle_day", 1)),
        "cycle_weekday": int(s.get("cycle_weekday", 0)),
        "cycle_month": int(s.get("cycle_month", 1)),
        "interval_days": int(s.get("interval_days", 7)),
        "anchor": s.get("anchor"),
        "catchup": bool(s.get("catchup", True)),
        "max_catchup": int(s.get("max_catchup", 3)),
        "paused": bool(s.get("paused", False)),
        # M09-02 项目级模板快照全链路
        "project_id": s.get("project_id"),
        "template": s.get("template"),
        "flow_policy": s.get("flow_policy") or {},
        "enabled": bool(s.get("enabled", True)),
        "created": now,
        "last_run": None,
        "last_result": "",
        "next_run": now + 60,      # 一分钟后首跑
    }
    with _lock:
        items = load_schedules()
        items.append(item)
        save_schedules(items)
    return item


def update_schedule(sid: str, patch: dict) -> dict | None:
    with _lock:
        items = load_schedules()
        for it in items:
            if it["id"] == sid:
                cycle_keys = ("cycle", "tz", "cycle_time", "cycle_day",
                              "cycle_weekday", "cycle_month", "interval_days",
                              "anchor")
                for k in ("name", "kind", "source", "bbox", "days", "max_cloud",
                          "min_coverage", "limit",
                          "interval_hours", "auto_download", "auto_indices", "enabled",
                          "watch_dir", "master_id", "insar_opts",
                          "cycle", "tz", "cycle_time", "cycle_day", "cycle_weekday",
                          "cycle_month", "interval_days", "anchor",
                          "catchup", "max_catchup", "paused",
                          "project_id", "template", "flow_policy"):
                    if k in patch and patch[k] is not None:
                        it[k] = patch[k]
                if patch.get("paused") is True:
                    it["paused_at"] = time.time()
                if any(k in patch for k in cycle_keys) and "enabled" not in patch:
                    # 改了周期配置：按新周期重算下次执行时间
                    it["next_run"] = compute_next_run(it, time.time())
                if patch.get("enabled") is True:
                    # RS-08：重新启用后立即设为可执行并唤醒调度器。
                    # next_run=now 使其在下一次循环中立即到期；wake() 打断 sleep(60)，
                    # 保证从 enable 事件起 30 秒内实际启动（而非最坏 90 秒）。
                    now = time.time()
                    it["next_run"] = now
                    it["enable_requested_at"] = now
                    _record_trigger("enable", sid, it.get("name"), now)
                    save_schedules(items)
                    wake()   # 必须唤醒，否则仍要等最多 60 秒轮询
                    return it
                save_schedules(items)
                return it
    return None


def _record_trigger(event: str, sid: str, name: str | None, ts: float) -> None:
    """记录启用/入队/启动时间，供 30 秒口径验收核对（内存环形缓冲）。"""
    _trigger_log.append({"event": event, "sid": sid, "name": name, "ts": ts,
                         "iso": datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")})
    if len(_trigger_log) > _TRIGGER_LOG_MAX:
        del _trigger_log[:len(_trigger_log) - _TRIGGER_LOG_MAX]


def trigger_log() -> list[dict]:
    """返回触发时间记录副本（测试/验收用）。"""
    with _lock:
        return [dict(x) for x in _trigger_log]


def wake() -> None:
    """唤醒调度循环立即检查到期任务（RS-08）。"""
    _wake_event.set()


def compute_next_run(item: dict, after_ts: float | None = None) -> float:
    """按周期配置计算下一次执行时间（cycle=interval 沿用 interval_hours 旧行为）。"""
    cyc = str(item.get("cycle") or "interval").strip().lower()
    base = after_ts if after_ts is not None else time.time()
    if cyc in ("interval", ""):
        return base + max(float(item.get("interval_hours") or 24), 1) * 3600
    return cycle_mod.next_run_ts(item, base)


def preview_schedule(sid: str, n: int = 3) -> dict | None:
    """下次执行时间预览（M09-01）。"""
    with _lock:
        items = load_schedules()
    it = next((x for x in items if x["id"] == sid), None)
    if it is None:
        return None
    cyc = str(it.get("cycle") or "interval")
    return {
        "schedule_id": sid, "name": it.get("name"), "cycle": cyc,
        "tz": it.get("tz") or cycle_mod.DEFAULT_TZ,
        "enabled": bool(it.get("enabled")), "paused": bool(it.get("paused")),
        "next_run_ts": it.get("next_run"),
        "next": cycle_mod.preview_next(it, n=max(int(n or 3), 1)),
    }


def trigger_schedule(sid: str) -> dict | None:
    """手动触发一次（即使暂停/停用也立即执行这一刻）。"""
    with _lock:
        items = load_schedules()
        for it in items:
            if it["id"] == sid:
                now = time.time()
                it["next_run"] = now
                it["trigger_once"] = True
                it["enable_requested_at"] = now
                _record_trigger("manual", sid, it.get("name"), now)
                save_schedules(items)
                wake()
                return it
    return None


def pause_schedule(sid: str) -> dict | None:
    """暂停：停用并记暂停时间；恢复后立即到期（30 秒内启动）。"""
    return update_schedule(sid, {"enabled": False, "paused": True})


def resume_schedule(sid: str) -> dict | None:
    """恢复：重新启用（走 RS-08 立即到期 + 唤醒路径）。"""
    return update_schedule(sid, {"enabled": True, "paused": False})


def _project_clip(project_id: str) -> tuple[dict | None, int | None]:
    """取项目最新边界作为裁剪上下文（monitoring > mining_right > eco_restoration > buffer）。"""
    try:
        from . import projects as projects_mod
        bnds = projects_mod.list_boundaries(project_id)
    except Exception:
        return None, None
    if not bnds:
        return None, None
    order = {"monitoring": 0, "mining_right": 1, "eco_restoration": 2, "buffer": 3}
    bnds.sort(key=lambda b: (order.get(b.get("kind"), 9),
                             -int(b.get("version") or 1)))
    b = bnds[0]
    if not b.get("geojson"):
        return None, b.get("version")
    clip = {"name": b.get("name") or b.get("kind"), "bbox": b.get("bbox"),
            "area_km2": b.get("area_km2"), "geojson": b.get("geojson"),
            "all_touched": False, "boundary_id": b.get("boundary_id"),
            "boundary_version": b.get("version")}
    return clip, b.get("version")


def _run_project_flow(item: dict) -> str:
    """M09-02：按项目 + 模板快照串联全链路（检索->优选->下载->质量->指数->统计->图斑->报告）。

    自动与手动共用同一模板快照（render_template）、同一边界版本与参数：
    带孔范围按原几何传入 clip，参数与阈值按模板快照构造，不再空传。
    """
    project_id = item.get("project_id")
    tpl_ref = item.get("template") or {}
    if not project_id or not isinstance(tpl_ref, dict) or not tpl_ref.get("id"):
        return "项目级调度缺少 project_id 或 template"
    from . import templates as tpl_mod
    from . import flow
    source = item.get("source") or "sentinel"
    sensor = "sentinel" if source == "sentinel" else "landsat"
    try:
        tpl = tpl_mod.render_template(tpl_ref["id"], tpl_ref.get("version"),
                                      sensor=sensor)
    except Exception as e:
        return f"模板快照渲染失败：{e}"
    spec = tpl["spec"]
    deps = tpl["dependencies"]
    entries, params = [], {}
    for r in deps.get("indices") or []:
        if r.get("status") in ("ok", "degraded"):
            e = r["entry"]
            if e not in entries:
                entries.append(e)
            p = dict((spec.get("index_params") or {}).get(r["index"], {}))
            if r.get("formula"):
                p["formula"] = r["formula"]
            params[e] = p
    if not entries:
        return "模板在该传感器下没有可用指数"
    clip, bver = _project_clip(project_id)
    bbox = (clip or {}).get("bbox") or item.get("bbox")
    if not bbox:
        return "项目缺少边界（bbox），无法检索"
    th = spec.get("thresholds") or {}
    tcfg = spec.get("time") or {}
    cyc = item.get("cycle") or "monthly"
    period = item.get("last_period") or cycle_mod.period_key(
        time.time(), cyc if cyc not in ("interval", "") else "monthly",
        item.get("tz"))
    cfg = {
        "bbox": bbox, "clip": clip,
        "days": int(item.get("days") or tcfg.get("window_days") or 30),
        "source": source, "limit": int(item.get("limit") or 10),
        "max_cloud": float(item.get("max_cloud")
                           if item.get("max_cloud") is not None
                           else th.get("cloud_max", 20)),
        "min_coverage": float(th.get("min_coverage", 80)),
        "indices": entries, "params": params,
        "gopts": spec.get("preprocessing") or {},
        "format": get_default_format(source),
    }
    template_snap = {"id": tpl["template_id"], "version": tpl["template_version"],
                     "spec_hash": tpl["spec_hash"],
                     "name": tpl.get("template_name")}
    try:
        run = flow.create_run(project_id, period, template=template_snap,
                              cycle=cyc, boundary_version=bver, params=params,
                              config=cfg, policy=item.get("flow_policy") or {},
                              trigger="schedule")
        out = flow.run_flow(run["run_id"])
    except Exception as e:
        logger.exception("项目级流程启动失败")
        return f"项目级流程失败：{type(e).__name__}: {e}"
    _record_trigger("flow", item.get("id"), f"{project_id}@{period}", time.time())
    if out["status"] == "skipped_duplicate":
        return (f"期次 {period} 已有成功运行（{out.get('duplicate_of')}），"
                "同一执行标识不重复执行")
    msg = (f"项目级流程 {out['run_id']}（{period}）：{out['status_label']}，"
           f"步骤 {out['summary']['success']}/{out['summary']['total']} 成功")
    if out.get("missing"):
        msg += f"，缺测：{out['missing']['reason']}"
    return msg


def delete_schedule(sid: str) -> bool:
    with _lock:
        items = load_schedules()
        keep = [i for i in items if i["id"] != sid]
        if len(keep) == len(items):
            return False
        save_schedules(keep)
    return True


def _search(item: dict) -> list:
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=item["days"])).strftime("%Y-%m-%d")
    bbox = item["bbox"]
    if item["source"] == "sentinel":
        return sentinel.search(bbox, start, end, item["max_cloud"], item["limit"])
    # Landsat：主通道 M2M 不可用时与手动检索一致，自动降级到 Planetary Computer
    try:
        client = landsat.M2MClient()
        client.login()
        try:
            return client.search(bbox, start, end, item["max_cloud"], item["limit"])
        finally:
            client.logout()
    except Exception as e:
        logger.warning("M2M 检索不可用，改用备用通道：%s", e)
        return landsat.search_planet(bbox, start, end,
                                     item["max_cloud"], item["limit"])


def _pair_done(master_name: str, slave_name: str) -> bool:
    """该主从影像组合是否已有结果目录（沿用 pipeline 的 pair_dir_id 规则）"""
    pid = insar_pipe.pair_dir_id(master_name, slave_name)
    return os.path.isdir(os.path.join(get_results_root(), f"INSAR_{pid}"))


def _import_new_packages(watch_dir: str) -> tuple[list, list]:
    """扫描监控目录，导入尚未注册的 LT-1 产品包（ZIP / 解压目录）。

    幂等判断：目录名 / ZIP 文件名已存在于场景库则跳过。
    返回 (新导入场景列表, 跳过原因列表)
    """
    imported, errors = [], []
    entries = sorted(os.listdir(watch_dir))
    known = set()
    for s in load_scenes():
        known.add(s.get("scene_id"))
        known.add(s.get("name"))
    for nm in entries:
        path = os.path.join(watch_dir, nm)
        if not os.path.isdir(path) and not nm.lower().endswith(".zip"):
            continue
        if nm in known:
            continue
        try:
            imported.append(lutan_mod.import_package(path))
        except Exception as e:
            errors.append(f"{nm}: {e}")
    return imported, errors


def _run_lutan_watch(item: dict) -> str:
    wd = item.get("watch_dir")
    if not wd or not os.path.isdir(os.path.abspath(os.path.expanduser(wd))):
        return "未配置有效监控目录，请在编辑任务时填写 watch_dir"
    imported, errors = _import_new_packages(
        os.path.abspath(os.path.expanduser(wd)))
    parts = []
    if imported:
        names = "、".join((s.get("name") or s["scene_id"])[:44] for s in imported)
        parts.append(f"新导入 {len(imported)} 个产品包：{names}")
    else:
        parts.append("无新产品包")
    if errors:
        parts.append(f"跳过 {len(errors)} 项（{errors[0][:80]}）")
    return "；".join(parts)


def _run_insar_watch(item: dict) -> str:
    msg = []
    wd = item.get("watch_dir")
    if wd and os.path.isdir(os.path.abspath(os.path.expanduser(wd))):
        imported, errors = _import_new_packages(
            os.path.abspath(os.path.expanduser(wd)))
        if imported:
            msg.append(f"新导入 {len(imported)} 个产品包")
        if errors:
            msg.append(f"跳过 {len(errors)} 项")
    scenes = insar_pipe.list_sar_scenes()
    if not scenes:
        return ("；".join(msg) + "；" if msg else "") + \
            "尚无 SAR 场景，请先导入 LT-1 SLC 产品"
    scenes.sort(key=lambda s: s.get("date") or "")
    master_id = item.get("master_id")
    master = next((s for s in scenes if s["scene_id"] == master_id),
                  None) if master_id else None
    if master is None:
        if master_id:
            return f"指定主影像不存在（{master_id}），跳过本次"
        master = scenes[0]        # 默认最早一景作固定主影像
    candidates = []
    for s in scenes:
        if s["scene_id"] == master["scene_id"]:
            continue
        if master.get("beam") and s.get("beam") and master["beam"] != s["beam"]:
            continue
        if not set(master.get("pol") or []) & set(s.get("pol") or []):
            continue
        if _pair_done(master["name"], s["name"]):
            continue
        candidates.append(s)
    if not candidates:
        return (("；".join(msg) + "；" if msg else "") +
                f"主影像 {master['name'][:36]} 暂无未处理的可用干涉对")
    candidates.sort(key=lambda s: s.get("date") or "", reverse=True)
    slave = candidates[0]
    try:
        d0 = datetime.strptime(slave.get("date") or "", "%Y-%m-%d")
        d1 = datetime.strptime(master.get("date") or "", "%Y-%m-%d")
        days = abs((d0 - d1).days)
    except ValueError:
        days = None
    opts = dict(item.get("insar_opts") or {})
    payload = {"master": master["scene_id"], "slave": slave["scene_id"],
               "options": opts}
    tid = create_task("insar", payload, insar_pipe.run_pair,
                      master["scene_id"], slave["scene_id"], opts)
    hist.add("insar", payload, task_id=tid,
             auto=item.get("name") or "定时任务")
    base = ("；".join(msg) + "；" if msg else "")
    return (base + f"已启动干涉处理 {master['name'][:28]} × "
            f"{slave['name'][:28]}" +
            (f"（时间基线 {days} 天）" if days is not None else "") +
            f"，任务 {tid}")


def _run_schedule(item: dict) -> str:
    """执行一次定时任务，按 kind 分派。返回执行摘要"""
    kind = item.get("kind") or "optical"
    if kind == "project":
        return _run_project_flow(item)
    if kind == "optical" and item.get("project_id") and item.get("template"):
        return _run_project_flow(item)
    if kind == "lutan":
        return _run_lutan_watch(item)
    if kind == "insar":
        return _run_insar_watch(item)
    return _run_optical(item)


def _run_optical(item: dict) -> str:
    """光学：检索 -> 下载最新景 -> 处理指数。返回执行摘要"""
    items = _search(item)
    if not items:
        return "未检索到新影像"
    # 空间覆盖度过滤（默认要求 100% 全覆盖边界；与手动检索口径一致）
    items, removed = coverage_mod.filter_by_coverage(
        items, item["bbox"], item.get("min_coverage", 100))
    if not items:
        return (f"检索到 {removed} 景，但均不满足最低覆盖度 "
                f"{item.get('min_coverage', 100)}%")
    items = sorted(items, key=lambda x: x.get("date") or "", reverse=True)
    newest = items[0]
    # 已下载判断要同时看内部主键（Landsat 旧场景号）与展示名（产品名），
    # 否则 Landsat 每次都会把最新一景重复下载一遍
    has = set()
    for s in load_scenes():
        has.add(s.get("scene_id"))
        if s.get("name"):
            has.add(s["name"])
    if newest.get("id") in has or newest.get("name") in has:
        return f"最新影像 {newest['date']} 已下载，跳过"
    if not item.get("auto_download"):
        return f"检索到 {len(items)} 景，最新 {newest['date']}（未开启自动下载）"
    # 下载任务（沿用系统设置中的默认下载格式与保存路径）
    fmt = get_default_format(item["source"])
    if item["source"] == "sentinel":
        fn, args = jobs.download_sentinel, (newest["id"], fmt, None)
    else:
        fn, args = jobs.download_landsat, (newest["id"], fmt, None, newest.get("name"))
    payload = {"source": item["source"], "product_id": newest["id"],
               "format": fmt}
    indices = list(item.get("auto_indices") or [])
    if indices:
        # 链式后续写进 payload 并随任务一起落盘：服务重启后由 resume_chains
        # 依据任务状态补跑，不再依赖进程内的轮询闭包（闭包无法跨重启重建）。
        payload["chain"] = {
            "kind": "process",
            "indices": indices,
            "source": "schedule",
            "auto": item.get("name") or "定时任务",
            "fallback_scene_id": newest.get("name"),
        }
    tid = create_task("download", payload, fn, *args)
    hist.add("download", {"source": item["source"], "product_id": newest["id"],
                          "format": fmt, "name": newest.get("name"),
                          "date": newest.get("date"),
                          "dest": None}, task_id=tid,
             auto=item.get("name") or "定时任务")
    if indices:
        return (f"已启动下载 {newest['name'][:40]}（任务 {tid}），"
                f"完成后自动计算 {', '.join(indices)}")
    return f"已启动下载 {newest['name'][:40]}（任务 {tid}，{fmt}）"


def _start_chain_process(task_snapshot: dict, chain: dict) -> None:
    """按已领取的链描述启动指数处理任务。

    scene_id 优先取下载任务真实结果，取不到时才回退到检索时的产品名。
    """
    scene = task_snapshot.get("result")
    sid = (scene.get("scene_id") if isinstance(scene, dict) else None) \
        or chain.get("fallback_scene_id")
    indices = list(chain.get("indices") or [])
    ptid = create_task(
        "process",
        {"scene_id": sid, "scene_ids": [sid],
         "indices": indices, "source": chain.get("source") or "schedule"},
        run_indices, sid, indices, None, None, None)
    hist.add("process", {"scene_ids": [sid], "indices": indices,
                         "options": None, "bbox": None, "clip": None},
             task_id=ptid, auto=chain.get("auto") or "定时任务")
    logger.info("定时任务链式处理已启动：源任务 %s -> 处理任务 %s",
                task_snapshot.get("task_id"), ptid)


def _launch_chain(task_id: str) -> None:
    """领取并启动一条链；consume_chain 保证并发/重启场景下只启动一次。"""
    chain = consume_chain(task_id)
    if not chain:
        return
    _start_chain_process(get_task(task_id) or {"task_id": task_id}, chain)


def _on_task_finish(task_snapshot: dict) -> None:
    """任务完成回调：仅当下载成功且带未消费链时，启动后续指数处理。"""
    if task_snapshot.get("status") != "done":
        return
    try:
        _launch_chain(task_snapshot.get("task_id"))
    except Exception:
        logger.exception("定时任务链式处理启动失败（任务 %s）",
                         task_snapshot.get("task_id"))


def resume_chains() -> None:
    """服务重启后补跑未消费的链（幂等，可重复调用）。

    分两阶段：先领取全部链，再统一创建 process 任务。避免边遍历边 create_task
    时触发 tasks._prune_locked，把尚未领取的老链任务从内存与 DB 同时清掉。
    """
    claimed = []
    for t in list_tasks():
        payload = t.get("payload") or {}
        if (t.get("status") == "done" and isinstance(payload, dict)
                and payload.get("chain") and not payload.get("chain_done")):
            chain = consume_chain(t["task_id"])
            if chain:
                claimed.append((t, chain))
    for t, chain in claimed:
        try:
            _start_chain_process(t, chain)
        except Exception:
            logger.exception("重启补跑链式任务失败（源任务 %s）", t.get("task_id"))


def _run_due(item: dict) -> None:
    """执行单个到期任务并回写状态（跑在 tasks 有界线程池中，不阻塞调度循环）"""
    # RS-08：记录实际启动时间，与 enable/enqueue 三段对照，验证 30 秒口径
    _record_trigger("start", item.get("id"), item.get("name"), time.time())
    summary = ""
    try:
        summary = _run_schedule(item)
    except Exception as e:
        logger.exception("定时任务 [%s] 执行失败", item.get("name"))
        summary = f"执行失败: {type(e).__name__}: {e}"
    now = time.time()
    scheduled_ts = item.get("next_run") or now
    with _lock:
        items = load_schedules()
        for it in items:
            if it["id"] == item["id"]:
                it["last_run"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                it["last_result"] = summary[:300]
                it["trigger_once"] = False
                it["last_period"] = cycle_mod.period_key(
                    scheduled_ts, it.get("cycle") or "monthly", it.get("tz"))
                missed = []
                if it.get("catchup", True):
                    try:
                        missed = cycle_mod.missed_runs(
                            it, scheduled_ts, now,
                            max_catchup=int(it.get("max_catchup") or 3))
                    except Exception:
                        missed = []
                if str(it.get("cycle") or "interval") not in ("", "interval"):
                    it["next_run"] = cycle_mod.next_run_ts(it, now)
                else:
                    it["next_run"] = now + max(float(it.get("interval_hours") or 24),
                                               1.0) * 3600
                if missed:
                    it["missed_count"] = len(missed)
                    it["missed_periods"] = [m["period"] for m in missed]
                    note = (f"；补跑：漏跑 {len(missed)} 期（"
                            f"{','.join(m['period'] for m in missed)}）")
                    it["last_result"] = ((summary or "") + note)[:300]
        save_schedules(items)


def _loop():
    while True:
        try:
            now = time.time()
            due = [i for i in load_schedules()
                   if (i.get("enabled") or i.get("trigger_once"))
                   and (i.get("next_run") or 0) <= now]
            if due:
                # 先把 next_run 推后，避免任务还在线程池排队时被下一轮重复投递
                with _lock:
                    items = load_schedules()
                    due_ids = {i["id"] for i in due}
                    for it in items:
                        if it["id"] in due_ids:
                            # 保护窗口取 max(任务间隔, 6h)：任务运行/排队可能远超
                            # 5 分钟，仅推 300s 会导致同一任务被重复投递。
                            # 任务真正完成后 _mark_run 会按 interval_hours 重设。
                            guard = max(float(it.get("interval_hours") or 24), 6.0)
                            it["next_run"] = now + guard * 3600
                    save_schedules(items)
                for item in due:
                    # RS-08：记录入队时间（enable → enqueue → start 三段可核对）
                    enqueue_ts = time.time()
                    _record_trigger("enqueue", item.get("id"), item.get("name"), enqueue_ts)
                    submit(_run_due, item)
        except Exception:
            logger.exception("调度循环异常")
        # RS-08：Event.wait 可被 wake() 立即打断；无唤醒时退化为 60 秒轮询
        _wake_event.wait(60)
        _wake_event.clear()


def start():
    """服务启动时调用（幂等）"""
    global _started
    if _started:
        return
    _started = True
    # set_finish_hook 内部去重，多次 lifespan（如测试）不会重复注册同一回调
    set_finish_hook(_on_task_finish)
    # 补跑上次进程遗留的「下载已完成但链未消费」任务；consume_chain 保证幂等
    resume_chains()
    threading.Thread(target=_loop, daemon=True, name="scheduler").start()
