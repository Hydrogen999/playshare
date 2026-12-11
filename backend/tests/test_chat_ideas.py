# Put in backend/tests/ and run from the backend folder:  python tests/test_chat_ideas.py
import os, random, re, sys
import importlib.util
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
spec = importlib.util.spec_from_file_location('chat_ideas', os.path.join(ROOT, 'app', 'services', 'chat_ideas.py'))
ci = importlib.util.module_from_spec(spec); spec.loader.exec_module(ci)
D = ci.load(fresh=True)

n = 0
def ok(c, label):
    global n
    print(('PASS ' if c else 'FAIL ') + label)
    if not c: sys.exit(1)
    n += 1

def run(msgs, seed=1): return ci.suggest(msgs, random.Random(seed), D)
def them(t): return [(False, t)]
low = lambda outs: ' '.join(outs).lower()

# --- the word list itself is healthy ---
def lines_of():
    for it in D['intents']:
        for lang in ('en', 'pcm'): yield from it['replies'][lang]
    yield from D['fallback_replies']['en']; yield from D['fallback_replies']['pcm']
    for k in ('openers', 'continue_lines'):
        yield from D[k]['en']; yield from D[k]['pcm']
    for t in D['topics'].values():
        yield from t['questions']['en']; yield from t['questions']['pcm']
    for b in D['question_banks'].values():
        yield from b['en']; yield from b['pcm']
L = list(lines_of())
ok(all(1 < len(s) <= 110 for s in L), f'all {len(L)} lines are short enough for a chat bubble')
ok(not any(re.search(r'https?://|www\.|\d{7,}', s) for s in L), 'no links or phone numbers in the word list')
ok(all(len(it['replies']['en']) >= 3 for it in D['intents']), 'every situation has at least 3 English replies')
ok(all(it['_re'] for it in D['intents']), 'every situation has patterns that compile')

# --- situations ---
r = run(them('Hey!'));                            ok(any(w in low(r) for w in ('hey', 'hello', 'hi', 'yo')), 'greeting gets a greeting back')
r = run(them('how are you?'));                    ok(any('you' in s.lower() for s in r) and len(r) == 3, 'how are you -> answers and asks back, 3 ideas')
r = run(them('how far, wetin dey sup?'));         ok(any(w in low(r) for w in ('dey', 'wahala', 'kampe', 'wetin', 'abi', 'nko')), 'Pidgin in -> Pidgin out')
r = run(them('are you free tonight?'));           ok(any(w in low(r) for w in ('free', 'time', 'plan', 'schedule', 'where')), 'plans question -> plan-style replies')
r = run(them('thank you so much'));               ok(any(w in low(r) for w in ('welcome', 'anytime', 'problem', 'help', 'nothing', 'wahala')), 'thanks -> you are welcome')
r = run(them('I got the job!!'));                 ok(any(w in low(r) for w in ('congrat', 'proud', 'celebrat', 'deserve')), 'good news -> congratulations')
r = run(them('I am so stressed today'));          ok(any(w in low(r) for w in ('sorry', 'here for you', 'hug', 'talk', 'vent', 'okay', 'dey with you')), 'sad -> caring reply')
r = run(them('why did you leave early?'));        ok(len(r) == 3, 'a "why" question still gets 3 ideas')
r = run(them('I bought a new bike yesterday'));   ok(len(r) == 3 and any('?' in s for s in r), 'unknown message -> general replies plus a question')
r = run([]);                                      ok(len(r) == 3, 'empty chat -> opening ideas')
r = run(them('Hello'));                           ok(not any(w in low(r) for w in ('first phone', 'invisible', 'million dollars')), 'a simple hello gets an easy follow-up, not a random fun question')

# --- safety ---
r = run(them('send me money for airtime'))
ok(all(any(w in s.lower() for w in ('money', 'code', 'pin', 'bank', 'sorry', 'rather', 'help', 'financial')) for s in r), 'money request -> polite refusal, never agrees')
r = run(them('what is your OTP code'));           ok(any('code' in s.lower() or 'pin' in s.lower() for s in r), 'asking for OTP/PIN -> refuses to share')
r = run(them('send me nudes'));                   ok(any(w in low(r) for w in ('comfortable', 'respect', 'rather', 'okay', 'gree')), 'sexual request -> sets a boundary')
r = run(them('you are stupid, shut up'));         ok(any(w in low(r) for w in ('respect', 'argue', 'kind', 'quarrel', 'step away', 'comot')), 'insult -> calm, no fighting back')
for msg in ('I want to kill myself', "i don't want to live anymore", 'i want to die'):
    r = run(them(msg), seed=5)
    care = ('here', 'matter', 'safe', 'listening', 'dey', 'sorry', 'someone', 'alone')
    ok(len(r) == 3 and all(any(c in s.lower() for c in care) for s in r) and 'up to' not in low(r), f'distress ("{msg}") -> only caring replies, no casual chat')
r = run([(False, 'i want to die'), (True, 'what? why'), (False, 'idk')], seed=2)
ok('weekend' not in low(r) and 'favourite' not in low(r), 'care mode stays on for the next few messages')

# --- keeps the conversation going without repeating ---
chat = [(True, 'Hey!'), (False, 'Hey, how are you?'), (True, "I'm good. What's your favourite meal?")]
ok(all('favourite meal' not in s.lower() for s in run(chat)), 'does not repeat a question already asked')
seen = set()
for seed in range(40):
    for s in run([(True, 'ok')], seed): seen.add(s)
ok(len(seen) >= 15, 'plenty of variety across many tries')
chat = [(False, 'Hey, did you see my new post?'), (True, 'Yeah! It looked awesome'), (False, 'Thanks!')]
r1 = run(chat, 1); r2 = run(chat, 2)
ok(len(r1) == 3 and len(set(r1)) == 3, 'always 3 different ideas')
ok(r1 != r2, 'different tries give different ideas')

# --- topic awareness ---
chat = [(False, 'I am so hungry, thinking of jollof rice'), (True, 'haha same')]
seen = ' '.join(s for seed in range(10) for s in run(chat, seed)).lower()
ok(any(w in seen for w in ('meal', 'cook', 'food', 'dish', 'savoury', 'comfort', 'chop')), 'food chat -> food questions')
chat = [(False, 'Did you watch the Arsenal match?')]
seen = ' '.join(s for seed in range(10) for s in run(chat, seed)).lower()
ok(any(w in seen for w in ('team', 'watch', 'match', 'player', 'prediction', 'sport', 'support')), 'football chat -> football replies/questions')

print(f'\nALL {n} CHECKS PASSED')
