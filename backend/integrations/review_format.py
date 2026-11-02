"""Only attach inline comments to lines present on the right side of the diff."""
import re

def right_lines(diff: str) -> dict[str, set[int]]:
    files, path, line = {}, None, None
    for text in diff.splitlines():
        if text.startswith("+++ b/"):
            path = text[6:]
            files.setdefault(path,set())
            line = None
        elif text.startswith("diff --git"):
            path, line = None, None
        elif text.startswith("@@"):
            match = re.search(r"\+(\d+)(?:,(\d+))? @@",text)
            line = int(match[1]) if match else None
        elif path and line is not None and text.startswith(("+"," ")):
            files[path].add(line)
            line += 1
    return files

def format_review(findings, diff, marker):
    valid = right_lines(diff)
    comments, summary = [], ["AI review", marker]
    for finding in findings:
        text = f"**{finding.severity.value}: {finding.summary}**\n\n{finding.rationale}"
        if finding.suggestion:
            text += f"\n\nSuggested change: {finding.suggestion}"
        start, end = finding.line_start, finding.line_end or finding.line_start
        if start and end and end-start < 100 and all(n in valid.get(finding.file_path,set()) for n in range(start,end+1)) and len(comments)<50:
            if finding.suggested_replacement is not None and '```' not in finding.suggested_replacement:
                text += f"\n\n```suggestion\n{finding.suggested_replacement}\n```"
            comment = {"path":finding.file_path,"line":end,"side":"RIGHT","body":text[:10000]}
            if start != end:
                comment.update(start_line=start,start_side="RIGHT")
            comments.append(comment)
        else:
            summary.append(f"- {finding.file_path}:{start or '?'} — {text}")
    return "\n\n".join(summary)[:60000],comments
