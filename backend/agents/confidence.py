"""Evidence diagnostics; model self-ratings are not calibrated probabilities."""
from backend.integrations.review_format import right_lines

def annotate_evidence(findings, diff):
    valid=right_lines(diff)
    for finding in findings:
        located=bool(finding.line_start in valid.get(finding.file_path,set()))
        finding.confidence_components={
            "model_self_rating":finding.confidence,
            "diff_location_verified":float(located),
            "cross_agent_agreement":len(set(finding.source_agents))/4,
            "empirical_probability":None,
        }
        if located:
            finding.evidence.append({"source":"diff","path":finding.file_path,"line_start":finding.line_start,"line_end":finding.line_end})
    return findings
