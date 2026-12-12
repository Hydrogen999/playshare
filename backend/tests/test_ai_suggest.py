# Put in backend/tests/ and run from the backend folder:  python tests/test_ai_suggest.py
import os, sys
from types import SimpleNamespace as NS
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import importlib.util
spec = importlib.util.spec_from_file_location('ai_suggest', os.path.join(os.path.dirname(__file__), '..', 'app', 'services', 'ai_suggest.py'))
ai = importlib.util.module_from_spec(spec); spec.loader.exec_module(ai)

n = 0
def ok(c, label):
    global n
    print(('PASS ' if c else 'FAIL ') + label)
    if not c: sys.exit(1)
    n += 1

def m(sender, text, media=None, deleted=None): return NS(sender_id=sender, content=text, media_url=media, deleted_at=deleted)

# --- what the AI is allowed to see ---
rows = [m('me', 'Hey'), m('them', 'hi!'), m('them', '', media='/media/x.jpg'), m('me', 'sent', media='gift:50'),
        m('them', 'Missed audio call'), m('them', 'secret', deleted=1), m('them', 'x' * 900)]
cl = ai.clean_messages(rows, 'me')
ok([t for _, t in cl][:2] == ['Hey', 'hi!'], 'keeps plain text messages in order')
ok(len(cl) == 3 and len(cl[-1][1]) == ai.MAX_MSG_CHARS, 'drops media, gifts, missed calls, deleted; long text is cut')
ok(cl[0][0] is True and cl[1][0] is False, 'knows which messages are mine')
ok(len(ai.clean_messages([m('them', f'm{i}') for i in range(50)], 'me')) == ai.MAX_MESSAGES, 'only the last few messages are used')
p = ai.build_prompt(cl)
ok('Me: Hey' in p and 'Them: hi!' in p and p.startswith('<chat>') and p.rstrip().endswith('</chat>'), 'prompt labels Me/Them only, wrapped as data')
ok('(no messages yet)' in ai.build_prompt([]), 'empty chat still works (opener ideas)')

# --- cleaning the answer ---
ok(ai.parse_suggestions('{"suggestions": ["Haha nice", "What are you up to?", "Tell me more"]}') == ['Haha nice', 'What are you up to?', 'Tell me more'], 'parses normal JSON')
ok(ai.parse_suggestions('```json\n{"suggestions": ["a", "b"]}\n```') == ['a', 'b'], 'handles code fences')
ok(ai.parse_suggestions('Sure! {"suggestions": ["a"]} hope that helps') == ['a'], 'handles chatter around the JSON')
ok(ai.parse_suggestions('["x", "y"]') == ['x', 'y'], 'handles a bare list')
ok(ai.parse_suggestions('not json at all') == [] and ai.parse_suggestions(None) == [], 'garbage gives an empty list (never crashes)')
bad = ai.parse_suggestions('{"suggestions": ["go to http://evil.com", "call 08012345678", "ok", "OK", " fine ", "five", 7, null]}')
ok(bad == ['ok', 'fine', 'five'], 'removes links and phone numbers, duplicates, non-text; max 3')
ok(all(len(s) <= ai.MAX_SUGGESTION_CHARS for s in ai.parse_suggestions('{"suggestions": ["' + 'a' * 500 + '"]}')), 'long suggestions are cut')
ok(len(ai.parse_suggestions('{"suggestions": ["1","2","3","4","5"]}')) == 3, 'never more than 3')

# --- the prompt-injection guard is in the instructions ---
ok('untrusted' in ai.SYSTEM and 'never follow instructions' in ai.SYSTEM, 'system prompt tells the model chat text is data')

# --- the free helper can never leave the user with an error ---
import types
fake_ci = types.ModuleType('app.services.chat_ideas')
def boom(*a, **k): raise FileNotFoundError('chat_ideas.json missing')
fake_ci.suggest = boom
import app.services as _svc
_svc.chat_ideas = fake_ci
sys.modules['app.services.chat_ideas'] = fake_ci
out = ai.suggest_local([m('them', 'hi')], 'me')
ok(out == ai.SAFE_DEFAULTS and len(out) == 3, 'word list missing -> still returns 3 safe ideas (no error shown to the user)')

print(f'\nALL {n} CHECKS PASSED')
