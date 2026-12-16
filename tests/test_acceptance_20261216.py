"""在项目隔离副本的 tests 目录中运行。仅使用合成影像，下载由项目夹具模拟。"""
from pathlib import Path
import sys
from unittest.mock import patch
import pytest
import rasterio
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_review_f05_download_quality import f05_env, _run_ctx
from backend import flow as f, flow_config as fc
from backend.downloader import jobs


def test_n01_backfill_must_not_use_future(tmp_path):
    path = tmp_path / 'NDVI.tif'
    import numpy as np
    with rasterio.open(path, 'w', driver='GTiff',width=4,height=4,count=1,dtype='float32',crs='EPSG:32649',transform=rasterio.transform.from_origin(500000,4100000,30,30)) as ds:
        ds.write(np.ones((4,4),dtype='float32'),1)
    def row(n,period):
        return dict(run_id=str(n),project_id='demo',seq=n,period=period,cycle='monthly',template={'id':'veg_restoration','version':1},status='success',config={'period_window':fc.period_window(period)},steps=[dict(step='process',status='success',outputs={'results':[{'index':'NDVI','tif':str(path)}]})])
    with patch.object(f,'list_runs',return_value=[row(1,'2025-01'),row(2,'2025-03')]):
        prev,_ = f._previous_run_with_results(row(3,'2025-02'))
        assert prev and prev['period']=='2025-01', prev and prev['period']


def test_n02_no_future_boundary_by_default():
    gj={'type':'Polygon','coordinates':[[[111.,37.01],[111.04,37.01],[111.04,37.04],[111.,37.04],[111.,37.01]]]}
    rows=[dict(boundary_id=str(i),version=i,kind='monitoring',bbox=[111.,37.01,111.04,37.04],geojson=gj,effective_date=d) for i,d in enumerate(['2025-05-01','2025-09-01'],1)]
    with patch.object(fc.projects_mod,'list_boundaries',return_value=rows):
        try:
            result=fc.resolve_boundary('demo',{},'2025-01-31')
        except fc.FlowConfigError:
            return
        assert not (result or {}).get('clip'), result['clip']['effective_date']


def test_n03_same_size_changed_pixel(f05_env):
    ctx,prod=_run_ctx(['NDVI'])
    cfg=ctx['run']['config']
    assert f._ensure_product_assets(ctx,prod,cfg)['ok']
    key,rec=next((k,v) for k,v in jobs.cache_all().items() if v['band']=='red')
    file=Path(rec['path'])
    size=file.stat().st_size
    with rasterio.open(file,'r+') as ds:
        a=ds.read(1)
        old=float(a[0,0])
        a[0,0]=0.75
        ds.write(a,1)
    assert file.stat().st_size==size and not jobs.cache_verify(key)['ok']
    r=f._ensure_product_assets(ctx,prod,cfg)
    if not r.get('ok'):
        assert r.get('error')
        return
    assert not r['downloads']['cached'], r['downloads']
    with rasterio.open(file) as ds:
        assert float(ds.read(1)[0,0])==pytest.approx(old)


def test_n04_fallback_disabled():
    ctx,prod=_run_ctx(['NDVI'])
    ctx['run']['policy']={'candidate_replace':False,'max_replace':0}
    ctx['outputs']={'select':{'product':prod,'alternatives':[{'id':'B'}]}}
    with patch.object(f,'_ensure_product_assets',side_effect=[{'ok':False,'error':'synthetic failure'},{'ok':True,'scene_id':'B'}]) as call:
        result=f._adapter_download(ctx)
        assert call.call_count==1 and not result.get('fallback_used'), result

from test_review_f07_flow_chain import f07_env, _mk_run, _fake_io, appmod
from fastapi.testclient import TestClient


def test_n05_distinct_period_review(f07_env):
    client=TestClient(appmod.app)
    for month in range(1,5):
        period=f'2025-{month:02d}'
        sid='F07_BEFORE' if month%2 else 'F07_AFTER'
        run=_mk_run(f07_env,period,sid,force=True)
        run['config']['period_window']=fc.period_window(period)
        f._write_run(run)
        f.run_flow(run['run_id'],_fake_io(sid))
        current=f.get_run(run['run_id'])
        if month%2: continue
        patches=next(s for s in current['steps'] if s['step']=='patches')['outputs']['patches']
        assert patches
        if month==2:
            first=patches[0]['patch_id']
            r=client.post('/api/mining/v15/patches/review',json=dict(project=run['project_id'],patches=patches,patch_id=first,action='confirmed',reason='仅2月复核',reviewer='合成测试'))
            assert r.status_code==200
        else:
            assert all(p['review_status']=='pending' for p in patches), [(p['date'],p['patch_id'],p['review_status']) for p in patches]
            assert all(p['date'] and p['patch_id']!=first for p in patches)
