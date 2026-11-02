"""Fetch a bounded diff while checking that the PR is still on the requested commit."""
import os
import re
from typing import Protocol
import httpx

_PATH_RE = re.compile(r"^\+\+\+ b/(.+)$",re.MULTILINE)
class StaleReview(Exception): pass
class DiffTooLarge(Exception): pass
class DiffFetcher(Protocol):
    async def fetch(self,repo:str,pr_number:int) -> tuple[str,list[str]]: ...

class GitHubDiffFetcher:
    def __init__(self,token=None,timeout=15,transport=None):
        self._token = token
        self._timeout,self._transport = timeout,transport

    async def fetch(self,repo,pr_number,head_sha=None):
        from backend.integrations.github_auth import github_token
        token = self._token or await github_token(repo)
        headers = {"Accept":"application/vnd.github+json","Authorization":f"Bearer {token}"}
        url = f"https://api.github.com/repos/{repo}/pulls/{pr_number}"
        async with httpx.AsyncClient(timeout=self._timeout,transport=self._transport) as client:
            async def verify():
                response = await client.get(url,headers=headers)
                response.raise_for_status()
                pr = response.json()
                self.base_sha = pr.get("base",{}).get("sha")
                if pr.get("state") != "open" or pr.get("draft") or (head_sha and pr["head"]["sha"] != head_sha):
                    raise StaleReview()
            await verify()
            data = bytearray()
            async with client.stream("GET",url,headers={**headers,"Accept":"application/vnd.github.v3.diff"}) as response:
                response.raise_for_status()
                async for part in response.aiter_bytes():
                    data.extend(part)
                    if len(data)>512_000: raise DiffTooLarge()
            await verify()
        diff = data.decode("utf-8",errors="replace")
        if not diff.strip(): raise ValueError("Empty PR diff")
        return diff,_PATH_RE.findall(diff)

class FakeDiffFetcher:
    def __init__(self,diff="",file_paths=None): self._diff,self._file_paths=diff,list(file_paths or [])
    async def fetch(self,repo,pr_number): return self._diff,self._file_paths
