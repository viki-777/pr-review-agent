import asyncio
import io
import json
import uuid
import zipfile
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from backend.agents.aggregator import aggregate_findings
from backend.agents.fake_llm_client import FakeLLMClient
from backend.models.findings import Finding
from backend.hitl.gate import decide_route
from backend.data.chunking import chunk_source
from backend.integrations.review_format import right_lines,format_review
from backend.integrations.github_client import GitHubReviewClient
from backend.job_queue.diff_fetcher import GitHubDiffFetcher,StaleReview
from backend.orchestrator.graph import build_graph
from backend.models.results import CompletionResult
from backend.data.github_ingestion import _archive_files

def finding(**overrides):
    return Finding(**{"agent_type":"security","severity":"CRITICAL","category":"injection","summary":"Unsafe shell input",
        "file_path":"a.py","line_start":2,"line_end":2,"confidence":.5,"rationale":"User input reaches shell",**overrides})

def test_critical_signal_survives_confident_unrelated_finding():
    result=aggregate_findings([finding(),finding(agent_type="quality",severity="LOW",category="style",confidence=.99)])
    assert len(result['findings'])==2
    assert decide_route(result['findings'],.99,'diff',.95)[0] is False

def test_exact_duplicate_keeps_highest_severity_and_both_sources():
    result=aggregate_findings([finding(),finding(agent_type="quality",severity="LOW",confidence=.99)])
    assert len(result['findings'])==1
    assert result['findings'][0].severity=='CRITICAL'
    assert set(result['findings'][0].source_agents)=={'quality','security'}

def test_failed_security_is_not_a_clean_review():
    class Client(FakeLLMClient):
        async def complete_result(self,*,agent_type,prompt):
            return CompletionResult(error="provider_unavailable" if agent_type=='security' else None)
    async def run():
        graph=build_graph(hooks={"llm_client":Client()})
        return await graph.ainvoke({"review_id":str(uuid.uuid4()),"diff":"diff","file_paths":[]})
    result=asyncio.run(run())
    assert 'security:provider_unavailable' in result['review_blockers']
    assert decide_route([finding(severity='LOW')],1,'diff',.95,result['review_blockers'])==(False,'incomplete_review')

@pytest.mark.parametrize('overrides',[{'line_start':0},{'line_end':1},{'file_path':'../key'},{'file_path':'C:/key'}])
def test_invalid_finding_locations_are_rejected(overrides):
    with pytest.raises(ValidationError): finding(**overrides)

def test_new_categories_are_preserved():
    assert finding(category='null_dereference').category=='null-dereference'

def test_ast_symbols_and_long_lines_are_bounded():
    chunks=chunk_source('a.py','def hello():\n    return 1\n\ndef world():\n    return 2\n')
    assert {c.symbol for c in chunks}>={'hello','world'}
    assert all(len(c.content)<=100 for c in chunk_source('a.txt','a'*1001,100))

def test_inline_comments_stay_inside_actual_diff():
    diff='diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n first\n-old\n+new\n'
    assert right_lines(diff)=={'a.py':{1,2}}
    body,comments=format_review([finding(),finding(file_path='missing.py')],diff,'marker')
    assert len(comments)==1 and comments[0]['line']==2
    assert 'missing.py' in body

def test_github_timeout_reconciles_accepted_review_without_second_post():
    counts={'post':0,'get':0}
    def handle(request):
        if request.method=='POST':
            counts['post']+=1
            raise httpx.ReadTimeout('lost response',request=request)
        counts['get']+=1
        return httpx.Response(200,json=[{'id':42,'body':'marker'}] if counts['post'] else [])
    client=GitHubReviewClient(token='fake',transport=httpx.MockTransport(handle))
    assert asyncio.run(client.post_review('x/y',1,'marker',marker='marker'))['id']==42
    assert counts['post']==1

def test_stale_sha_prevents_diff_fetch():
    def handle(request): return httpx.Response(200,json={'state':'open','head':{'sha':'b'*40}})
    client=GitHubDiffFetcher(token='fake',transport=httpx.MockTransport(handle))
    with pytest.raises(StaleReview): asyncio.run(client.fetch('x/y',1,'a'*40))

def test_operator_api_rejects_missing_auth():
    from backend.api.webhook import app
    assert TestClient(app).get('/operator/reviews').status_code==401

def test_queue_outage_is_not_acknowledged(monkeypatch):
    from backend.tests.test_webhook_ingress import BODY,SECRET,_sign
    from backend.api.webhook import app
    monkeypatch.setenv('GITHUB_WEBHOOK_SECRET',SECRET)
    monkeypatch.setattr('backend.webhook_receiver.router.accept',AsyncMock(side_effect=ConnectionError()))
    response=TestClient(app).post('/webhook',content=BODY,headers={'x-hub-signature-256':_sign(BODY),'x-github-delivery':'retry-me'})
    assert response.status_code==503

def test_github_archive_is_filtered_without_a_local_clone():
    payload=io.BytesIO()
    with zipfile.ZipFile(payload,'w') as archive:
        archive.writestr('owner-repo-sha/backend/app.py','def run():\n    return 1\n')
        archive.writestr('owner-repo-sha/frontend/app.ts','export const ok = true')
        archive.writestr('owner-repo-sha/.env','SECRET=do-not-index')
        archive.writestr('owner-repo-sha/node_modules/pkg/index.js','ignored')
        archive.writestr('owner-repo-sha/image.png',b'not source')
    assert _archive_files(payload.getvalue()) == {
        'backend/app.py':'def run():\n    return 1\n',
        'frontend/app.ts':'export const ok = true',
    }

def test_repository_index_failure_remains_a_review_blocker():
    async def run():
        graph=build_graph(hooks={'llm_client':FakeLLMClient()})
        return await graph.ainvoke({'review_id':str(uuid.uuid4()),'diff':'diff','file_paths':[],
            'preflight_blockers':['repository_index:TimeoutError']})
    result=asyncio.run(run())
    assert 'repository_index:TimeoutError' in result['review_blockers']

def test_real_worker_indexes_github_base_commit_before_review(monkeypatch):
    from backend.job_queue import arq_worker
    fetcher=GitHubDiffFetcher(token='fake')
    fetcher.base_sha='b'*40
    fetcher.fetch=AsyncMock(return_value=('diff --git a/a.py b/a.py',['a.py']))
    index=AsyncMock(return_value=3)
    monkeypatch.setattr('backend.data.github_ingestion.ensure_github_snapshot',index)
    monkeypatch.setattr(arq_worker,'_diff_fetcher',fetcher)
    class Engine:
        async def run(self,review_id,state): return state
    monkeypatch.setattr(arq_worker,'_engine',Engine())
    result,_=asyncio.run(arq_worker._execute(str(uuid.uuid4()),'owner/repo',7,'h'*40))
    index.assert_awaited_once_with('owner/repo','b'*40)
    assert result['index_revision']=='b'*40
    assert result['preflight_blockers']==[]
