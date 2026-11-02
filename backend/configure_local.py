"""Select Groq/local embeddings without changing existing service credentials."""
import secrets
from pathlib import Path
from dotenv import dotenv_values,set_key
from backend.settings import Settings

def configure():
    root=Path(__file__).resolve().parents[1]
    path=root/'.env'
    values=dotenv_values(path)
    defaults=Settings()
    updates={
        'LLM_PROVIDER':'groq','ENABLE_REAL_LLM':'true','EMBEDDING_PROVIDER':'local',
        # Keep the existing proven model for both slots unless the operator later
        # validates a second model. This avoids hiding rate limits behind a 404.
        'GROQ_FALLBACK_MODEL':values.get('GROQ_MODEL') or defaults.groq_model,
        'EMBEDDING_MODEL':defaults.embedding_model,'EMBEDDING_REVISION':defaults.embedding_revision,
        'EMBEDDING_DIMENSIONS':'384','EMBEDDING_LOCAL_FILES_ONLY':'true',
        'COST_PER_1M_INPUT_USD':'0','COST_PER_1M_OUTPUT_USD':'0','AUTO_POST_ENABLED':'false',
    }
    for key,value in updates.items(): set_key(str(path),key,value)
    for key in ('HITL_API_TOKEN','DASHBOARD_PASSWORD'):
        if not values.get(key): set_key(str(path),key,secrets.token_urlsafe(32))
    values=dotenv_values(path)
    frontend=root/'frontend'/'.env.local'
    for key in ('TIGER_DATABASE_URL','HITL_API_TOKEN','DASHBOARD_PASSWORD','DASHBOARD_USERNAME','ALLOWED_REPOS'):
        if values.get(key): set_key(str(frontend),key,values[key])
    print('Configured Groq + local384; service credentials preserved. Dashboard credentials are in .env (not printed).')

if __name__=='__main__': configure()
