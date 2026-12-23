import json, os, re, urllib.request, urllib.error
from datetime import datetime
from youtube_transcript_api import YouTubeTranscriptApi

# Gemini model names move on: try current Flash models in order until one answers.
MODELS = [
    'gemini-3.8-flash',
    'gemini-3.6-flash',
    'gemini-3.5-flash-lite',
    'gemini-2.5-flash-lite',
]


def get_video_id(url):
    m = re.search(r'(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})', url)
    return m.group(1) if m else None


def get_transcript(vid_id):
    try:
        fetched = YouTubeTranscriptApi().fetch(vid_id, languages=['en', 'en-US'])
        return ' '.join(segment.text for segment in fetched)
    except Exception as e:
        print('Transcript fallback:', e)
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
MIN_TRANSCRIPT_WORDS = 20
if len(re.findall(r"[A-Za-z]+(?:['’][A-Za-z]+)*", transcript_text)) < MIN_TRANSCRIPT_WORDS:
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
