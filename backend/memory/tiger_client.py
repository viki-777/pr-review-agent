"""Model-isolated vector and keyword retrieval over local or legacy indexes."""
import os
import asyncpg

def _dsn(): return os.environ["TIGER_DATABASE_URL"]
def vector_literal(embedding): return "[" + ",".join(repr(float(x)) for x in embedding) + "]"

class TigerMemoryClient:
    def __init__(self, model_id: str | None = None):
        self.model_id = model_id

    async def verify_revision(self,repo,revision):
        conn=await asyncpg.connect(_dsn(),timeout=10)
        try:
            row=await conn.fetchrow("SELECT revision,status,updated_at FROM repository_snapshots WHERE repo=$1 AND model_id=$2",repo,self.model_id)
            if not row or row['status']!='ready' or row['revision']!=revision:
                raise ValueError("Repository index is absent, changing, or on another commit")
            return row['updated_at']
        finally: await conn.close()

    async def vector_search(self, repo, embedding, top_k):
        conn = await asyncpg.connect(_dsn(), timeout=10)
        try:
            if self.model_id:
                return await conn.fetch("""SELECT id,repo,path,chunk_index,symbol,line_start,line_end,content,
                    1-(embedding <=> $1::vector) AS score FROM local_code_chunks
                    WHERE repo=$2 AND model_id=$4 ORDER BY embedding <=> $1::vector LIMIT $3""",
                    vector_literal(embedding),repo,top_k,self.model_id)
            return await conn.fetch("""SELECT id,repo,path,chunk_index,content,1-(embedding <=> $1::vector) AS score
                FROM code_chunks WHERE repo=$2 ORDER BY embedding <=> $1::vector LIMIT $3""",
                vector_literal(embedding),repo,top_k)
        finally: await conn.close()

    async def keyword_search(self, repo, query, top_k):
        table = "local_code_chunks" if self.model_id else "code_chunks"
        filter_sql = "AND c.model_id=$4" if self.model_id else ""
        conn = await asyncpg.connect(_dsn(), timeout=10)
        try:
            args = [repo,query[:4000],top_k] + ([self.model_id] if self.model_id else [])
            return await conn.fetch(f"""WITH q AS (
                SELECT replace(plainto_tsquery('english',$2)::text,' & ',' | ')::tsquery AS tsq)
                SELECT c.id,c.repo,c.path,c.chunk_index,c.content,ts_rank(c.content_tsv,q.tsq) AS score
                FROM {table} c,q WHERE c.repo=$1 {filter_sql} AND c.content_tsv @@ q.tsq
                ORDER BY score DESC LIMIT $3""",*args)
        finally: await conn.close()
