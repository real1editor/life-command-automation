import re

def _normalize_utility_text(text):
    s = str(text or '').strip().lower()
    s = re.sub(r"^/\s*", "", s)
    s = re.sub(r"@\w+", "", s)
    s = s.replace("'", "").replace('\u2019', '')
    s = re.sub(r"[^a-z0-9\s-]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()

_GOALS_QUERY_RE = re.compile(
    r'^(?:please\s+)?(?:(?:whats|what|wt)\s+(?:is|are)\s+(?:in\s+)?|'
    r'(?:whats|what|wt)\s+|'
    r'(?:show|list|tell)\s+(?:me\s+)?)?'
    r'(?:my\s+|the\s+|our\s+)?'
    r'(?:current\s+|active\s+|main\s+|top\s+|life\s+)*'
    r'(?:goals?|priorities?)(?:\s+(?:right\s+now|now|today|please))?$'
)

tests = ['wt is my goal']
for t in tests:
    n = _normalize_utility_text(t)
    m = bool(_GOALS_QUERY_RE.match(n))
    print(f'{t!r} -> normalized: {n!r}: match={m}')
