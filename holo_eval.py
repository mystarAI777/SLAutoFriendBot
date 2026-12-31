"""Explicit staging-only model comparison; no credentials read from files."""
import argparse
import json
import os
import time
from pathlib import Path

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--limit",type=int,default=3)
    parser.add_argument("--execute-staging",action="store_true",
                        help="Actually invokes configured Gemini and Groq. Requires isolated staging.")
    parser.add_argument("--output",default="holo_eval_results.json")
    args=parser.parse_args()
    questions=json.loads(Path(__file__).with_name("holo_eval_questions.json").read_text(encoding="utf-8"))
    questions=questions[:max(0,min(100,args.limit))]
    if not args.execute_staging:
        print(json.dumps(questions,ensure_ascii=False,indent=2))
        return
    if os.environ.get("MOCHIKO_EVAL_STAGING") != "1":
        parser.error("Set MOCHIKO_EVAL_STAGING=1 only on an isolated staging instance/database")
    output=Path(args.output)
    if output.exists():
        parser.error("Output exists; choose a new output path")
    # Import initializes the application, so do not run against production.
    import app
    results=[]
    user=app.UserData(uuid="holo-evaluation-synthetic",name="検証",interaction_count=0)
    for q in questions:
        entry=dict(q, answers={})
        for provider in ("gemini","groq"):
            start=time.monotonic()
            try:
                answer=app.generate_ai_response(user,q["question"],[],provider_override=provider)
                status="ok" if answer else "unavailable"
            except Exception:
                status,answer="error",None
            entry["answers"][provider]={"status":status,"answer":answer,
                "latency_s": round(time.monotonic()-start,3),
                "human_grade":{"accuracy":None,"specificity":None,"tone":None,"grounding":None}}
        results.append(entry)
    with output.open("x",encoding="utf-8") as f:
        json.dump(results,f,ensure_ascii=False,indent=2)
    print(f"{len(results)} questions saved; human scoring is required.")
if __name__=="__main__":
    main()
