"""Fit conservative empirical confidence bins from independently labeled findings."""
import json
import math
from pathlib import Path

POLICY_VERSION="groq-local-v1"

def wilson_lower(positive,total,z=1.96):
    if total==0: return 0.0
    p=positive/total
    return (p+z*z/(2*total)-z*math.sqrt(p*(1-p)/total+z*z/(4*total*total)))/(1+z*z/total)

def fit(rows,model):
    ids=[r['finding_id'] for r in rows]
    if len(ids)!=len(set(ids)): raise ValueError('Duplicate finding labels')
    if any(r['model']!=model or r.get('policy_version')!=POLICY_VERSION for r in rows):
        raise ValueError('Calibration labels must match the model and policy')
    groups={}
    for row in rows:
        if type(row['correct']) is not bool or not 0<=row['confidence']<=1:
            raise ValueError('Labels require boolean correctness and confidence in [0,1]')
        key=f"{row['agent_type']}:{min(9,int(row['confidence']*10))}"
        groups.setdefault(key,[]).append(row['correct'])
    return {'model':model,'policy_version':POLICY_VERSION,'samples':len(rows),'bins':{
        key:{'samples':len(values),'lower_bound':wilson_lower(sum(values),len(values))}
        for key,values in groups.items()}}

def apply_calibration(findings):
    from backend.settings import get_settings
    settings=get_settings()
    if not settings.calibration_file: return
    profile=json.loads(Path(settings.calibration_file).read_text(encoding='utf-8'))
    if profile['model']!=settings.groq_model or profile['policy_version']!=POLICY_VERSION:
        raise ValueError('Calibration profile does not match current model/policy')
    for finding in findings:
        if finding.model_id and finding.model_id!=profile['model']:
            continue
        key=f"{finding.agent_type.value}:{min(9,int(finding.confidence*10))}"
        bucket=profile['bins'].get(key,{})
        if bucket.get('samples',0)>=50:
            value=bucket['lower_bound']
            if not 0<=value<=1: raise ValueError('Invalid calibration probability')
            finding.confidence_components['empirical_probability']=value

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='Build a calibration profile from independently labeled JSONL findings')
    parser.add_argument('labels');parser.add_argument('--model',required=True);parser.add_argument('--output',required=True)
    args=parser.parse_args()
    rows=[json.loads(line) for line in Path(args.labels).read_text(encoding='utf-8').splitlines() if line.strip()]
    Path(args.output).write_text(json.dumps(fit(rows,args.model),indent=2),encoding='utf-8')
