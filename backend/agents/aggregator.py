"""Preserve distinct issues and maximum severity through deduplication."""
from backend.models.findings import Finding

SEVERITY = {"INFO":0, "LOW":1, "MEDIUM":2, "HIGH":3, "CRITICAL":4}

def aggregate_findings(findings: list[Finding]) -> dict:
    best = {}
    for raw in findings:
        f = raw if isinstance(raw, Finding) else Finding.model_validate(raw)
        key = (f.file_path, f.line_start, f.line_end, f.category, " ".join(f.summary.lower().split()))
        current = best.get(key)
        agents = set(f.source_agents or [f.agent_type.value])
        if current:
            agents.update(current.source_agents)
            chosen = max((current, f), key=lambda x: (SEVERITY[x.severity.value], x.confidence))
        else:
            chosen = f
        best[key] = chosen.model_copy(update={"source_agents": sorted(agents)})
    merged = list(best.values())
    confidence = round(sum(f.confidence for f in merged) / len(merged), 3) if merged else 0.0
    return {"findings": merged, "overall_confidence": confidence}
