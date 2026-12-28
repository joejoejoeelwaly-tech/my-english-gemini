"""Daily 4 AM lesson builder for the Gemini English app.

Why this file looks like this: YouTube refuses caption requests from cloud IPs
(GitHub runners get "Sign in to confirm you're not a bot"), and the free
transcript services that proxy YouTube rate-limit those same shared IPs. So the
order is:

  1. Gemini reads the video URL itself - Google fetches the video server side,
     so no GitHub IP is involved.
  2. transcribeyoutube.com (free, no key, but rate limited per IP).
  3. youtube-transcript-api (kept as a last try, normally IP-blocked).

If no transcript can be fetched, the lesson still gets written: it comes from the
lesson bank kept inside progress.json (already committed by the workflow), which
the job tops up with the next videos every day. The app must never fall back to
showing an old lesson.
"""

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime

# Gemini model names move on: try current Flash models in order until one answers.
MODELS = [
    'gemini-3.8-flash',
    'gemini-3.6-flash',
    'gemini-3.5-flash-lite',
    'gemini-2.5-flash-lite',
]

MIN_TRANSCRIPT_WORDS = 20
BANK_AHEAD = 2          # how many upcoming videos to keep prepared in the bank
BANK_MAX = 20           # keep the bank file small
HTTP_TIMEOUT = 45

REFUSAL_STARTS = ("i'm sorry", "i am sorry", "i cannot", "i can't", "sorry,", "as an ai")


def get_video_id(url):
    m = re.search(r'(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})', url)
    return m.group(1) if m else None


def english_word_count(text):
    # Drop [Music], (applause) and other non-speech markers before counting.
    cleaned = re.sub(r'\[[^\]]*\]|\([^)]*\)', ' ', text or '')
    return len(re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)*", cleaned))


# ---------------------------------------------------------------- Gemini calls

def gemini_text(api_key, parts, label):
    """Send parts to Gemini, first model that answers wins. Returns '' on failure."""
    payload = json.dumps({'contents': [{'parts': parts}]}).encode('utf-8')
    last_error = None
    for model in MODELS:
        req = urllib.request.Request(
            f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}',
            data=payload,
            headers={'Content-Type': 'application/json'},
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            body = e.read().decode('utf-8', 'ignore')
            print(f'[{label}] model {model} failed: HTTP {e.code} {body[:200]}')
            if e.code in (400, 401, 403) and 'API_KEY_INVALID' in body:
                raise SystemExit('GEMINI_API_KEY is not valid - check the repository secret.')
            last_error = f'HTTP {e.code}'
            continue
        except Exception as e:
            print(f'[{label}] model {model} failed: {e}')
            last_error = str(e)
            continue
        candidates = data.get('candidates') or [{}]
        parts_out = (candidates[0].get('content') or {}).get('parts') or []
        text = ''.join(p.get('text', '') for p in parts_out).strip()
        if text:
            print(f'[{label}] model used: {model}')
            return text
        print(f'[{label}] model {model} answered with no text: {json.dumps(data)[:200]}')
        last_error = 'empty answer'
    print(f'[{label}] no Gemini model answered: {last_error}')
    return ''


def transcript_from_gemini(api_key, url):
    """Gemini fetches the video itself and reads back what is said."""
    text = gemini_text(api_key, [
        {'file_data': {'file_uri': url}},
        {'text': (
            'Transcribe every English word spoken in this video, in order, as one plain '
            'paragraph. No timestamps, no speaker labels, no notes, no summary, no headings. '
            'Output only the spoken words.'
        )},
    ], 'gemini-video')
    text = re.sub(r'\s+', ' ', text).strip()
    if text.lower().startswith(REFUSAL_STARTS):
        print(f'[gemini-video] refused: {text[:120]}')
        return ''
    return text


