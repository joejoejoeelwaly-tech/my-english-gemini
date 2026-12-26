import json, os, random, re, time, urllib.request, urllib.error
from datetime import datetime

# Gemini model names move on: try current Flash models in order until one answers.
MODELS = [
    'gemini-3.8-flash',
    'gemini-3.6-flash',
    'gemini-3.5-flash-lite',
    'gemini-2.5-flash-lite',
]

# Captions: YouTube blocks caption requests from cloud IPs, so GitHub runners cannot use
# the youtube-transcript-api library directly. First source is a free server-side
# transcript service (no key, rate limited per IP), the library stays as the fallback.
MIN_TRANSCRIPT_WORDS = 20

# A throttled request should not cost the whole day: try each source a few times,
# waiting a little longer after each miss. Worst case adds ~3 minutes to the job.
TRANSCRIPT_ATTEMPTS = 4
TRANSCRIPT_BACKOFF_SECONDS = (10, 30, 60)


def get_video_id(url):
    m = re.search(r'(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})', url)
    return m.group(1) if m else None


def english_word_count(text):
    # Drop [Music], (applause) and other non-speech markers before counting.
    cleaned = re.sub(r'\[[^\]]*\]|\([^)]*\)', ' ', text)
    return len(re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)*", cleaned))


def transcript_from_service(vid_id):
    payload = json.dumps({'url': f'https://www.youtube.com/watch?v={vid_id}', 'lang': 'en'}).encode('utf-8')
    req = urllib.request.Request(
        'https://transcribeyoutube.com/api/transcript',
        data=payload,
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    if not data.get('ok'):
        raise RuntimeError(f"{data.get('error')}: {data.get('message')}")
    return ' '.join(seg.get('text', '') for seg in data.get('transcript') or [])


def transcript_from_library(vid_id):
    from youtube_transcript_api import YouTubeTranscriptApi
    fetched = YouTubeTranscriptApi().fetch(vid_id, languages=['en', 'en-US'])
    return ' '.join(segment.text for segment in fetched)


def get_transcript(vid_id):
    sources = (
        ('transcribeyoutube.com', transcript_from_service),
        ('youtube-transcript-api', transcript_from_library),
    )
    for name, source in sources:
        for attempt in range(1, TRANSCRIPT_ATTEMPTS + 1):
            try:
                text = source(vid_id)
            except Exception as e:
                print(f'Transcript source {name} attempt {attempt}/{TRANSCRIPT_ATTEMPTS} failed: {e}')
                if attempt < TRANSCRIPT_ATTEMPTS:
                    wait = TRANSCRIPT_BACKOFF_SECONDS[min(attempt - 1, len(TRANSCRIPT_BACKOFF_SECONDS) - 1)]
                    wait += random.uniform(0, 5)
                    print(f'Waiting {wait:.0f}s before retrying {name}')
                    time.sleep(wait)
                continue
            words = english_word_count(text)
            if words < MIN_TRANSCRIPT_WORDS:
                # A real answer with too little speech: retrying this source will not help.
                print(f'Transcript source {name} returned {words} English words - too little speech')
                break
            print(f'Transcript source used: {name} ({words} words)')
            return text
    return ''


def ask_gemini(api_key, prompt):
    payload = json.dumps({'contents': [{'parts': [{'text': prompt}]}]}).encode('utf-8')
    last_error = None
    for model in MODELS:
        req = urllib.request.Request(
            f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}',
            data=payload,
            headers={'Content-Type': 'application/json'},
        )
        try:
            with urllib.request.urlopen(req) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            print('Gemini model used:', model)
            return data
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8', 'ignore')
            print(f'Model {model} failed: HTTP {e.code} {body[:300]}')
            if e.code in (400, 401, 403) and 'API_KEY_INVALID' in body:
                raise SystemExit('GEMINI_API_KEY is not valid - check the repository secret.')
            last_error = e
    raise SystemExit(f'No Gemini model answered: {last_error}')


# Idempotency guard: the 4 AM run and the 06:30 fallback run both use this script.
# If today's lesson is already committed, exit without touching anything, so a
# second run can never publish twice.
today = datetime.utcnow().date().isoformat()
try:
    published = json.load(open('daily_lesson.json', encoding='utf-8'))
except Exception:
    published = {}
if published.get('date') == today:
    print(f'Lesson for {today} is already published - nothing to do.')
    raise SystemExit(0)

progress = json.load(open('progress.json', encoding='utf-8'))
idx = progress.get('next_index', 0)
videos = progress.get('playlist', [])
if not videos or idx >= len(videos):
    print('All playlist videos completed!')
    raise SystemExit(0)

video = videos[idx]
vid_id = get_video_id(video['url'])
transcript_text = get_transcript(vid_id) if vid_id else ''

# Keep the current lesson and playlist position when captions are unavailable.
if english_word_count(transcript_text) < MIN_TRANSCRIPT_WORDS:
    raise SystemExit(
        f'No usable English transcript (minimum {MIN_TRANSCRIPT_WORDS} words). '
        'Lesson and playlist progress were not changed.'
    )

api_key = os.environ['GEMINI_API_KEY']
prompt = f"""You are Gemini English tutor (B1 vocab/grammar, A2 speaking).
From this YouTube video ({video['title']}) transcript, extract 5 common idioms/expressions.
Return STRICT JSON ONLY:
{{"date":"{datetime.utcnow().date()}","video_title":"{video['title']}","url":"{video['url']}","expressions":[{{"phrase":"","meaning":"","example":""}}]}}
Transcript:
{transcript_text[:6000]}"""

data = ask_gemini(api_key, prompt)
text = data['candidates'][0]['content']['parts'][0]['text']
m = re.search(r'\{[\s\S]*\}', text)
lesson = json.loads(m.group(0)) if m else {'raw': text}
lesson['script'] = transcript_text
open('daily_lesson.json', 'w', encoding='utf-8').write(json.dumps(lesson, ensure_ascii=False, indent=2))
progress['next_index'] = idx + 1
open('progress.json', 'w', encoding='utf-8').write(json.dumps(progress, ensure_ascii=False, indent=2))
print('Prepared daily_lesson.json successfully!')
