# -*- coding: utf-8 -*-
"""M04-04 业务模板与版本管理测试（V1.4）。

覆盖：九套内置模板可直接提交且字段完整、依赖预览按传感器判定
（哨兵-2 无热红外 -> RSEI 三分量降级 / 热环境指数不适用；Landsat 无红边 -> NDRE 不适用）、
复制/编辑/保存/删除/版本化、旧任务按原版本复算、冻结与基准拟合、
不能静默跳过必选项。持久化路径重定向 tmp_path。
"""
import json
import math
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend import templates as T  # noqa: E402


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(T, "TEMPLATES_PATH", str(tmp_path / "templates.json"))
    return tmp_path


# ---------- 九套内置模板 ----------
EXPECTED = {
    "veg_restoration": ["NDVI", "FVC", "SAVI", "NDMI"],
    "land_damage": ["BSI", "NDBSI", "NDVI", "FVC"],
    "open_pit": ["BSI", "NDVI", "MNDWI"],
    "dump_reclamation": ["FVC", "NDVI", "BSI", "MSAVI2"],
    "tailings_water": ["MNDWI", "NDWI", "AWEI"],
    "eco_quality": ["RSEI", "NDVI", "WET", "NDBSI", "LST"],
    "thermal_env": ["LST", "UTFVI", "NDVI"],
    "mine_drought": ["TVDI", "NDMI", "LST"],
}


def test_nine_builtin_templates_present_and_submittable(store):
    items = T.list_templates()
    builtin = [x for x in items if x["builtin"]]
    assert len(builtin) == 9
    ids = [x["id"] for x in builtin]
    for tid, req in EXPECTED.items():
        assert tid in ids
        t = T.get_template(tid)
        assert t["required_indices"] == req
        assert t["builtin"] is True and t["version"] == 1
        assert T.validate_template(T._clean_spec(t)) == []
        # 字段完整：必选/补充/边界/传感器/时间/预处理/阈值/输出
        for key in ("optional_indices", "boundaries", "sensors", "time",
                    "preprocessing", "thresholds", "outputs"):
            assert key in t
        assert t["sensors"] and t["boundaries"] and t["outputs"]
        assert t["time"]["cycle"] in T.TIMES_CYCLE
        # 每套模板可直接提交：按必选指数提交核对通过
        chk = T.check_selection(tid, indices=req, sensor="landsat")
        assert chk["ok"] is True, (tid, chk)

    # 年度综合：18 个核心入口，按传感器分组
    annual = T.get_template("annual_comprehensive")
    assert len(annual["required_indices"]) == 18
    assert annual["by_sensor"] is True
    assert "EVI2" not in annual["required_indices"]


def test_special_template_semantics(store):
    """AWEI 双公式显式指定、TVDI 固定干湿边、生态质量 degrade 策略。"""
    tw = T.get_template("tailings_water")
    assert tw["formula"]["AWEI"] == "shadow"
    assert {"index": "AWEI", "formula": "non_shadow"} in tw["extra_formulas"]
    # 同批保留两种水体指数：MNDWI 与 NDWI(MNDWI 口径)
    assert "MNDWI" in tw["required_indices"] and "NDWI" in tw["required_indices"]
    dep = T.preview_dependencies("tailings_water", sensor="sentinel")
    entries = [r["entry"] for r in dep["indices"]]
    assert "AWEI" in entries and "AWEI_NSH" in entries

    md = T.get_template("mine_drought")
    assert md["index_params"]["TVDI"]["edge_mode"] == "fixed"
    assert md["index_params"]["TVDI"]["dry_pct"] == 95
    assert md["index_params"]["TVDI"]["wet_pct"] == 5

    eco = T.get_template("eco_quality")
    assert eco["index_params"]["RSEI"]["allow_no_heat"] is True
    assert eco["thermal_policy"] == "degrade_rsei_three_component"


