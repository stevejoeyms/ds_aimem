import json,os,sys,struct
from unittest import mock
from pathlib import Path
pkg=Path(sys.argv[1]);home=Path(sys.argv[2]);up=Path(os.environ['AIMEM_UPSTREAM_SOURCE'])
for part in ('','win32','win32/lib','Pythonwin'):
 import site;site.addsitedir(str(pkg/'vendor'/part))
d=pkg/'vendor'/'pywin32_system32'
if d.is_dir():os.add_dll_directory(d)
sys.path[:0]=[str(pkg),str(pkg/'src'),str(up/'src')]
from aimem.config import Config
from aimem.db import connect,init_db
from aimem.ledger import MemoryStore
from aimem.embed import LOCAL_BGE_DIM,LOCAL_BGE_SPACE
from aimem.scheduler import refresh_local_index
import plugin_runtime as pr
cfg=Config.load();assert cfg.home==home;cfg.embedding={'provider':'local-bge','enabled':True}
c=connect(cfg.db_path);init_db(c);store=MemoryStore(c)
mid,inserted,status=store.add_memory(subject='canary-user',predicate='preference',value='prefers compact technical responses',scope='proj',source_type='manual',status='active');assert inserted and status=='active'
blob=struct.pack('<%df'%LOCAL_BGE_DIM,*([0.001]*LOCAL_BGE_DIM))
c.execute('INSERT INTO memory_embedding(memory_id,model,dim,vec) VALUES(?,?,?,?)',(mid,LOCAL_BGE_SPACE+'bge-small-zh-v1.5-q8_0.gguf',LOCAL_BGE_DIM,blob));c.commit();c.close()
assert not pr._has_unembedded_active(cfg)
# Existing complete local index must avoid llama-server discovery/spawn and endpoint calls.
with mock.patch.object(pr,'local_embedding',side_effect=AssertionError('server should not start')):
 report=pr._sync_and_record(cfg,provider='',model='')
assert report['status']=='ok' and report['vector_index_ready'] is True and report['outcome']=='no_change',report
assert report['embedding']=={'status':'ok','count':0,'new':0},report['embedding']
c=connect(cfg.db_path);rows=c.execute('SELECT memory_id,model,dim,vec FROM memory_embedding').fetchall();c.close()
assert len(rows)==1 and rows[0]['memory_id']==mid and rows[0]['dim']==LOCAL_BGE_DIM and len(rows[0]['vec'])==LOCAL_BGE_DIM*4
print(json.dumps({'isolated_profile':True,'local_512d_index_seeded':True,'no_unembedded_memories':True,'server_start_forbidden_and_skipped':True,'sync_status':report['status'],'outcome':report['outcome'],'index_ready':report['vector_index_ready'],'index_new':report['embedding']['new'],'cached_vectors_preserved':len(rows)}))
