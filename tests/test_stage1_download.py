import pytest
from fastapi.testclient import TestClient
from backend import app, batch, flow
from backend.downloader import jobs
from backend.indices import registry

@pytest.mark.parametrize('idx,formula',[('NDWI','ndwi'),('EVI','evi2'),('AWEI','non_shadow')])
def test_variant_plan(monkeypatch,tmp_path,idx,formula):
    monkeypatch.setattr(jobs,'cache_all',lambda:{})
    params={idx:{'formula':formula}}
    r=TestClient(app.app).post('/api/download/plan',json=dict(indices=[idx],params=params,product={'source':'sentinel','product_id':'S'},dest_root=str(tmp_path)))
    assert r.status_code==200
    actual=set(r.json()['necessary']); expected=set(registry.needs_for(idx,params[idx]))|{'scl'}
    print(idx,formula,sorted(actual),sorted(expected))
    assert actual==expected


def test_flow_ndwi(monkeypatch,tmp_path):
    monkeypatch.setattr(flow,'_find_scene',lambda **kw:None)
    monkeypatch.setattr(flow,'_verified_cache',lambda:{})
    monkeypatch.setattr(flow,'_download_root',lambda:str(tmp_path))
    orig=jobs.build_asset_plan
    class Planned(Exception):pass
    def inspect(*a,**kw):
        plan=orig(*a,**kw)
        print('flow NDWI',plan['necessary'])
        assert set(plan['necessary'])=={'green','nir','scl'}
        raise Planned
    monkeypatch.setattr(jobs,'build_asset_plan',inspect)
    cfg={'indices':['NDWI'],'params':{'NDWI':{'formula':'ndwi'}}}
    with pytest.raises(Planned):flow._ensure_product_assets({'run':{'params':cfg['params'],'config':cfg}},dict(source='sentinel',product_id='S'),cfg)


def test_transient_batch_save(monkeypatch,tmp_path):
    monkeypatch.setattr(batch,'BATCHES_PATH',str(tmp_path/'batches.json'))
    orig=batch.os.replace
    calls=[]
    def once(src,dst):
        if str(dst)==batch.BATCHES_PATH and not calls:
            calls.append(1)
            raise PermissionError(13,'simulated transient lock')
        return orig(src,dst)
    monkeypatch.setattr(batch.os,'replace',once)
    obj=batch.create_batch(items=[{'scene_id':'S','index':'NDVI','project_id':'P'}])
    assert batch.get_batch(obj['batch_id'])['batch_id']==obj['batch_id']

import numpy as np
from rasterio.transform import from_origin
from shapely.geometry import box
from backend import app as api
from rasterio.warp import transform_geom
from shapely.geometry import mapping

@pytest.fixture
def scene(monkeypatch,tmp_path):
    prof=dict(crs='EPSG:32649',transform=from_origin(500000,4300000,10,10),width=20,height=20)
    g=transform_geom('EPSG:32649','EPSG:4326',mapping(box(500000,4299800,500100,4300000)))
    monkeypatch.setattr(api.projects_mod,'list_zones',lambda *a,**kw:[dict(zone_id='left',name='left',geojson=g)])
    x=np.ones((20,20),dtype='float32')
    arr={('before','NDVI'):x*.6,('after','NDVI'):x*.2,('before','BSI'):x*.1,('after','BSI'):x*.4}
    monkeypatch.setattr(api,'compute_array',lambda sid,idx,**kw:(arr[('before' if sid=='A' else 'after',idx)],prof))
    monkeypatch.setattr(api,'_mining_out_dir',lambda *a:str(tmp_path))
    monkeypatch.setattr(api,'load_scenes',lambda:[dict(scene_id='A',date='2025-04-14'),dict(scene_id='B',date='2025-10-28')])
    return TestClient(api.app),dict(project_id='demo',before_scene='A',after_scene='B',indices=['NDVI','BSI'],config={'evidence':False})

def test_project_zonal_utm(scene):
    client,body=scene
    body['specs']=[dict(period=p,scene_id=s,indices=body['indices']) for p,s in [('before','A'),('after','B')]]
    r=client.post('/api/mining/v15/zonal-stats',json=body)
    assert r.status_code==200,r.text[:180]
    counts=[v['valid_pixels'] for v in r.json()['report']['records']]
    print('zonal HTTP',r.status_code,counts)
    assert counts==[200]*4