# ---------- 依赖预览与传感器适用性 ----------
def test_dependency_preview_sentinel_vs_landsat(store):
    sn = T.preview_dependencies("annual_comprehensive", sensor="sentinel")
    # 哨兵-2 无热红外：LST/TVDI/UTFVI 不适用，RSEI 降级为三分量
    assert [x["index"] for x in sn["not_applicable"]] == ["LST", "TVDI", "UTFVI"]
    assert [x["index"] for x in sn["degraded"]] == ["RSEI"]
    assert any("三分量" in x["reason"] for x in sn["degraded"])
    assert all(x["reason"] for x in sn["not_applicable"])
    # 红边指数在哨兵上可用
    assert "NDRE" in sn["ok"]
    assert "re" in sn["necessary_bands"]
    assert "st" not in sn["necessary_bands"]

    ls = T.preview_dependencies("annual_comprehensive", sensor="landsat")
    # Landsat 无红边：NDRE 不适用；其余 17 个全部可算
    assert [x["index"] for x in ls["not_applicable"]] == ["NDRE"]
    assert "NDRE" not in ls["ok"]
    assert ls["degraded"] == []
    assert "re" not in ls["necessary_bands"]
    assert "st" in ls["necessary_bands"]

    # 依赖并集：NDVI(red,nir) + NDMI(nir,swir1) => 三波段，不重复
    dep = T.preview_dependencies("veg_restoration", sensor="sentinel")
    assert dep["necessary_bands"] == ["nir", "red", "swir1"]


def test_preview_groups_by_sensor_for_annual(store):
    allv = T.preview_all_sensors("annual_comprehensive")
    assert allv["by_sensor"] is True
    assert set(allv["groups"]) == {"sentinel", "landsat"}
    assert allv["groups"]["sentinel"]["template_id"] == "annual_comprehensive"
    # 生态质量模板：哨兵三分量降级，Landsat 四分量完整
    eco_s = T.preview_dependencies("eco_quality", sensor="sentinel")
    assert [x["index"] for x in eco_s["degraded"]] == ["RSEI"]
    assert "LST" in [x["index"] for x in eco_s["not_applicable"]]
    eco_l = T.preview_dependencies("eco_quality", sensor="landsat")
    assert eco_l["degraded"] == [] and eco_l["not_applicable"] == []
    # 热环境模板在哨兵上整个不适用
    th = T.preview_dependencies("thermal_env", sensor="sentinel")
    assert {x["index"] for x in th["not_applicable"]} == {"LST", "UTFVI"}


# ---------- 复制 / 编辑 / 保存 / 删除 / 版本化 ----------
def test_builtin_is_readonly_requires_copy(store):
    with pytest.raises(T.TemplateError, match="复制"):
        T.update_template("veg_restoration", {"thresholds": {"cloud_max": 10.0}})
    with pytest.raises(T.TemplateError, match="复制"):
        T.delete_template("veg_restoration")
    with pytest.raises(T.TemplateError, match="复制"):
        T.fit_baseline("veg_restoration", None, period="2023", samples=[0.2, 0.4])
    with pytest.raises(T.TemplateError, match="创建"):
        T.create_template({"id": "veg_restoration", "name": "覆盖内置",
                           "required_indices": ["NDVI"]})
    # 内置版本保持原样
    assert T.get_template("veg_restoration")["thresholds"]["cloud_max"] == 20.0


def test_copy_update_versioning_keeps_old_version(store):
    cp = T.copy_template("veg_restoration")
    tid = cp["id"]
    assert cp["builtin"] is False and cp["version"] == 1
    assert cp["copied_from"]["id"] == "veg_restoration"
    assert cp["name"].endswith("（副本）")
    assert cp["required_indices"] == ["NDVI", "FVC", "SAVI", "NDMI"]

    # 第二次复制自动换 id，重名不冲突
    cp2 = T.copy_template("veg_restoration", new_name="我的植被模板")
    assert cp2["id"] != tid and cp2["name"] == "我的植被模板"

    # 编辑 -> v2，旧版 v1 保持不变（旧任务可按原版本复算）
    v1_before = T.get_template(tid, 1)
    v2 = T.update_template(tid, {"thresholds": {"cloud_max": 12.0, "fvc_change": 0.08},
                                 "required_indices": ["NDVI", "FVC", "SAVI", "NDMI", "MSAVI2"]},
                           note="加严云量")
    assert v2["version"] == 2
    assert v2["thresholds"]["cloud_max"] == 12.0
    assert "MSAVI2" in v2["required_indices"]
    v1_after = T.get_template(tid, 1)
    assert v1_after["thresholds"] == v1_before["thresholds"]
    assert v1_after["required_indices"] == v1_before["required_indices"]
    assert v1_after["spec_hash"] == v1_before["spec_hash"]
    assert T.get_template(tid)["version"] == 2

    # 未改动内容保存不产生空版本
    again = T.update_template(tid, {"thresholds": {"cloud_max": 12.0, "fvc_change": 0.08}})
    assert again["version"] == 2

    versions = T.list_versions(tid)
    assert [v["version"] for v in versions] == [1, 2]
    assert versions[1]["note"] == "加严云量"
    assert versions[0]["note"] == "复制模板"

    # 重启持久化：模板与版本仍在
    with open(store / "templates.json", encoding="utf-8") as f:
        raw = json.load(f)
    assert tid in raw["templates"]
    assert len(raw["templates"][tid]["versions"]) == 2


