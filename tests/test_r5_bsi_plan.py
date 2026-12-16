import pytest
from backend.downloader import jobs

@pytest.mark.parametrize('src,q,v', [('sentinel','scl','L2A'),('landsat','qa','L2SP')])
@pytest.mark.parametrize('indices', [['BSI'], ['NDVI','FVC','BSI']])
def test_bsi_download_plan(tmp_path,src,q,v,indices):
    prod={'source':src,'product_id':'demo'}
    cached={}
    for b in ['red','nir',q]:
        p=tmp_path/b
        p.write_bytes(b'fixture')
        key=jobs.asset_key(src,'demo',v,b,jobs.RESOLUTION_M[src][b])
        cached[key]={'path':str(p),'key':key}
    plan=jobs.build_asset_plan(indices,prod,cached,version=v,quality_kind=q,dest_root=str(tmp_path))
    print(src,indices,plan['necessary'],plan['need_download'])
    assert {'blue','swir1'} <= set(plan['need_download'])
    assert {'red','nir','blue','swir1',q} <= set(plan['necessary'])
    assert not {'red','nir',q}.intersection(plan['need_download'])
