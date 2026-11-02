"""Explicit live smoke check with synthetic code only; never writes to GitHub."""
import asyncio
import json
import os
import time
from pathlib import Path
from backend.memory.local_embedder import LocalEmbeddingClient
from backend.agents.openai_llm_client import OpenAILLMClient,GROQ_BASE_URL
from backend.settings import get_settings

async def smoke(use_groq=False):
    result={}
    started=time.monotonic()
    embed=LocalEmbeddingClient()
    vectors=await embed.embed(['Validate the webhook signature using HMAC','Verify webhook message authenticity','A blue bicycle by the river'])
    similarity=lambda a,b:sum(x*y for x,y in zip(a,b,strict=True))
    related,unrelated=similarity(vectors[0],vectors[1]),similarity(vectors[0],vectors[2])
    result['embeddings']={'model':embed.model_id,'dimensions':len(vectors[0]),'related_similarity':related,'unrelated_similarity':unrelated,'seconds':time.monotonic()-started}
    if related<=unrelated: raise RuntimeError('Local semantic smoke check failed')
    if use_groq:
        settings=get_settings()
        client=OpenAILLMClient(api_key=settings.groq_api_key.get_secret_value(),base_url=GROQ_BASE_URL,
            model=settings.groq_model,fallback_model=settings.groq_fallback_model,input_usd_per_1m=0,output_usd_per_1m=0)
        diff='diff --git a/demo.py b/demo.py\n--- a/demo.py\n+++ b/demo.py\n@@ -0,0 +1,3 @@\n+import os\n+def run(user_input):\n+    os.system(user_input)\n'
        response=await client.complete_result(agent_type='security',prompt=diff)
        result['groq']={'model':response.usage.model if response.usage else None,'error':response.error,'findings':len(response.findings),'tokens_in':response.usage.tokens_in if response.usage else None,'tokens_out':response.usage.tokens_out if response.usage else None}
        if response.error: print(json.dumps(result,indent=2)); raise SystemExit(1)
    print(json.dumps(result,indent=2))
    output=Path('.cache')/'smoke-results.json'
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(result,indent=2),encoding='utf-8')

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--groq',action='store_true')
    asyncio.run(smoke(parser.parse_args().groq))