def test_delete_keeps_versions_for_recompute(store):
    cp = T.copy_template("mine_drought", new_name="干旱自定义")
    tid = cp["id"]
    T.update_template(tid, {"thresholds": {"cloud_max": 15.0}}, note="v2")
    res = T.delete_template(tid)
    assert res["deleted"] is True
    assert res["versions_kept"] == [1, 2]
    assert tid not in [x["id"] for x in T.list_templates()]
    # 默认取最新被拒；指定原版本仍可取出（旧任务复算）
    with pytest.raises(T.TemplateError, match="删除"):
        T.get_template(tid)
    old = T.get_template(tid, 1)
    assert old["thresholds"]["cloud_max"] == 20.0
    old2 = T.get_template(tid, 2)
    assert old2["thresholds"]["cloud_max"] == 15.0
    assert old2["name"] == "干旱自定义"
    with pytest.raises(T.TemplateError, match="删除"):
        T.update_template(tid, {"thresholds": {"cloud_max": 5.0}})
    # 可恢复
    back = T.restore_template(tid)
    assert back["deleted"] is False
    assert T.get_template(tid)["version"] == 2


# ---------- 校验：不能静默跳过必选项 / 非法配置 ----------
def test_validation_rejects_bad_specs(store):
    base = {"id": "my_tpl", "name": "测试模板", "required_indices": ["NDVI"],
            "sensors": ["sentinel"], "outputs": ["tif"],
            "time": {"cycle": "monthly"}}
    assert T.validate_template(base) == []

    p = T.validate_template({**base, "required_indices": []})
    assert any("必选指数" in x for x in p)

    p = T.validate_template({**base, "required_indices": ["NDVI", "NOT_A_REAL_INDEX"]})
    assert any("未知指数" in x for x in p)

    p = T.validate_template({**base, "required_indices": ["NDVI"], "optional_indices": ["NDVI"]})
    assert any("同时出现" in x for x in p)

    # 公式口径必须属于该指数的可选公式
    p = T.validate_template({**base, "required_indices": ["AWEI"], "formula": {"AWEI": "bogus"}})
    assert any("公式口径非法" in x for x in p)
    p = T.validate_template({**base, "required_indices": ["NDVI"], "formula": {"NDVI": "x"}})
    assert any("没有公式变体" in x for x in p)

    p = T.validate_template({**base, "boundaries": ["no_such_boundary"]})
    assert any("未知边界" in x for x in p)
    p = T.validate_template({**base, "sensors": ["sentinel", "planet"]})
    assert any("未知传感器" in x for x in p)
    p = T.validate_template({**base, "time": {"cycle": "hourly"}})
    assert any("周期非法" in x for x in p)
    p = T.validate_template({**base, "thresholds": {"cloud_max": float("nan")}})
    assert any("有限数值" in x for x in p)
    p = T.validate_template({**base, "outputs": ["pdf_magic"]})
    assert any("未知输出类型" in x for x in p)
    p = T.validate_template({**base, "id": "Bad Id!"})
    assert any("模板 id" in x for x in p)

    # create/update 同样拒绝（不落盘）
    with pytest.raises(T.TemplateError):
        T.create_template({**base, "required_indices": []})
    cp = T.copy_template("open_pit")
    with pytest.raises(T.TemplateError):
        T.update_template(cp["id"], {"required_indices": []})
    assert T.get_template(cp["id"])["version"] == 1


