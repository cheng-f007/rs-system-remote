"""仅在隔离副本运行，使用项目自带临时合成数据。"""
from pathlib import Path
import sys
from unittest.mock import patch
import rasterio
import pytest
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_review_f05_download_quality import f05_env,_run_ctx
from test_review_f07_flow_chain import f07_env,projects_mod,appmod
from test_v22_extra import execute,confirm
from backend import flow
from backend.downloader import jobs


def test_r3_truncated_pixel_block(f05_env):
    ctx,prod=_run_ctx(['NDVI'])
    original=jobs.download_sentinel
    def partial(*args,**kwargs):
        result=original(*args,**kwargs)
        file=Path(result['bands']['red'])
        file.write_bytes(file.read_bytes()[:-256])
        with rasterio.open(file) as ds:
            assert ds.width==16
            with pytest.raises(rasterio.errors.RasterioIOError):
                ds.read(1)
        return result
    with patch.object(jobs,'download_sentinel',side_effect=partial):
        out=flow._ensure_product_assets(ctx,prod,ctx['run']['config'])
    assert not out.get('ok') and not out.get('downloads',{}).get('verified_for_indices'),out.get('downloads')


def test_r3_missing_primary(f07_env):
    rep=confirm(execute(f07_env,'2025-01','F07_BEFORE'))
    row=rep['payload']['indices']['FVC']
    primary=Path(row['version_dir'])/'FVC.tif'
    assert primary.resolve().is_relative_to(f07_env['tmp'].resolve())
    assert (primary.parent/'FVC_class.tif').exists()
    primary.rename(primary.with_suffix('.offline'))
    resp=TestClient(appmod.app).get(row['download_url'])
    assert resp.status_code in (404,410,409), (resp.status_code,resp.headers.get('content-disposition'),resp.content==(primary.parent/'FVC_class.tif').read_bytes())


def test_r3_zone_scope(f07_env):
    pid=f07_env['project']['project_id']
    geom={'type':'Polygon','coordinates':[[[116.3,39.9368],[116.3016,39.9368],[116.3016,39.94],[116.3,39.94],[116.3,39.9368]]]}
    zone=projects_mod.add_zone(pid,'pit',geom,name='左侧无变化区')
    body=dict(project_id=pid,zone_id=zone['zone_id'],parcel_id=zone['zone_id'],indices=['FVC','BSI'],options={'mask':'none'},before=dict(scene_id='F07_BEFORE',date='2025-01-10'),current=dict(scene_id='F07_AFTER',date='2025-02-10'))
    def calc(data):
        r=TestClient(appmod.app).post('/api/mining/v15/reclamation/evaluate',json=data)
        assert r.status_code==200,r.text[:300]
        d=r.json();assert d['zone_mapping']['mapped']
        return d['indicators']['fvc_increment']['value']
    explicit=calc(dict(body,geometry=geom));assert explicit==0,explicit
    auto=calc(body)
    assert auto==explicit,(auto,explicit)

def test_r3_unmatched_zone(f07_env):
    pid=f07_env['project']['project_id']
    body=dict(project_id=pid,zone_id='NO_MATCH',parcel_id='NO_MATCH',indices=['FVC','BSI'],options={'mask':'none'},before=dict(scene_id='F07_BEFORE',date='2025-01-10'),current=dict(scene_id='F07_AFTER',date='2025-02-10'))
    resp=TestClient(appmod.app).post('/api/mining/v15/reclamation/evaluate',json=body)
    if resp.status_code in (400,404,422):return
    d=resp.json()
    assert d['indicators']['fvc_increment']['value'] is None,(d['zone_mapping']['mapped'],d['indicators']['fvc_increment']['value'])
