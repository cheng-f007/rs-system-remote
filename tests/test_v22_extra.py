"""放入 V2.2 隔离副本 tests 目录，以 pytest 运行。全部使用合成数据。"""
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_review_f07_flow_chain import f07_env,_mk_run,_fake_io,appmod
from test_review_f05_download_quality import f05_env,_run_ctx
from fastapi.testclient import TestClient
from backend import flow as f
from backend.downloader import jobs


def execute(env,period,sid):
    r=_mk_run(env,period,sid,force=True)
    return f.run_flow(r['run_id'],_fake_io(sid))


def confirm(r):
    rid=next(s for s in r['steps'] if s['step']=='report')['outputs']['report_id']
    c=TestClient(appmod.app)
    assert c.post(f'/api/reports/{rid}/confirm',json={'reviewer':'demo'}).json()['status']=='confirmed'
    return c.get(f'/api/reports/{rid}').json()


def test_v22_approved_run(f07_env):
    a=execute(f07_env,'2025-01','F07_BEFORE')
    confirm(a)
    b=execute(f07_env,'2025-01','F07_BEFORE')
    r=_mk_run(f07_env,'2025-02','F07_AFTER',force=True)
    chosen,_=f._previous_run_with_results(r)
    assert chosen['run_id']==a['run_id'], (a['run_id'],b['run_id'],chosen['run_id'])


def test_v22_retry_across_steps(f07_env):
    r=_mk_run(f07_env,'2025-01','F07_BEFORE',force=True)
    r['policy'].update(candidate_replace=True,max_replace=1)
    f._write_run(r)
    ad=_fake_io('F07_BEFORE')
    del ad['download']
    ad['select']=lambda ctx:dict(product={'id':'A'},alternatives=[{'id':'B'},{'id':'C'}])
    ad['quality']=lambda ctx:dict(error='quality failure')
    seen=[]
    def ensure(ctx,prod,cfg):
        seen.append(prod['id'])
        return dict(ok=False,error='download failure') if prod['id']=='A' else dict(ok=True,scene_id=prod['id'])
    with patch.object(f,'_ensure_product_assets',side_effect=ensure):
        f.run_flow(r['run_id'],ad)
    assert seen==['A','B'],seen


def test_v22_missing_band_after_download(f05_env):
    ctx,prod=_run_ctx(['NDVI'])
    cfg=ctx['run']['config']
    original=jobs.download_sentinel
    def incomplete(*args,**kwargs):
        result=original(*args,**kwargs)
        Path(result['bands']['red']).unlink()
        return result
    with patch.object(jobs,'download_sentinel',side_effect=incomplete):
        out=f._ensure_product_assets(ctx,prod,cfg)
    assert not out.get('ok'),out['plan']['need_download']


def test_v22_report_link(f07_env):
    r=execute(f07_env,'2025-01','F07_BEFORE')
    rep=confirm(r)
    row=rep['payload']['indices']['FVC']
    expected=Path(row['tif']).read_bytes()
    from backend.indices import pipeline
    rr=pipeline.run_indices(['F07_BEFORE'],['FVC'],bbox=[116.3,39.937,116.302,39.94],params={},gopts={'mask':'none'})
    assert Path(rr[0]['tif']).read_bytes()!=expected
    response=TestClient(appmod.app).get(row['download_url'])
    assert response.status_code==200 and response.content==expected,(response.status_code,row['download_url'])


def test_v22_missing_version(f07_env):
    r=execute(f07_env,'2025-01','F07_BEFORE')
    confirm(r)
    response=TestClient(appmod.app).get('/api/download-result/F07_BEFORE/NDVI?run_id=nonexistent_version')
    assert response.status_code in (404,410),response.status_code

import json,zipfile,pytest

@pytest.fixture(scope='module')
def four_period_pack(tmp_path_factory):
    from tools.build_round2_four_period_pack import build
    root=tmp_path_factory.mktemp('v22sample')/'pack'
    manifest=build(str(root),clean=False)
    return root/'04_exports',manifest


def test_v22_project_id(four_period_pack):
    ex,m=four_period_pack
    rec=json.loads(next(ex.glob('复垦*.json')).read_text('utf-8-sig'))
    assert rec.get('project')==m['project']['project_id'] and rec['parcel_id']


def test_v22_pdf_in_batch(four_period_pack):
    ex,m=four_period_pack
    pdf=next(ex.glob('监测报告*.pdf')).read_bytes()
    with zipfile.ZipFile(next(ex.glob('整批*.zip'))) as z:
        assert any(z.read(n)==pdf for n in z.namelist() if n.lower().endswith('.pdf'))
