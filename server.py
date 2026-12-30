"""DialogueVoice AI: optional Azure F0 speech API. Python 3.11+, standard library."""
import datetime
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

VOICES = {
    "en-US-JennyNeural", "en-US-AriaNeural", "en-US-GuyNeural", "en-US-DavisNeural",
    "en-GB-SoniaNeural", "en-GB-LibbyNeural", "en-GB-RyanNeural", "en-GB-ThomasNeural",
}
MAX_BODY = 24_000
MAX_AUDIO = 8_000_000
MAX_CHARS = 2000
# Process-local safeguards. Azure F0 itself is the authoritative free quota.
MONTH_LIMIT = 400_000
DAY_LIMIT = 15_000
lock = threading.Lock()
active = threading.BoundedSemaphore(1)
month = day = ""
month_chars = day_chars = 0
recent = deque()

def validate(data):
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object.")
    lines, speed, pause = data.get("lines"), data.get("speed"), data.get("pause")
    if not isinstance(lines, list) or not 1 <= len(lines) <= 20:
        raise ValueError("Use between one and 20 lines.")
    if type(speed) not in (float, int) or not 0.75 <= speed <= 1.25:
        raise ValueError("Speed must be between 0.75 and 1.25.")
    if type(pause) is not int or not 0 <= pause <= 1200:
        raise ValueError("Pause must be between 0 and 1200 milliseconds.")
    cleaned = []
    for row in lines:
        if not isinstance(row, dict):
            raise ValueError("Invalid dialogue line.")
        speaker, text, voice = row.get("speaker"), row.get("text"), row.get("voice")
        if not isinstance(speaker, str) or not 1 <= len(speaker.strip()) <= 40 or not isinstance(text, str) or not text.strip() or not isinstance(voice, str) or voice not in VOICES:
            raise ValueError("Each line needs a speaker, text and supported voice.")
        if any(ord(c)<32 and c not in "\n\r\t" for c in text) or any(0xD800<=ord(c)<=0xDFFF or ord(c) in (0xFFFE,0xFFFF) for c in text):
            raise ValueError("Unsupported text characters.")
        cleaned.append((speaker.strip(), text.strip(), voice))
    n = sum(len(t) for _, t, _ in cleaned)
    if len(set(s for s,_,_ in cleaned))>6 or n>MAX_CHARS:
        raise ValueError("Use at most six speakers and 2,000 spoken characters.")
    return cleaned, speed, pause, n

def ssml(lines, speed, pause):
    # Input text is escaped, voice identifiers are allowlisted, speed and pause validated.
    rate = f"{round((speed-1)*100):+d}%"
    parts = ['<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="en-US">']
    for i, (_, text, voice) in enumerate(lines):
        gap = f'<break time="{pause}ms"/>' if pause and i < len(lines)-1 else ""
        parts.append(f'<voice name="{voice}"><prosody rate="{rate}">{escape(text)}</prosody>{gap}</voice>')
    return ("".join(parts)+"</speak>").encode("utf-8")

def reserve(chars):
    global month, day, month_chars, day_chars
    now = datetime.datetime.now(datetime.timezone.utc)
    m,d=now.strftime("%Y-%m"),now.strftime("%Y-%m-%d")
    with lock:
        if m!=month: month=m; month_chars=0
        if d!=day: day=d; day_chars=0
        current=time.monotonic()
        while recent and current-recent[0]>60: recent.popleft()
        if len(recent)>=8 or day_chars+chars>DAY_LIMIT or month_chars+chars>MONTH_LIMIT:
            return False
        recent.append(current);day_chars+=chars;month_chars+=chars
        return True

def enabled():
    return os.environ.get("ENABLE_AZURE_F0")=="yes" and bool(os.environ.get("AZURE_SPEECH_KEY")) and bool(re.fullmatch(r"[a-z0-9]+",os.environ.get("AZURE_SPEECH_REGION","")))

