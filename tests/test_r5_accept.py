"""在隔离副本运行，检验明确分区模式缺参及同一分区 FVC 的参数差异。"""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_review_f07_flow_chain import f07_env,appmod
from fastapi.testclient import TestClient
from tools.build_round2_four_period_pack import _make_scene,PERIODS
from backend import config


def test_explicit_zone_without_zone_id(f07_env):
    b=dict(scope='zone',project_id=f07_env['project']['project_id'],parcel_id=f07_env['zone']['zone_id'],indices=['FVC','BSI'],before=dict(scene_id='F07_BEFORE',date='2025-01-10'),current=dict(scene_id='F07_AFTER',date='2025-02-10'))
    r=TestClient(appmod.app).post('/api/mining/v15/reclamation/evaluate',json=b)
    print('zone_id omitted, parcel_id equals known zone',r.status_code,r.json().get('scope_mode'))
    assert r.status_code==400


def test_fvc_parameter_comparison(f07_env):
    scenes=[_make_scene(str(f07_env['tmp']),sid,frac,date) for sid,date,frac,_,_ in PERIODS.values()]
    config.save_scenes(scenes)
    b=dict(scope='zone',project_id=f07_env['project']['project_id'],zone_id=f07_env['zone']['zone_id'],parcel_id='test',indices=['FVC','BSI'],before=dict(scene_id='SAMPLE_P1',date='2025-01-10'),current=dict(scene_id='SAMPLE_P4',date='2025-04-10'))
    c=TestClient(appmod.app)
    for opts in [{},{'mask':'none'},{'mask':'none','params':{'FVC':{'endmember':'fixed','soil':0.05,'veg':0.85}}}]:
        r=c.post('/api/mining/v15/reclamation/evaluate',json=dict(b,options=opts) if opts else b)
        assert r.status_code==200,r.text[:200]
        print(opts,r.json()['zone_mapping']['mask_pixels'],r.json()['indicators']['fvc_increment']['value'])

