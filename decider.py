import threading

from jarvis_config import get_env

MODEL_ID = "ai-forever/FRIDA-Decisions-V2-1.8B"
_decide = None
_LOCK = threading.Lock()


def _get_device():
    env_dev = get_env("FRIDA_DEVICE", "").strip()
    if env_dev:
        return int(env_dev) if env_dev.isdigit() else env_dev
    import torch

    return 0 if torch.cuda.is_available() else "cpu"


def get_pipeline():
    global _decide
    if _decide is not None:
        return _decide
    with _LOCK:
        if _decide is None:
            from transformers import pipeline

            dev = _get_device()
            trust = get_env("FRIDA_TRUST_REMOTE_CODE", "false").strip().lower() in ("1", "true", "yes")
            kwargs = {
                "model": MODEL_ID,
                "trust_remote_code": trust,
                "dtype": "auto",
                "device": dev,
            }
            rev = get_env("FRIDA_REVISION", "").strip()
            if rev:
                kwargs["revision"] = rev
            print(f"[FRIDA] Loading {MODEL_ID} on device={dev} (trust_remote_code={trust})...")
            _decide = pipeline("decision", **kwargs)
    return _decide


ROUTE_CRITERIA = {
    "email": "Write, draft, or send an email to someone",
    "whatsapp": "Send a WhatsApp message or text to a contact",
    "search": "Search the web, check live news, weather, prices, current events, or look up online information",
    "inbox": "Check Gmail, unread emails, calendar events, or schedule",
    "hologram": "Create, show, rotate, explode, or hide a 3D hologram on screen",
    "chat": "General conversation, jokes, explanations, or coding help",
}


def route(text: str):
    decide = get_pipeline()
    req = {
        "state": text,
        "questions": {
            "intent": {
                "type": "choice",
                "instructions": "Choose the single best Jarvis action for the user's request.",
                "criteria": ROUTE_CRITERIA,
            }
        },
    }
    res = decide(req)["intent"]
    choice = res["choice"]
    probs = res.get("probs") or res.get("probabilities") or {}
    conf = probs.get(choice, 1.0) if isinstance(probs, dict) else 1.0
    return choice, float(conf)


def triage(mails: list[dict], threshold: float = 0.5):
    decide = get_pipeline()
    important, reply_needed = [], []
    for m in mails:
        state = f"From: {m.get('sender','')}\nSubject: {m.get('subject','')}\nSnippet: {m.get('snippet','')}"
        req = {
            "state": state,
            "questions": {
                "important": {
                    "type": "noul",
                    "instructions": "Is this email important or urgent for the user?",
                },
                "needs_reply": {
                    "type": "noul",
                    "instructions": "Does this email require a reply from the user?",
                },
            },
        }
        ans = decide(req)
        if ans["important"]["noul"] >= threshold:
            important.append(m)
        if ans["needs_reply"]["noul"] >= threshold:
            reply_needed.append(m)
    return {"important": important, "reply_needed": reply_needed}
