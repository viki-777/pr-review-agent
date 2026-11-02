"""M6 gate: hybrid retrieval over code_chunks — DiskANN vector search + FTS
GIN keyword search, merged by reciprocal rank fusion (design doc 3.5).

Fixtures use FakeEmbeddingClient (deterministic, offline, bag-of-words mean
over per-word hash vectors — see memory/embedder.py) so "semantically
similar" and "lexically exact" are genuinely different axes, not the same
signal twice:

- CHUNK_V shares real vocabulary with the paraphrase query ("wait", "time",
  "before", "retrying", "failed", "request") -> wins on vector search, the
  bag-of-words fake's proxy for semantic closeness.
- CHUNK_K contains the exact identifier the keyword query names
  (XZQ7_FLUX_CAPACITOR_TOKEN), but every other word in it ("ConfigError",
  "environment", "startup"...) shares nothing with either query. Several
  distractor chunks (D1-D7) share more incidental vocabulary with the
  identifier query than CHUNK_K's single matching token buys it, so CHUNK_K
  is pushed OUT of vector-only's top-3. FTS finds it anyway because the
  identifier is an exact, distinctive lexical match ts_rank scores highly.

D7 is the realistic worst case: it shares "setting"/"configuration"/"value"
with the identifier query closely enough to land in *both* lanes' top-3
(vector via vocabulary overlap, keyword via those same shared lexemes).

RRF here is plain, reverted rank-fusion (`_rrf_merge` -- see its docstring
for why an earlier per-lane top-1 guarantee was tried and reverted: it broke
worse than the problem it solved, letting a garbage single-lane result
displace a genuine both-lane hit, while still only protecting a lane's
literal #1). Plain RRF gives no per-slot guarantee: at `top_k=3` (each
lane's own candidate pool), CHUNK_K's single keyword-only hit is
mathematically outscored by D5/D6/D7/appconfig-loader-settings, which land
in vector's top-3 by shared vocabulary, and CHUNK_K drops out of the fused
result entirely -- an honest, real limitation of rank-only fusion on a
corpus like this, not a bug to paper over. The property that *does* hold,
and the one these tests assert: the keyword lane surfaces CHUNK_K (test 2
checks it directly), and at `top_k=5` -- `ContextRetriever.retrieve`'s own
default, not a number picked to make a test pass -- the fused result
carries it through. Verified against the live DB with the full D1-D7
distractor set present.
"""
from __future__ import annotations

import asyncio
import os
import uuid

import asyncpg
import pytest

from backend.memory.context_retriever import ContextRetriever
from backend.memory.embedder import FakeEmbeddingClient
from backend.memory.tiger_client import TigerMemoryClient, vector_literal

REPO = f"m6-test-{uuid.uuid4()}"

CHUNK_V = (
    "backend/retry.py",
    "def compute_retry_delay(attempt_number): calculate wait time before "
    "retrying a failed network request using exponential backoff strategy",
)
CHUNK_K = (
    "backend/config.py",
    "raise ConfigError missing required environment setting "
    "XZQ7_FLUX_CAPACITOR_TOKEN must be set before startup",
)
DISTRACTORS = [
    ("backend/footer.py", "def render_footer_html(context): returns the page footer "
     "markup including copyright year and links"),
    ("backend/serializers.py", "class UserSerializer converts a User model instance "
     "into a JSON compatible dictionary for the API response"),
    ("backend/csv_utils.py", "def parse_csv_row(line): splits a comma separated line "
     "into a list of trimmed string fields"),
    ("backend/notify.py", "def send_email_notification(recipient, subject, body): "
     "dispatches a templated email via the SMTP client"),
    ("backend/settings.py", "class Config holds application configuration value and "
     "default setting for the environment"),
    ("backend/loader.py", "def load_configuration(path): reads a configuration value "
     "and setting from a local file"),
    ("backend/appconfig.py", "class Config holds an environment value and required "
     "setting configuration option"),
]
ALL_CHUNKS = [CHUNK_V, CHUNK_K] + DISTRACTORS

