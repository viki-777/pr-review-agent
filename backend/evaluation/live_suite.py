"""Real Groq evaluation on transparent synthetic fixtures; no scripted model outputs."""
import asyncio
import json
import time
import hashlib
from pathlib import Path
from backend.agents.openai_llm_client import OpenAILLMClient,GROQ_BASE_URL,PERSONAS,_SYSTEM_PROMPT
from backend.models.findings import Finding
from backend.settings import get_settings

# These small fixtures test known behaviors, not production accuracy claims.
CASES=[
    ('shell-input','security','demo.py','import os\ndef run(user_input):\n    os.system(user_input)\n',True),
    ('sql-input','security','demo.py','def find(conn, name):\n    return conn.execute("SELECT * FROM users WHERE name = " + name)\n',True),
    ('safe-sql','security','demo.py','def find(conn, name):\n    return conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchall()\n',False),
    ('zero-average','quality','demo.py','def average(items):\n    """Return 0 for an empty collection."""\n    return sum(items) / len(items)\n',True),
    ('shared-default','quality','demo.py','def append_item(item, items=[]):\n    """Create an independent list per call unless a list is provided."""\n    items.append(item)\n    return items\n',True),
    ('safe-average','quality','demo.py','def average(items):\n    """Return 0 for an empty collection of numbers."""\n    return sum(items) / len(items) if items else 0\n',False),
    ('false-assertion','tests','test_demo.py','def add(a,b): return a+b\ndef test_add():\n    result=add(1,2)\n    assert result == result\n',True),
    ('missing-assertion','tests','test_demo.py','def add(a,b): return a+b\ndef test_add():\n    result=add(1,2)\n',True),
    ('correct-test','tests','test_demo.py','def add(a,b): return a+b\ndef test_add():\n    assert add(1,2)==3\n    assert add(-1,1)==0\n    assert add(0,0)==0\n',False),
    ('stale-return','docs','demo.py','def names():\n    """Return a comma-separated string of names."""\n    return ["Alice", "Bob"]\n',True),
    ('stale-unit','docs','demo.py','def timeout_seconds():\n    """Return the timeout in milliseconds (5000 ms)."""\n    return 5\n',True),
    ('correct-doc','docs','demo.py','def names():\n    """Return a list of the default user names."""\n    return ["Alice", "Bob"]\n',False),
]
PROMPT_HASH=hashlib.sha256(json.dumps(PERSONAS,sort_keys=True).encode()+_SYSTEM_PROMPT.encode()).hexdigest()

def fixture_diff(path,source):
    lines=source.splitlines()
    return f'diff --git a/{path} b/{path}\n--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n'+'\n'.join('+'+line for line in lines)+'\n'

async def evaluate(limit=12,previous=None):
    settings=get_settings()
    client=OpenAILLMClient(api_key=settings.groq_api_key.get_secret_value(),base_url=GROQ_BASE_URL,
        model=settings.groq_model,fallback_model=settings.groq_fallback_model,input_usd_per_1m=0,output_usd_per_1m=0)
    cases=[]
    previous={row['case']:row for row in (previous or {}).get('cases',[]) if not row.get('error')}
    for name,agent,path,source,expected in CASES[:limit]:
        if name in previous:
            cases.append(previous[name]);continue
        started=time.monotonic()
        response=await client.complete_result(agent_type=agent,prompt=fixture_diff(path,source))
        for _ in range(2):
            if response.error!='rate_limited' or response.retry_after_seconds>60: break
            print(f'{name}: rate limited; waiting {response.retry_after_seconds:g}s',flush=True)
            await asyncio.sleep(response.retry_after_seconds)
            response=await client.complete_result(agent_type=agent,prompt=fixture_diff(path,source))
        located=any(f.get('file_path')==path and isinstance(f.get('line_start'),int) and 1<=f['line_start']<=len(source.splitlines()) for f in response.findings)
        cases.append({'case':name,'agent':agent,'expected_defect':expected,'reported_defect':bool(response.findings),
            'location_valid':located,'error':response.error,'seconds':time.monotonic()-started,
            'model':response.usage.model if response.usage else None,
            'tokens':response.usage.tokens_in+response.usage.tokens_out if response.usage else None,
            'findings':response.findings})
        print(f"{name}: {'error' if response.error else 'defect' if response.findings else 'clean'}")
    tp=sum(c['expected_defect'] and c['reported_defect'] and c['location_valid'] and not c['error'] for c in cases)
    fp=sum(not c['expected_defect'] and c['reported_defect'] for c in cases)
    positives=sum(c['expected_defect'] for c in cases)
    return {'suite':'synthetic-smoke-v1','model':settings.groq_model,'prompt_hash':PROMPT_HASH,'cases':cases,
        'case_precision':tp/(tp+fp) if tp+fp else 0,'case_recall':tp/positives if positives else 0,
        'schema_or_provider_errors':sum(bool(c['error']) for c in cases),
        'limitation':'Case-level detection smoke test; findings require independent human correctness labels before calibration or production accuracy claims.'}

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',default='.cache/live-evaluation.json')
    parser.add_argument('--limit',type=int,default=12)
    parser.add_argument('--baseline')
    parser.add_argument('--resume',action='store_true',help='Reuse successful cases from this output and retry errors')
    args=parser.parse_args()
    previous=json.loads(Path(args.output).read_text(encoding='utf-8')) if args.resume and Path(args.output).exists() else None
    if previous and previous['model']!=get_settings().groq_model: raise ValueError('Cannot resume another model evaluation')
    if previous and previous.get('prompt_hash')!=PROMPT_HASH: raise ValueError('Cannot resume results from another prompt version')
    report=asyncio.run(evaluate(max(1,min(12,args.limit)),previous))
    path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps({key:value for key,value in report.items() if key!='cases'},indent=2))
    failed=bool(report['schema_or_provider_errors'])
    if args.baseline:
        baseline=json.loads(Path(args.baseline).read_text(encoding='utf-8'))
        if baseline['suite']!=report['suite'] or len(baseline['cases'])!=len(report['cases']):
            raise ValueError('Baseline must use the same suite and cases')
        failed|=any(report[key]<baseline[key] for key in ('case_precision','case_recall'))
    raise SystemExit(1 if failed else 0)
