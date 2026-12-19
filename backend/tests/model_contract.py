"""Translate deterministic test model replies to the grouped provider contract."""
import json


def grouped_reply(fn, self, args, kwargs):
    p = json.loads(kwargs["user_prompt"])
    phase = p.get("phase")
    if phase == "source_recovery" and "targets" in p:
        rows = []
        for target in p["targets"]:
            reply = fn(self, *args, **{**kwargs, "user_prompt": json.dumps({**target, "phase": "source_recovery"})})
            rows.append({"fragment_id": target["fragment_id"], "role": reply.get("role", "uncertain")})
        return {"results": rows}
    if "stage_jobs" in p:
        def expand(v):
            if isinstance(v, dict):
                if set(v) == {"text_ref"}:
                    return p["text_pool"][v["text_ref"]]
                return {k: expand(x) for k, x in v.items()}
            return [expand(x) for x in v] if isinstance(v, list) else v
        rows = []
        for job in p["stage_jobs"]:
            data = expand(job["data"])
            reply = fn(self, *args, **{**kwargs, "user_prompt": json.dumps(data)})
            if phase == "coverage" and isinstance(reply, dict) and "covered" in reply:
                reply.setdefault("reasoning", "Test fixture coverage decision")
            rows.append({"job_id": job["job_id"], "response": reply})
        return {"results": rows}
    if phase == "matching" and "znp_atoms" in p:
        from app.requirements.matching_tools import expand_records
        p = expand_records(p)
        if "record_pool" in p:
            raise AssertionError("unexpanded records")
        # Existing grouped fixtures can supply their own response.
        try:
            reply = fn(self, *args, **kwargs)
        except (AssertionError, KeyError):
            reply = None
        if isinstance(reply, dict) and "unexpected" in reply:
            return reply
        if isinstance(reply, dict) and any("atom_id" in row for row in reply.get("links", []) if isinstance(row, dict)):
            return reply
        if isinstance(reply, dict) and "links" not in reply and "atoms" not in reply:
            return reply
        rows = []
        for atom in p["znp_atoms"]:
            texts = p["text_pool"]
            candidates = [{"requirement_id": rid, "text": texts[p["tu_candidates"][rid]["text_id"]], "clause_number": p["tu_candidates"][rid].get("clause_number")}
                          for rid in atom["candidate_ids"] + atom["context_candidate_ids"]]
            single = {"znp_atom": {"text": texts[atom["text_id"]], "clause_number": atom.get("clause_number")}, "tu_candidates": candidates}
            r = fn(self, *args, **{**kwargs, "user_prompt": json.dumps(single)})
            rows.append({"atom_id": atom["id"], "role": "technical", "role_reason": "Test fixture",
                         "search_more": r.get("search_more", False), "links": r.get("links", [])})
        return {"links": rows}
    return fn(self, *args, **kwargs)