def test_check_selection_never_silently_skips_required(store):
    # 缺必选指数 -> 明确不通过
    r = T.check_selection("veg_restoration", indices=["NDVI", "FVC"], sensor="sentinel")
    assert r["ok"] is False
    assert set(r["missing_required"]) == {"SAVI", "NDMI"}
    assert "SAVI" in r["reason"]

    # 全选 -> 通过
    r = T.check_selection("veg_restoration",
                          indices=["NDVI", "FVC", "SAVI", "NDMI", "NDRE"],
                          sensor="sentinel")
    assert r["ok"] is True and r["missing_required"] == []
    assert r["extra"] == ["NDRE"]

    # 必选项在该传感器下「不适用」-> 记为 not_applicable（带原因），
    # 不算静默跳过；可算却未选才判 missing_required
    r = T.check_selection("thermal_env", indices=["NDVI"], sensor="sentinel")
    na = {x["index"] for x in r["not_applicable"]}
    assert na == {"LST", "UTFVI"}        # 哨兵-2 无热红外
    assert r["missing_required"] == []
    assert r["ok"] is True               # 不适用而非跳过
    assert all(x["reason"] for x in r["not_applicable"])

    # 同模板在 Landsat 上：LST/UTFVI 可算，未选则必须判缺失
    r_l = T.check_selection("thermal_env", indices=["NDVI"], sensor="landsat")
    assert r_l["ok"] is False
    assert set(r_l["missing_required"]) == {"LST", "UTFVI"}
    assert r_l["not_applicable"] == []

    r2 = T.check_selection("mine_drought", indices=["NDMI"], sensor="sentinel")
    assert {x["index"] for x in r2["not_applicable"]} == {"TVDI", "LST"}
    assert r2["missing_required"] == []


# ---------- 基准拟合与冻结 ----------
def test_fit_baseline_statistics_and_weights(store):
    cp = T.copy_template("mine_drought", new_id="drought_base")
    tid = cp["id"]
    res = T.fit_baseline(tid, None, period="2019-2021",
                         samples=[0.1, 0.2, 0.3, 0.4, 0.5],
                         weights={"dry": 3, "wet": 1})
    assert res["version"] == 2
    bl = res["baseline"]
    assert bl["period"] == "2019-2021"
    assert bl["fitted"]["count"] == 5
    assert bl["fitted"]["mean"] == pytest.approx(0.3, abs=1e-6)
    assert bl["fitted"]["min"] == 0.1 and bl["fitted"]["max"] == 0.5
    assert bl["fitted"]["p50"] == pytest.approx(0.3, abs=1e-6)
    # 权重归一化
    assert bl["weights"]["dry"] == pytest.approx(0.75, abs=1e-6)
    assert bl["weights"]["wet"] == pytest.approx(0.25, abs=1e-6)
    assert res["state"] == "draft"
    # 基准版本与旧版本并存：v1 无 baseline
    assert T.get_template(tid, 1)["baseline"] is None

    # 后续普通编辑不丢基准
    v3 = T.update_template(tid, {"thresholds": {"cloud_max": 10.0}})
    assert v3["version"] == 3 and v3["baseline"]["period"] == "2019-2021"

    # 非法输入
    with pytest.raises(T.TemplateError):
        T.fit_baseline(tid, None, period="", samples=[0.1])
    with pytest.raises(T.TemplateError):
        T.fit_baseline(tid, None, period="2023", samples=[])
    with pytest.raises(T.TemplateError):
        T.fit_baseline(tid, None, period="2023", samples=[0.1, float("nan")])
    with pytest.raises(T.TemplateError):
        T.fit_baseline(tid, None, period="2023", samples=[0.1], weights={"a": -1})
    with pytest.raises(T.TemplateError):
        T.fit_baseline(tid, None, period="2023", samples=[0.1], weights={"a": 0})


