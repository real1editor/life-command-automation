import sys
sys.path.insert(0, 'C:/Back Progm/Coding/AI-automation/scripts')
sys.path.insert(0, 'C:/Back Progm/Coding/AI-automation/live_bridge')
from bot_command_os import _normalize_utility_text, _is_goals_query, _GOALS_QUERY_RE

tests = ['wt is my goal']
for t in tests:
    n = _normalize_utility_text(t)
    is_goal = _is_goals_query(t)
    m = _GOALS_QUERY_RE.match(n)
    print(f't={t!r}')
    print(f'  normalized={n!r}')
    print(f'  _is_goals_query={is_goal}')
    print(f'  regex_match={m is not None}')
