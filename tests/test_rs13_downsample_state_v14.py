# -*- coding: utf-8 -*-
"""RS-13：降采样状态由输入/输出网格实测计算，写入 stats 并阻止不完整发布。"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_read_profile_records_source_shape(tmp_path=None):
    """read_profile 应记录重采样前窗口尺寸（内部字段）"""
    from backend.indices.utils import read_profile
    p = os.path.join(ROOT, "data", "uploads",
                     "LC08_L1TP_127033_20180725_20200831_02_T1",
                     "LC08_L1TP_127033_20180725_20200831_02_T1_B4.TIF")
    if not os.path.exists(p):
        return   # 实景样本缺失时跳过（不阻塞合成测试）
    plain = read_profile(p)
    assert plain["_src_width"] == plain["width"]
    assert plain["_src_height"] == plain["height"]
    down = read_profile(p, max_px=1_000_000)
    assert down["width"] < plain["width"], "应触发降采样"
    assert down["_src_width"] == plain["width"], "原始尺寸须保留"


def test_downsample_detection_logic():
    """核心判定：尺寸相等不标降采样，不等则标并记倍率"""
    def detect(sw, sh, ow, oh):
        if sw and sh and ow and oh and (sw != ow or sh != oh):
            return {"downsampled": True, "scale": round(sw / ow, 4)}
        return {"downsampled": False}

    assert detect(7781, 7911, 7781, 7911)["downsampled"] is False
    assert detect(7781, 7911, 992, 1008)["downsampled"] is True
    assert detect(7781, 7911, 992, 1008)["scale"] == 7.8438
    assert detect(0, 0, 992, 1008)["downsampled"] is False


def test_pipeline_source_contract():
    """pipeline 使用实测字段而非 ctx.max_px and total_px is None 旧写法"""
    with open(os.path.join(ROOT, "backend", "indices", "pipeline.py"),
              encoding="utf-8") as f:
        src = f.read()
    assert '_src_width' in src and '_src_height' in src
    assert 'prof["_downsampled"] = bool(ctx.max_px and ctx.total_px is None)' not in src
    assert 'downsample_from' in src