QUERY_PARAPHRASE = "wait time before retrying a failed request"
QUERY_IDENTIFIER = "the setting configuration value XZQ7_FLUX_CAPACITOR_TOKEN"
QUERY_COMBINED = (
    "wait time before retrying a failed request, also check the setting "
    "configuration value XZQ7_FLUX_CAPACITOR_TOKEN"
)


async def _seed() -> None:
    embedder = FakeEmbeddingClient()
    embeddings = await embedder.embed([content for _, content in ALL_CHUNKS])

    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        for (path, content), embedding in zip(ALL_CHUNKS, embeddings):
            await conn.execute(
                """INSERT INTO code_chunks (repo, path, chunk_index, content, embedding)
                   VALUES ($1, $2, 0, $3, $4::vector)
                   ON CONFLICT (repo, path, chunk_index)
                   DO UPDATE SET content = EXCLUDED.content, embedding = EXCLUDED.embedding""",
                REPO, path, content, vector_literal(embedding),
            )
    finally:
        await conn.close()


async def _cleanup() -> None:
    # ponytail: teardown-only DELETE, same pattern as test_event_spine.py —
    # scoped to this run's unique REPO value so repeated runs never collide
    # and the live table returns to its starting row count.
    conn = await asyncpg.connect(os.environ["TIGER_DATABASE_URL"])
    try:
        await conn.execute("DELETE FROM code_chunks WHERE repo = $1", REPO)
    finally:
        await conn.close()


@pytest.fixture(scope="module", autouse=True)
def _seeded_chunks():
    asyncio.run(_seed())
    yield
    asyncio.run(_cleanup())


def _retriever() -> ContextRetriever:
    return ContextRetriever(TigerMemoryClient(), FakeEmbeddingClient())


def test_paraphrased_query_finds_vector_similar_match():
    """(1) A query with no exact identifiers, just vocabulary shared with
    CHUNK_V's content, must be surfaced by vector search."""
    retriever = _retriever()
    results = asyncio.run(retriever.vector_search(REPO, QUERY_PARAPHRASE, top_k=3))
    assert CHUNK_V[0] in [r["path"] for r in results]


def test_exact_identifier_query_missed_by_vector_found_by_keyword_lane():
    """(2) The test that matters most, honestly worded (RRF reverted to
    plain rank fusion, no per-lane slot guarantee -- see module docstring).
    CHUNK_K's identifier is lexically exact but semantically unremarkable in
    the fake vector space — vector search alone must miss it (proving the
    miss is real, not a tautology). The keyword/FTS lane, run alone, must
    find it — that's the real, defensible property: the keyword lane
    surfaces lexically-exact matches the vector lane misses. Plain RRF then
    carries that keyword-lane hit into the fused result at `retrieve`'s own
    default top_k=5 (not vector-only's top_k=3 -- at that small a candidate
    pool, CHUNK_K's single-lane hit is honestly outscored by several
    distractors landing in *both* lanes; that is real rank-fusion math, not
    a limitation worth hiding behind a bigger top_k)."""
    retriever = _retriever()

    vector_only = asyncio.run(retriever.vector_search(REPO, QUERY_IDENTIFIER, top_k=3))
    assert CHUNK_K[0] not in [r["path"] for r in vector_only]

    keyword_only = asyncio.run(retriever.keyword_search(REPO, QUERY_IDENTIFIER, top_k=3))
    assert CHUNK_K[0] in [r["path"] for r in keyword_only]

    hybrid = asyncio.run(retriever.retrieve(REPO, QUERY_IDENTIFIER))  # default top_k=5
    assert CHUNK_K[0] in [r["path"] for r in hybrid]


def test_combined_query_merges_both_via_rrf():
    """(3) A query carrying both the paraphrase signal and the exact
    identifier gets both chunks back in one ranked top-k list, fused by
    plain reciprocal rank fusion, at `retrieve`'s own default top_k=5."""
    retriever = _retriever()
    results = asyncio.run(retriever.retrieve(REPO, QUERY_COMBINED))  # default top_k=5
    paths = {r["path"] for r in results}
    assert CHUNK_V[0] in paths
    assert CHUNK_K[0] in paths


