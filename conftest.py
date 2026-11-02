"""Set test mode before any backend import."""
import os
os.environ["PR_REVIEW_ENV"] = "test"
for name in ("GROQ_API_KEY","OPENAI_API_KEY","GITHUB_TOKEN","GITHUB_APP_ID","GITHUB_APP_PRIVATE_KEY_PATH","HITL_API_TOKEN"):
    os.environ.pop(name,None)
os.environ["ENABLE_REAL_LLM"]="false"
os.environ["EMBEDDING_PROVIDER"]="fake"
os.environ.setdefault("TIGER_DATABASE_URL","postgresql://test:test@127.0.0.1:15432/review_test")
os.environ.setdefault("REDIS_URL","redis://127.0.0.1:16379/15")

def pytest_addoption(parser):
    parser.addoption("--integration", action="store_true", help="Use explicit disposable TEST_DATABASE_URL and TEST_REDIS_URL")
