import json, os, re, urllib.request
from datetime import datetime
from youtube_transcript_api import YouTubeTranscriptApi

def get_video_id(url):
    m = re.search(r'(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})', url)
    return m.group(1) if m else None

progress = json.load(open('progress.json', encoding='utf-8'))
idx = progress.get('next_index', 0)
videos = progress.get('playlist', [])
if not videos or idx >= len(videos):
    print('All playlist videos completed!')
    raise SystemExit(0)

video = videos[idx]
vid_id = get_video_id(video['url'])
transcript_text = ''
if vid_id:
    try:
        items = YouTubeTranscriptApi.get_transcript(vid_id, languages=['en', 'en-US'])
        transcript_text = '\n'.join(x['text'] for x in items)
    except Exception as e:
        print('Transcript fallback:', e)

api_key = os.environ['GEMINI_API_KEY']
prompt = f"""You are Gemini English tutor (B1 vocab/grammar, A2 speaking).
From this YouTube video ({video['title']}) transcript, extract 5 common idioms/expressions.
Return STRICT JSON ONLY:
{{"date":"{datetime.utcnow().date()}","video_title":"{video['title']}","url":"{video['url']}","expressions":[{{"phrase":"","meaning":"","example":""}}]}}
Transcript:
{transcript_text[:6000]}"""

req = urllib.request.Request(
    f'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}',
    data=json.dumps({'contents': [{'parts': [{'text': prompt}]}]}).encode('utf-8'),
    headers={'Content-Type': 'application/json'}
)
with urllib.request.urlopen(req) as resp:
    data = json.loads(resp.read().decode('utf-8'))
text = data['candidates'][0]['content']['parts'][0]['text']
m = re.search(r'\{[\s\S]*\}', text)
lesson = json.loads(m.group(0)) if m else {'raw': text}
lesson['script'] = transcript_text
open('daily_lesson.json', 'w', encoding='utf-8').write(json.dumps(lesson, ensure_ascii=False, indent=2))
progress['next_index'] = idx + 1
open('progress.json', 'w', encoding='utf-8').write(json.dumps(progress, ensure_ascii=False, indent=2))
print('Prepared daily_lesson.json successfully!')
