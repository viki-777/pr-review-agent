"""Short-lived installation tokens, with personal-token support for local use."""
import os
import time
from pathlib import Path
import httpx
import jwt

async def github_token(repo: str) -> str:
    app_id = os.getenv("GITHUB_APP_ID")
    key_path = os.getenv("GITHUB_APP_PRIVATE_KEY_PATH")
    if not app_id or not key_path:
        token = os.getenv("GITHUB_TOKEN", "")
        if not token:
            raise ValueError("Configure GITHUB_TOKEN or GitHub App credentials")
        return token
    now = int(time.time())
    signed = jwt.encode({"iat":now-60,"exp":now+540,"iss":app_id},Path(key_path).read_bytes(),algorithm="RS256")
    async with httpx.AsyncClient(timeout=15) as client:
        headers = {"Authorization":f"Bearer {signed}","Accept":"application/vnd.github+json"}
        installation = await client.get(f"https://api.github.com/repos/{repo}/installation",headers=headers)
        installation.raise_for_status()
        response = await client.post(f"https://api.github.com/app/installations/{installation.json()['id']}/access_tokens",headers=headers)
        response.raise_for_status()
        return response.json()["token"]
