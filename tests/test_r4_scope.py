"""在隔离副本 tests 目录运行。只处理 f07_env 临时合成场景。"""
from pathlib import Path
import sys,pytest
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_review_f07_flow_chain import f07_env,appmod
from fastapi.testclient import TestClient
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform_geom


@pytest.mark.parametrize('mode',['geometry','zone'])
def test_r4_utm_zone(f07_env,mode):
    # 16x16 投影影像，左半无变化，右半存在变化。边界以 WGS84 GeoJSON 提交。
    tr=from_origin(500000,4420000,10,10)
    for scene in f07_env['scenes']:
        for path in scene['bands'].values():
            assert Path(path).resolve().is_relative_to(f07_env['tmp'].resolve())
            with rasterio.open(path,'r+') as ds:
                ds.crs='EPSG:32650'
                ds.transform=tr
    poly={'type':'Polygon','coordinates':[[[500000,4420000],[500080,4420000],[500080,4419840],[500000,4419840],[500000,4420000]]]}
    gj=transform_geom('EPSG:32650','EPSG:4326',poly)
    body=dict(project_id=f07_env['project']['project_id'],parcel_id='demo',indices=['FVC','BSI'],options={'mask':'none'},before=dict(scene_id='F07_BEFORE',date='2025-01-10'),current=dict(scene_id='F07_AFTER',date='2025-02-10'))
    c=TestClient(appmod.app)
    url='/api/mining/v15/reclamation/evaluate'
    full=c.post(url,json=dict(body,scope='full'))
    assert full.status_code==200 and full.json()['indicators']['fvc_increment']['value']!=0,full.text[:160]
    if mode=='zone':
        from backend import projects
        z=projects.add_zone(body['project_id'],'pit',gj,name='UTM left')
        body.update(scope='zone',zone_id=z['zone_id'])
    else:
        body.update(scope='geometry',geometry=gj)
    r=c.post(url,json=body)
    assert r.status_code==200,r.text[:180]
    assert r.json()['zone_mapping']['mask_pixels']==128
    assert r.json()['indicators']['fvc_increment']['value']==0


def test_r4_missing_scope(f07_env):
    body=dict(scope='zone',parcel_id='demo',indices=['FVC','BSI'],options={'mask':'none'},before=dict(scene_id='F07_BEFORE',date='2025-01-10'),current=dict(scene_id='F07_AFTER',date='2025-02-10'))
    r=TestClient(appmod.app).post('/api/mining/v15/reclamation/evaluate',json=body)
    assert r.status_code in (400,404,422),(r.status_code,r.json().get('scope_mode'),r.json().get('indicators',{}).get('fvc_increment',{}).get('value'))