def test_freeze_immutability_and_new_version_after_freeze(store):
    cp = T.copy_template("eco_quality", new_id="eco_frozen")
    tid = cp["id"]
    fr = T.freeze_template(tid, 1, note="评审通过")
    assert fr["state"] == "frozen" and fr["frozen_at"]
    v1_hash = fr["spec_hash"]
    # 幂等
    fr2 = T.freeze_template(tid, 1)
    assert fr2["frozen_at"] == fr["frozen_at"]
    assert fr2["note"] == "评审通过"

    # 冻结后编辑 -> 新版本，冻结版不变
    v2 = T.update_template(tid, {"thresholds": {"cloud_max": 5.0}}, note="调整阈值")
    assert v2["version"] == 2 and v2["state"] == "draft"
    old = T.get_template(tid, 1)
    assert old["state"] == "frozen"
    assert old["spec_hash"] == v1_hash
    assert old["thresholds"]["cloud_max"] == 20.0
    assert v2["thresholds"]["cloud_max"] == 5.0


# ---------- 提交快照 ----------
def test_render_template_snapshot_and_overrides(store):
    snap = T.render_template("veg_restoration", sensor="sentinel")
    assert snap["template_id"] == "veg_restoration"
    assert snap["template_version"] == 1
    assert snap["template_state"] == "published"
    assert len(snap["spec_hash"]) == 16
    assert snap["dependencies"]["sensor"] == "sentinel"
    assert set(snap["dependencies"]["necessary_bands"]) == {"red", "nir", "swir1"}

    # 同内容两次渲染 hash 一致；改阈值后 hash 变化
    snap2 = T.render_template("veg_restoration", sensor="sentinel")
    assert snap["spec_hash"] == snap2["spec_hash"]
    ov = T.render_template("veg_restoration", sensor="sentinel",
                           overrides={"thresholds": {"cloud_max": 5.0}})
    assert ov["spec_hash"] != snap["spec_hash"]
    assert ov["spec"]["thresholds"]["cloud_max"] == 5.0
    # overrides 非法阈值被拒
    with pytest.raises(T.TemplateError):
        T.render_template("veg_restoration", sensor="sentinel",
                          overrides={"thresholds": {"cloud_max": "many"}})

    # 无 sensor 时给全传感器分组（年度综合按传感器分组执行）
    annual = T.render_template("annual_comprehensive")
    assert set(annual["dependencies"]["groups"]) == {"sentinel", "landsat"}
    # 指定旧版本复算 -> 快照取旧版
    cp = T.copy_template("veg_restoration", new_id="veg_ver")
    T.update_template(cp["id"], {"thresholds": {"cloud_max": 18.0}})
    s1 = T.render_template(cp["id"], 1, sensor="sentinel")
    s2 = T.render_template(cp["id"], 2, sensor="sentinel")
    assert s1["template_version"] == 1 and s2["template_version"] == 2
    assert s1["spec_hash"] != s2["spec_hash"]


def test_custom_spec_create_and_formula_variants(store):
    """自定义模板可显式指定 AWEI 双公式、IBI 口径与变体入口。"""
    spec = {
        "id": "custom_water", "name": "矿坑水体专项",
        "required_indices": ["MNDWI", "AWEI"],
        "optional_indices": ["IBI", "EVI"],
        "formula": {"AWEI": "non_shadow", "IBI": "asi_v1", "EVI": "evi2"},
        "extra_formulas": [{"index": "AWEI", "formula": "shadow"}],
        "boundaries": ["mining_right"],
        "sensors": ["sentinel", "landsat"],
        "time": {"cycle": "weekly", "window_days": 7},
        "thresholds": {"water_th": 0.05},
        "outputs": ["tif", "statistics"],
    }
    t = T.create_template(spec, note="新建")
    assert t["version"] == 1 and t["id"] == "custom_water"
    dep = T.preview_dependencies("custom_water", sensor="landsat")
    entries = [r["entry"] for r in dep["indices"]]
    assert "AWEI_NSH" in entries and "AWEI" in entries
    # 补充指数里 EVI 走 evi2 变体（免蓝）
    opt_evi = [r for r in dep["optional"] if r["index"] == "EVI"][0]
    assert opt_evi["entry"] == "EVI2" and opt_evi["formula"] == "evi2"
    assert set(opt_evi["bands"]) == {"red", "nir"}
    # 重复 create 拒绝
    with pytest.raises(T.TemplateError, match="已存在"):
        T.create_template(spec)
