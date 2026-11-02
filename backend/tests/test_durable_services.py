"""Integration checks use disposable PostgreSQL/Redis; no GitHub or model network calls."""
import asyncio
import os
import uuid
from unittest.mock import AsyncMock
import asyncpg
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from backend.job_queue.store import accept,run_id,dispatch_pending
from backend.models.webhook import WebhookEvent
from backend.orchestrator.langgraph_engine import LangGraphWorkflowEngine
from backend.agents.fake_llm_client import FakeLLMClient
from backend.integrations.github_client import FakeGitHubClient
from backend.hitl.gate import route_review,decide_review
from backend.data.ingestion import ingest_file,ingest_repo,ingest_snapshot
from backend.memory.tiger_client import TigerMemoryClient
from backend.economics.ledger import reserve,settle
from backend.economics.budget import BudgetExceededError

pytestmark=pytest.mark.integration

async def connect(): return await asyncpg.connect(os.environ['TIGER_DATABASE_URL'])
async def cleanup(identity):
    conn=await connect()
    try:
        for table,column in [('github_check_updates','review_id'),('review_decisions','review_id'),('hitl_reviews','review_id'),('finding_records','review_id'),('pr_review_records','id'),('webhook_receipts','review_id'),('review_jobs','id'),('budget_reservations','review_id'),('agent_events','review_id')]:
            await conn.execute(f'DELETE FROM {table} WHERE {column}=$1',identity)
        for table in ('checkpoint_writes','checkpoint_blobs','checkpoints'):
            await conn.execute(f'DELETE FROM {table} WHERE thread_id=$1',str(identity))
    finally: await conn.close()

def test_concurrent_acceptance_has_one_job_and_distinct_delivery_receipts():
    async def run():
        repo=f'test/{uuid.uuid4().hex}'
        event=WebhookEvent.model_validate({'action':'opened','repository':{'full_name':repo},'pull_request':{'number':1,'head':{'sha':'a'*40}}})
        identity=run_id(repo,1,'a'*40)
        delivery=str(uuid.uuid4())
        try:
            results=await asyncio.gather(*(accept(delivery,event) for _ in range(5)))
            assert sum(results)==1
            await accept(str(uuid.uuid4()),event)
            conn=await connect()
            try:
                assert await conn.fetchval('SELECT count(*) FROM review_jobs WHERE id=$1',identity)==1
                assert await conn.fetchval('SELECT count(*) FROM webhook_receipts WHERE review_id=$1',identity)==2
            finally: await conn.close()
        finally: await cleanup(identity)
    asyncio.run(run())

def test_failed_dispatch_keeps_durable_pending_job(monkeypatch):
    monkeypatch.setattr('backend.job_queue.arq_worker.enqueue_review',AsyncMock(side_effect=ConnectionError()))
    async def run():
        repo=f'test/{uuid.uuid4().hex}'
        event=WebhookEvent.model_validate({'action':'opened','repository':{'full_name':repo},'pull_request':{'number':1,'head':{'sha':'a'*40}}})
        identity=run_id(repo,1,'a'*40)
        try:
            await accept(str(uuid.uuid4()),event)
            with pytest.raises(ConnectionError): await dispatch_pending({})
            conn=await connect()
            try: assert await conn.fetchval('SELECT status FROM review_jobs WHERE id=$1',identity)=='pending'
            finally: await conn.close()
        finally: await cleanup(identity)
    asyncio.run(run())

def test_worker_exhaustion_becomes_visible_dead_letter(monkeypatch):
    from backend.job_queue import arq_worker
    monkeypatch.setattr(arq_worker,'_execute',AsyncMock(side_effect=TimeoutError()))
    async def run():
        identity=uuid.uuid4()
        try:
            results=[await arq_worker.run_review_job({},str(identity),f'test/{identity.hex}',1,'a'*40) for _ in range(3)]
            assert [r['status'] for r in results]==['retry','retry','dead']
        finally: await cleanup(identity)
    asyncio.run(run())