def transcript_from_service(vid_id):
    """Free proxy service, no key. Rate limited per IP, so a shared runner IP often 429s."""
    payload = json.dumps({'url': f'https://www.youtube.com/watch?v={vid_id}', 'lang': 'en'}).encode('utf-8')
    req = urllib.request.Request(
        'https://transcribeyoutube.com/api/transcript',
        data=payload,
        headers={'Content-Type': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    if not data.get('ok'):
        raise RuntimeError(f"{data.get('error')}: {data.get('message')}")
    return ' '.join(seg.get('text', '') for seg in data.get('transcript') or [])


def transcript_from_library(vid_id):
    from youtube_transcript_api import YouTubeTranscriptApi
    fetched = YouTubeTranscriptApi().fetch(vid_id, languages=['en', 'en-US'])
    return ' '.join(segment.text for segment in fetched)


def get_transcript(api_key, url, vid_id):
    """First usable English transcript wins. One attempt per source: retrying a
    blocked IP just burns four minutes of runner time."""
    sources = [('gemini-video', lambda: transcript_from_gemini(api_key, url))]
    if vid_id:
        sources.append(('transcribeyoutube.com', lambda: transcript_from_service(vid_id)))
        sources.append(('youtube-transcript-api', lambda: transcript_from_library(vid_id)))
    for name, source in sources:
        try:
            text = source()
        except SystemExit:
            raise
        except Exception as e:
            print(f'Transcript source {name} failed: {e}')
            continue
        words = english_word_count(text)
        if words < MIN_TRANSCRIPT_WORDS:
            print(f'Transcript source {name} returned {words} English words - too little speech')
            continue
        print(f'Transcript source used: {name} ({words} words)')
        return text, name
    return '', ''


def build_lesson(api_key, title, url, transcript):
    """Same extraction prompt the app has always used."""
    prompt = f"""You are Gemini English tutor (B1 vocab/grammar, A2 speaking).
From this YouTube video ({title}) transcript, extract 5 common idioms/expressions.
Return STRICT JSON ONLY:
{{"date":"{datetime.utcnow().date()}","video_title":"{title}","url":"{url}","expressions":[{{"phrase":"","meaning":"","example":""}}]}}
Transcript:
{transcript[:6000]}"""
    text = gemini_text(api_key, [{'text': prompt}], 'gemini-lesson')
    if not text:
        return None
    m = re.search(r'\{[\s\S]*\}', text)
    if not m:
        print(f'[gemini-lesson] no JSON in the answer: {text[:200]}')
        return None
    try:
        lesson = json.loads(m.group(0))
    except Exception as e:
        print(f'[gemini-lesson] bad JSON: {e}')
        return None
    if not lesson.get('expressions'):
        print('[gemini-lesson] answer had no expressions')
        return None
    lesson['video_title'] = title
    lesson['url'] = url
    lesson['script'] = transcript
    return lesson


# ---------------------------------------------------------------- lesson bank
# The bank lives inside progress.json so the existing workflow (which already
# commits progress.json) needs no change to keep it.

def load_bank(progress):
    bank = progress.get('lesson_bank')
    if not isinstance(bank, dict) or not isinstance(bank.get('lessons'), list):
        bank = {'lessons': []}
        progress['lesson_bank'] = bank
    return bank


def save_bank(progress, bank):
    bank['updated'] = datetime.utcnow().date().isoformat()
    bank['lessons'] = bank['lessons'][-BANK_MAX:]
    progress['lesson_bank'] = bank
    open('progress.json', 'w', encoding='utf-8').write(json.dumps(progress, ensure_ascii=False, indent=2))


def bank_entry(bank, url):
    for item in bank['lessons']:
        if item.get('url') == url:
            return item
    return None


def bank_ready_lesson(bank, url):
    """A bank entry that already has expressions for this video."""
    item = bank_entry(bank, url)
    if item and item.get('expressions'):
        return item
    return None


def bank_spare_lesson(bank):
    """Last resort: a prepared lesson the app has not shown yet."""
    for item in reversed(bank['lessons']):
        if item.get('expressions') and not item.get('used_on'):
            return item
    # Nothing fresh left: an already shown lesson still beats leaving yesterday's
    # lesson in place.
    for item in reversed(bank['lessons']):
        if item.get('expressions'):
            return item
    return None


def top_up_bank(api_key, videos, start, progress, bank):
    """Prepare the next few videos while the network is working."""
    added = 0
    for offset in range(BANK_AHEAD):
        i = start + offset
        if i >= len(videos):
            break
        video = videos[i]
        entry = bank_entry(bank, video['url'])
        if entry and entry.get('expressions'):
            continue
        transcript, _ = get_transcript(api_key, video['url'], get_video_id(video['url']))
        if not transcript:
            print(f'Bank: could not prepare {video["title"]} - skipped')
            continue
        lesson = build_lesson(api_key, video['title'], video['url'], transcript)
        if not lesson:
            continue
        record = {
            'url': video['url'],
            'title': video['title'],
            'script': lesson['script'],
            'expressions': lesson['expressions'],
            'built_on': datetime.utcnow().date().isoformat(),
        }
        if entry:
            entry.update(record)      # upgrade a script-only entry to a full lesson
        else:
            bank['lessons'].append(record)
        added += 1
        print(f'Bank: prepared {video["title"]}')
    if added:
        save_bank(progress, bank)
    return added


# ---------------------------------------------------------------- main

today = datetime.utcnow().date().isoformat()

# Idempotency guard: the 4 AM run and the 06:30 fallback run both use this script.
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
api_key = os.environ.get('GEMINI_API_KEY', '')
if not api_key:
    raise SystemExit('GEMINI_API_KEY is missing - check the repository secret.')

bank = load_bank(progress)
lesson = None
origin = ''

# 1. A lesson already prepared in the bank for this exact video.
lesson = bank_ready_lesson(bank, video['url'])
if lesson:
    lesson = dict(lesson)
    lesson['video_title'] = lesson.get('title') or video['title']
    origin = 'bank-ready'
    print(f'Bank: using the prepared lesson for {video["title"]}')

# 2. Live transcript, then extraction.
if not lesson:
    transcript, source = get_transcript(api_key, video['url'], get_video_id(video['url']))
    if transcript:
        lesson = build_lesson(api_key, video['title'], video['url'], transcript)
        if lesson:
            origin = f'live:{source}'

# 3. The bank has this video's script but no lesson yet.
if not lesson:
    entry = bank_entry(bank, video['url'])
    if entry and entry.get('script'):
        lesson = build_lesson(api_key, video['title'], video['url'], entry['script'])
        if lesson:
            origin = 'bank-script'

# 4. Last resort: any prepared lesson that has not been shown yet. The app gets
#    a fresh lesson for today instead of yesterday's one, whatever happens.
if not lesson:
    spare = bank_spare_lesson(bank)
    if spare:
        lesson = dict(spare)
        lesson['video_title'] = spare.get('title', '')
        origin = 'bank-spare'
        print(f'Bank: no transcript available, reusing the prepared lesson for {spare["title"]}')

if not lesson:
    raise SystemExit(
        'No transcript and the lesson bank is empty: nothing to publish. '
        'Seed progress.json lesson_bank to stop this from blocking the app.'
    )

lesson['date'] = today
lesson['source'] = origin
open('daily_lesson.json', 'w', encoding='utf-8').write(json.dumps(lesson, ensure_ascii=False, indent=2))

# Keep the playlist position in step with the lesson that was actually published.
published_index = idx
for i, item in enumerate(videos):
    if item['url'] == lesson.get('url'):
        published_index = i
        break
progress['next_index'] = published_index + 1
open('progress.json', 'w', encoding='utf-8').write(json.dumps(progress, ensure_ascii=False, indent=2))
print(f'Prepared daily_lesson.json for {today} from {origin}: {lesson.get("video_title")}')

# Mark the bank entry as shown so a spare is never reused.
entry = bank_entry(bank, lesson.get('url'))
if entry:
    entry['used_on'] = today
    save_bank(progress, bank)

# Top the bank up for the next days while the network is working.
try:
    top_up_bank(api_key, videos, progress['next_index'], progress, bank)
except Exception as e:
    print(f'Bank top-up skipped: {e}')

print('Done.')