def synthesize(body):
    region=os.environ["AZURE_SPEECH_REGION"]
    url=f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
    request=urllib.request.Request(url,data=body,headers={
        "Ocp-Apim-Subscription-Key":os.environ["AZURE_SPEECH_KEY"],
        "Content-Type":"application/ssml+xml",
        "X-Microsoft-OutputFormat":"audio-24khz-48kbitrate-mono-mp3",
        "User-Agent":"DialogueVoiceAI/1.0",
    })
    with urllib.request.urlopen(request,timeout=60) as result:
        b=result.read(MAX_AUDIO+1)
        if len(b)>MAX_AUDIO or not b: raise ValueError("Invalid audio from speech service.")
        return b

def origin_allowed(origin):
    origins={x.strip().rstrip("/") for x in os.environ.get("ALLOWED_ORIGINS","").split(",") if x.strip()}
    return bool(origin and origin in origins)

class API(BaseHTTPRequestHandler):
    server_version="DialogueVoice/1.0"
    def log_message(self, fmt, *args):
        # No dialogue text or API credentials are logged by the application.
        print(f"{self.command} {self.path.split('?')[0]}: {args[1] if len(args)>1 else ''}",flush=True)
    def headers_common(self):
        origin=self.headers.get("Origin")
        if origin_allowed(origin):
            self.send_header("Access-Control-Allow-Origin",origin)
        self.send_header("Vary","Origin")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
    def response(self,code,body,kind="application/json"):
        if isinstance(body,dict):body=json.dumps(body).encode()
        self.send_response(code);self.headers_common()
        self.send_header("Content-Type",kind)
        self.send_header("Content-Length",str(len(body)))
        if kind=="audio/mpeg":self.send_header("Content-Disposition",'attachment; filename="dialoguevoice.mp3"')
        self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass
    def do_GET(self):
        if self.path=="/health":return self.response(200,{"status":"ok","cloud_enabled":enabled()})
        self.response(404,{"error":"Not found."})
    def do_OPTIONS(self):
        if self.path!="/api/generate" or not origin_allowed(self.headers.get("Origin")):
            return self.response(403,{"error":"Origin not allowed."})
        self.send_response(204);self.headers_common()
        self.send_header("Access-Control-Allow-Methods","POST,OPTIONS")
        self.send_header("Access-Control-Allow-Headers","Content-Type")
        self.send_header("Access-Control-Max-Age","600")
        self.end_headers()
    def do_POST(self):
        if self.path!="/api/generate":return self.response(404,{"error":"Not found."})
        if not origin_allowed(self.headers.get("Origin")):return self.response(403,{"error":"Origin not allowed."})
        if not enabled():return self.response(503,{"error":"Cloud speech is disabled until an Azure F0 resource is configured."})
        if self.headers.get_content_type()!="application/json":return self.response(415,{"error":"Expected JSON."})
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=MAX_BODY: return self.response(413,{"error":"Request too large or empty."})
            lines,speed,pause,chars=validate(json.loads(self.rfile.read(n)))
        except (ValueError,TypeError,UnicodeError,RecursionError) as err:
            return self.response(400,{"error":str(err)[:160]})
        if not active.acquire(blocking=False):return self.response(429,{"error":"Another audio request is running. Try again shortly."})
        try:
            if not reserve(chars):return self.response(429,{"error":"Free beta rate or character limit reached. Try again later."})
            audio=synthesize(ssml(lines,speed,pause))
            return self.response(200,audio,"audio/mpeg")
        except urllib.error.HTTPError as err:
            return self.response(429 if err.code==429 else 502,{"error":"Speech provider is busy or unavailable. Check its free quota or configuration."})
        except (urllib.error.URLError,TimeoutError,ValueError):
            return self.response(502,{"error":"Speech provider did not return valid audio."})
        finally:active.release()

if __name__=="__main__":
    ThreadingHTTPServer(("0.0.0.0",int(os.environ.get("PORT","10000"))),API).serve_forever()