def test_postgres_restart_resumes_completed_specialists_and_human_interrupt():
    async def run():
        identity=uuid.uuid4()
        hooks={'llm_client':FakeLLMClient(),'fail_once':{'docs':True},'calls':{}}
        try:
            async with AsyncPostgresSaver.from_conn_string(os.environ['TIGER_DATABASE_URL']) as saver:
                engine=LangGraphWorkflowEngine(checkpointer=saver,hooks=hooks,human_gate=True)
                with pytest.raises(RuntimeError):
                    await engine.run(str(identity),{'review_id':str(identity),'diff':'diff','file_paths':[]})
            async with AsyncPostgresSaver.from_conn_string(os.environ['TIGER_DATABASE_URL']) as saver:
                restarted=LangGraphWorkflowEngine(checkpointer=saver,hooks=hooks,human_gate=True)
                result=await restarted.run_or_resume(str(identity),{})
                assert hooks['calls']=={'security':1,'quality':1,'tests':1,'docs':2}
                assert result['aggregated']==[]
                completed=await restarted.human_decision(str(identity),'reject')
                assert completed['human_decision']=='reject'
        finally: await cleanup(identity)
    asyncio.run(run())

def test_concurrent_human_approval_posts_once_and_audits_actor():
    async def run():
        identity=uuid.uuid4()
        client=FakeGitHubClient()
        try:
            await route_review(identity,'test/human',1,'a'*40,'diff',[],0,client)
            results=await asyncio.gather(*(decide_review(identity,'approve','tester','Reviewed manually',client) for _ in range(3)))
            assert results==['posted']*3 and len(client.calls)==1
            assert client.calls[0]['commit_id']=='a'*40
            conn=await connect()
            try: assert await conn.fetchval('SELECT actor FROM review_decisions WHERE review_id=$1',identity)=='tester'
            finally: await conn.close()
        finally: await cleanup(identity)
    asyncio.run(run())

class LocalStub:
    model_id='test-embedding@v1'
    def __init__(self): self.calls=0
    async def embed(self,texts):
        self.calls+=1
        return [[1.0]+[0.0]*383 for _ in texts]

def test_incremental_index_replaces_shrinking_empty_and_deleted_files(tmp_path):
    async def run():
        repo=f'test/{uuid.uuid4().hex}'
        embed=LocalStub()
        conn=await connect()
        try:
            assert await ingest_file(repo,'a.py','def one():\n return 1\ndef two():\n return 2',embed)==2
            assert await ingest_file(repo,'a.py','def one():\n return 1',embed)==1
            calls=embed.calls
            assert await ingest_file(repo,'a.py','def one():\n return 1',embed)==0
            assert embed.calls==calls
            assert await conn.fetchval('SELECT count(*) FROM local_code_chunks WHERE repo=$1',repo)==1
            await ingest_file(repo,'a.py','',embed)
            assert await conn.fetchval('SELECT count(*) FROM local_code_chunks WHERE repo=$1',repo)==0
            (tmp_path/'b.py').write_text('x=1')
            await ingest_repo(repo,tmp_path,embed)
            (tmp_path/'b.py').unlink()
            await ingest_repo(repo,tmp_path,embed)
            assert await conn.fetchval('SELECT count(*) FROM local_code_chunks WHERE repo=$1',repo)==0
        finally:
            await conn.execute('DELETE FROM local_code_chunks WHERE repo=$1',repo)
            await conn.execute('DELETE FROM local_file_index WHERE repo=$1',repo)
            await conn.close()
    asyncio.run(run())

def test_remote_snapshot_is_revision_bound_and_prunes_deleted_files():
    async def run():
        repo=f'test/{uuid.uuid4().hex}'
        embed=LocalStub()
        conn=await connect()
        try:
            assert await ingest_snapshot(repo,{'a.py':'x=1','deleted.py':'y=2'},embed,'a'*40)==2
            assert await ingest_snapshot(repo,{'a.py':'x=1'},embed,'b'*40)==0
            assert await conn.fetchval('SELECT revision FROM repository_snapshots WHERE repo=$1',repo)=='b'*40
            assert await conn.fetchval('SELECT count(*) FROM local_code_chunks WHERE repo=$1',repo)==1
        finally:
            await conn.execute('DELETE FROM local_code_chunks WHERE repo=$1',repo)
            await conn.execute('DELETE FROM local_file_index WHERE repo=$1',repo)
            await conn.execute('DELETE FROM repository_snapshots WHERE repo=$1',repo)
            await conn.close()
    asyncio.run(run())

def test_budget_reservations_prevent_parallel_overspend():
    async def run():
        identity=uuid.uuid4()
        try:
            results=await asyncio.gather(*(reserve(identity,'security',.6,1) for _ in range(2)),return_exceptions=True)
            assert sum(isinstance(r,BudgetExceededError) for r in results)==1
            reservation=next(r for r in results if isinstance(r,uuid.UUID))
            await settle(reservation,0)
            assert isinstance(await reserve(identity,'quality',.6,1),uuid.UUID)
        finally: await cleanup(identity)
    asyncio.run(run())
