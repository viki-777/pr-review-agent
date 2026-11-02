"""Partition unified diffs without losing file headers or right-side line numbers."""
import re

def split_diff(diff,cap=12000,max_batches=8):
    if len(diff)<=cap: return [diff]
    files=re.split(r'(?=^diff --git )',diff,flags=re.M)
    pieces=[]
    for file in files:
        if not file.strip(): continue
        hunks=re.split(r'(?=^@@ )',file,flags=re.M)
        header=hunks[0]
        if len(hunks)==1:
            if len(file)>cap: raise ValueError('Unstructured or binary diff exceeds context budget')
            pieces.append(file);continue
        for hunk in hunks[1:]:
            lines=hunk.splitlines(keepends=True)
            match=re.match(r'@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@',lines[0])
            if not match: raise ValueError('Malformed diff hunk')
            old,new=int(match[1]),int(match[2])
            body=[]
            def emit():
                old_count=sum(line.startswith((' ','-')) for line in body)
                new_count=sum(line.startswith((' ','+')) for line in body)
                pieces.append(f'{header}@@ -{old},{old_count} +{new},{new_count} @@\n'+''.join(body))
                return old_count,new_count
            for line in lines[1:]:
                if len(header)+len(line)+100>cap: raise ValueError('Single diff line exceeds context budget')
                if body and len(header)+sum(map(len,body))+len(line)+100>cap:
                    old_count,new_count=emit();old+=old_count;new+=new_count;body=[]
                body.append(line)
            if body: emit()
    batches=[]
    for piece in pieces:
        if batches and len(batches[-1])+len(piece)<=cap: batches[-1]+=piece
        else: batches.append(piece)
    if len(batches)>max_batches: raise ValueError('Diff needs more than the configured review batch limit')
    return batches

def redact_secrets(text):
    patterns=[r'\b(?:gsk_|ghp_|gho_|github_pat_|sk-proj-)[A-Za-z0-9_-]{16,}',r'\bAKIA[A-Z0-9]{16}\b',r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----']
    for pattern in patterns: text=re.sub(pattern,'[REDACTED_SECRET]',text)
    return text
