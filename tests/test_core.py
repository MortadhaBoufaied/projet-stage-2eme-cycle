import pandas as pd,tempfile
from src.services.schemas import template_bytes
from src.services.validation import validate
from src.ml.metrics import classification,regression
from src.api.analyses import filter_frame

def test_template_headers():assert b'client_id' in template_bytes('credit') and b'store_id' in template_bytes('forecast')
def test_validation_missing():
 _,r=validate(pd.DataFrame({'x':[1]}),'credit');assert not r.valid and r.errors
def test_validation_age():
 row={'client_id':'1','LIMIT_BAL':1,'AGE':500,'EDUCATION':1,'MARRIAGE':1,**{f'PAY_{i}':0 for i in [0,2,3,4,5,6]},**{f'BILL_AMT{i}':1 for i in range(1,7)},**{f'PAY_AMT{i}':1 for i in range(1,7)}}
 _,r=validate(pd.DataFrame([row]*20),'credit');assert not r.valid
def test_metrics_safe():
 m=classification([0,0],[.1,.2]);assert m['roc_auc'] is None
 r=regression([0,1],[0,1]);assert r['wape']==0
def test_filtered_export():
    d=pd.DataFrame({"risk_tier":["HIGH","LOW"],"risk_score":[0.9,0.1]})
    assert len(filter_frame(d,tiers=["high"]))==1
