"""Commit-bound GitHub reviews with durable-marker reconciliation and no blind POST retries."""
import os
from typing import Protocol
import httpx
from backend.integrations.github_auth import github_token
from backend.job_queue.diff_fetcher import StaleReview

class AmbiguousPost(Exception): pass
class GitHubClient(Protocol):
    async def post_review(self,repo,pr_number,body,event="COMMENT",**kwargs)->dict: ...

class GitHubReviewClient:
    def __init__(self,token=None,timeout=15,transport=None):
        self._token,self._timeout,self._transport=token,timeout,transport

    async def _headers(self,repo):
        token = self._token or await github_token(repo)
        return {"Authorization":f"Bearer {token}","Accept":"application/vnd.github+json","X-GitHub-Api-Version":"2022-11-28"}

    async def current_head(self,repo,pr_number):
        async with httpx.AsyncClient(timeout=self._timeout,transport=self._transport) as client:
            response = await client.get(f"https://api.github.com/repos/{repo}/pulls/{pr_number}",headers=await self._headers(repo))
            response.raise_for_status()
            pr=response.json()
            if pr.get("state")!="open" or pr.get("draft"): raise StaleReview()
            return pr["head"]["sha"]

    async def find_review(self,repo,pr_number,marker):
        async with httpx.AsyncClient(timeout=self._timeout,transport=self._transport) as client:
            headers=await self._headers(repo)
            for page in range(1,101):
                response=await client.get(f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews",
                    headers=headers,params={"per_page":100,"page":page})
                response.raise_for_status()
                rows=response.json()
                for row in rows:
                    if marker in (row.get("body") or ""): return row
                if len(rows)<100: return None
            raise AmbiguousPost("Review history too large to reconcile safely")

    async def post_review(self,repo,pr_number,body,event="COMMENT",*,commit_id=None,comments=None,marker=None,previous_attempt=False):
        if marker:
            existing=await self.find_review(repo,pr_number,marker)
            if existing: return existing
        if previous_attempt:
            raise AmbiguousPost("Previous posting attempt needs operator reconciliation")
        if commit_id and await self.current_head(repo,pr_number)!=commit_id: raise StaleReview()
        payload={"body":body,"event":event}
        if commit_id: payload["commit_id"]=commit_id
        if comments: payload["comments"]=comments
        async with httpx.AsyncClient(timeout=self._timeout,transport=self._transport) as client:
            try:
                response=await client.post(f"https://api.github.com/repos/{repo}/pulls/{pr_number}/reviews",
                    headers=await self._headers(repo),json=payload)
                response.raise_for_status()
                return response.json()
            except (httpx.TimeoutException,httpx.NetworkError):
                # The server may have accepted the review. The gate retains posting intent.
                if marker:
                    existing=await self.find_review(repo,pr_number,marker)
                    if existing: return existing
                raise AmbiguousPost("GitHub write outcome unknown") from None

    async def check_run(self,repo,head_sha,review_id,conclusion,summary):
        if os.getenv("GITHUB_CHECKS_ENABLED","false").lower()!="true": return None
        headers=await self._headers(repo)
        async with httpx.AsyncClient(timeout=self._timeout,transport=self._transport) as client:
            response=await client.get(f"https://api.github.com/repos/{repo}/commits/{head_sha}/check-runs",
                headers=headers,params={"check_name":"AI PR Review","per_page":100})
            response.raise_for_status()
            existing=next((r for r in response.json().get("check_runs",[]) if r.get("external_id")==review_id),None)
            data={"name":"AI PR Review","head_sha":head_sha,"external_id":review_id,
                  "status":"completed","conclusion":conclusion,"output":{"title":"AI PR Review","summary":summary[:60000]}}
            if existing:
                response=await client.patch(f"https://api.github.com/repos/{repo}/check-runs/{existing['id']}",headers=headers,json=data)
            else:
                response=await client.post(f"https://api.github.com/repos/{repo}/check-runs",headers=headers,json=data)
            response.raise_for_status()
            return response.json()

class FakeGitHubClient:
    def __init__(self): self.calls=[]
    async def post_review(self,repo,pr_number,body,event="COMMENT",**kwargs):
        self.calls.append({"repo":repo,"pr_number":pr_number,"body":body,"event":event,**kwargs})
        return {"id":len(self.calls)}