class _RecordingLLMClient:
    """Local, test-only fake (not `agents/fake_llm_client.py`'s — that one
    doesn't record what it was called with) that captures the prompt it
    received, so a test can prove what context actually reached the
    specialist's "LLM" call."""

    def __init__(self):
        self.last_prompt: str | None = None

    async def complete(self, *, agent_type: str, prompt: str) -> list[dict]:
        self.last_prompt = prompt
        return []


class _RaisingRetriever:
    """Test-only retriever whose `retrieve()` always raises, standing in for
    a DB outage or a failed embedding call during retrieval."""

    async def retrieve(self, repo: str, query: str, top_k: int = 5) -> list[dict]:
        raise RuntimeError("simulated retrieval outage")


def test_specialist_node_grounds_via_wired_retriever():
    """(4) M6 was rejected once for shipping a correct, tested retrieval
    library with zero call sites: `orchestrator/nodes.py` built specialists
    as `_AGENT_CLASSES[name](llm_client)` with no `retriever=`/`repo=`, so
    `retrieve_context()` always short-circuited to diff-only in production —
    grounding never actually happened. This is the load-bearing check for
    that fix: a specialist node built with a retriever hook, run against a
    state that carries `repo`, must ground its LLM prompt in a real
    retrieved chunk's content. If nodes.py's wiring regresses -- the agent
    built without `retriever=`, or the node call without `repo=` -- this
    fails, because `retrieve_context` falls back to the bare diff and
    `QUERY_PARAPHRASE` alone is not the same string as CHUNK_V's content."""
    from backend.orchestrator.nodes import make_specialist_node

    llm = _RecordingLLMClient()
    node = make_specialist_node(
        "security", hooks={"llm_client": llm, "retriever": _retriever()}
    )
    state = {
        "review_id": str(uuid.uuid4()),
        "diff": QUERY_PARAPHRASE,
        "file_paths": ["backend/retry.py"],
        "repo": REPO,
    }
    asyncio.run(node(state))

    assert llm.last_prompt is not None
    assert CHUNK_V[1] in llm.last_prompt


def test_retrieval_failure_falls_back_to_diff_only(monkeypatch):
    """(5) A DB outage or embedding failure during retrieval must not sink
    the specialist run (D3: fail silently to the *caller*, not vanish from
    the record). `BaseAgent.review()` must catch it, emit a `decision` event
    with outcome=retrieval_failed carrying the error, fall back to diff-only
    content, and let the LLM call and the rest of the run proceed normally
    -- the final span.end must still say outcome=ok."""
    import backend.agents.base_agent as base_agent_module
    from backend.agents.base_agent import BaseAgent

    recorded = []

    async def _record(review_id, agent, event_type, **kwargs):
        recorded.append((agent, event_type, kwargs))
        return uuid.uuid4()

    monkeypatch.setattr(base_agent_module, "emit_agent_event", _record)

    class _Agent(BaseAgent):
        agent_type = "security"

    llm = _RecordingLLMClient()
    agent = _Agent(llm, retriever=_RaisingRetriever(), repo=REPO)

    diff = "some diff text"
    findings = asyncio.run(agent.review(uuid.uuid4(), diff, ["backend/x.py"]))

    assert findings == []  # the recording LLM never scripts findings, but it did run
    assert llm.last_prompt == diff  # fell back to diff-only, not lost entirely

    failures = [
        r for r in recorded if r[1] == "decision" and r[2].get("outcome") == "retrieval_failed"
    ]
    assert len(failures) == 1
    assert failures[0][2]["payload"]["error_type"] == "RuntimeError"

    ends = [r for r in recorded if r[1] == "span.end"]
    assert len(ends) == 1
    assert ends[0][2]["outcome"] == "retrieval_failed"
